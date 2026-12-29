#pragma once
// Plans for program code. Functions of the same name are compared first, the rest is searched for everywhere.
#include "arm64.h"
#include "elf.h"
#include "match.h"
#include "name_match.h"

// Clears the numbers that change when code moves, so that moved code looks equal.
inline void mask_text(Bytes& text) {
    Pages pages;
    for (size_t i = 0; i + 4 <= text.size(); i += 4) {
        const uint32_t w = rd32(&text[i]);
        const ImmKind k = imm_kind(w);
        const bool address = k != IMM_NONE && (k != IMM_LOW12 || pages.has(base_register(w)));
        if (address) wr32(&text[i], w & ~IMM_FIELDS[k].mask);
        if (k == IMM_ADRP) pages.set(w & 31, 0);
        else pages.forget(overwritten(w));
    }
}

struct Function {
    uint64_t name;  // key of its name
    size_t off, size;
    bool aligned() const { return off % 4 == 0 && size % 4 == 0 && size >= 8; }
};

// The functions of a code section, sorted by name.
inline std::vector<Function> read_functions(const Elf& elf, const Section& text) {
    std::vector<Function> out;
    const Section *table = elf.find(".symtab"), *names = elf.find(".strtab");
    if (!table || !names || !table->in_file() || !names->in_file()) return out;
    const Bytes symbols = elf.bytes(*table), strings = elf.bytes(*names);
    for (size_t p = 0; p + 24 <= symbols.size(); p += 24) {
        constexpr int FUNCTION = 2;
        const uint32_t name = rd32(&symbols[p]);
        const uint64_t off = rd64(&symbols[p + 8]) - text.addr, size = rd64(&symbols[p + 16]);
        if ((symbols[p + 4] & 15) != FUNCTION || name == 0 || name >= strings.size()) continue;
        if (size == 0 || off > text.size || size > text.size - off) continue;
        const char* s = (const char*)&strings[name];
        out.push_back({name_key({s, strnlen(s, strings.size() - name)}), (size_t)off, (size_t)size});
    }
    merge_sort(out, [](const Function& a, const Function& b) { return a.name < b.name; });
    return out;
}

class TextMatcher {
    using Group = std::pair<const Function*, const Function*>;
    struct Span {
        size_t to, size;
        size_t first, last;  // its chunks in `found`
    };

    const Bytes &old, &now;  // masked
    const Index everywhere;
    std::vector<Span> spans;
    Plan found, plan;

    size_t equal_words(size_t old_at, size_t now_at, size_t size) const {
        size_t n = 0;
        for (size_t i = 0; i < size; i += 4) n += rd32(&old[old_at + i]) == rd32(&now[now_at + i]);
        return n;
    }

    void add_whole(const Function& a, const Function& b) {
        spans.push_back({b.off, b.size, found.size(), found.size() + 1});
        found.push_back({b.off, a.off, b.size, 0});
    }

    // Puts the plan for a part of the code to `out`.
    void append(Plan& out, const Plan& part, size_t to, size_t from) const {
        for (const Chunk& c : part) out.push_back({c.to + to, c.from + from, c.add, c.extra});
    }

    // Both versions have one function of this name.
    void match_single(const Function& a, const Function& b) {
        if (!a.aligned() || !b.aligned()) return;
        if (a.size == b.size && equal_words(a.off, b.off, b.size) * 10 >= b.size / 4 * 7) return add_whole(a, b);
        constexpr size_t LONGEST = 4 << 20;
        if (a.size > LONGEST || b.size > LONGEST) return;
        const Index inside(old.data() + a.off, a.size, 4, 8, 256);
        const Plan part = join(match(inside, now.data() + b.off, b.size, 0, 8), 24);
        size_t copied = 0;
        for (const Chunk& c : part) copied += c.add;
        if (copied * 3 < b.size) return;

        const size_t first = found.size();
        for (const Chunk& c : part) {
            constexpr size_t WORTH_A_SEARCH = 48;  // new code in a function is often another one that was inlined
            const size_t to = b.off + c.to, from = a.off + c.from, hole = to + c.add;
            if (c.extra < WORTH_A_SEARCH) {
                found.push_back({to, from, c.add, c.extra});
                continue;
            }
            if (c.add > 0) found.push_back({to, from, c.add, 0});
            append(found, match(everywhere, now.data() + hole, c.extra, (int64_t)from - (int64_t)to, 32), hole, 0);
        }
        spans.push_back({b.off, b.size, first, found.size()});
    }

    // Several functions of this name: each new one takes the most similar old one of its size that is left.
    void match_namesakes(Group a, Group b) {
        std::vector<bool> used((size_t)(a.second - a.first));
        for (const Function* f = b.first; f != b.second; ++f) {
            if (!f->aligned()) continue;
            size_t best = 0, best_equal = 0;
            for (size_t i = 0; i < used.size(); ++i) {
                if (used[i] || a.first[i].size != f->size || a.first[i].off % 4 != 0) continue;
                const size_t equal = equal_words(a.first[i].off, f->off, f->size);
                if (equal > best_equal) best_equal = equal, best = i;
            }
            if (best_equal == 0 || best_equal * 10 < f->size / 4 * 8) continue;
            used[best] = true;
            add_whole(a.first[best], *f);
        }
    }

    static Group group(const std::vector<Function>& v, uint64_t name) {
        auto less = [](const Function& f, uint64_t n) { return f.name < n; };
        const Function* first = std::lower_bound(v.data(), v.data() + v.size(), name, less);
        const Function* last = first;
        while (last != v.data() + v.size() && last->name == name) ++last;
        return {first, last};
    }

    // Copies what stands between two functions if the code around it moved by the same distance or it looks equal.
    bool bridge(size_t at, size_t size, int64_t shift, const Span& next) {
        const Chunk& c = found[next.first];
        const int64_t from = (int64_t)at + shift;
        if (size > 128 || from < 0 || (uint64_t)from + size > old.size()) return false;
        const bool same_shift = c.add > 0 && (int64_t)c.from - (int64_t)c.to == shift;
        if (!same_shift && (size > 64 || equal_words((size_t)from, at, size) * 2 < size / 4)) return false;
        plan.push_back({at, (size_t)from, size, 0});
        return true;
    }

    void search(size_t at, size_t end, int64_t shift) {
        append(plan, match(everywhere, now.data() + at, end - at, shift, 16), at, 0);
    }

public:
    TextMatcher(const Bytes& old_text, const Bytes& new_text)
        : old(old_text), now(new_text), everywhere(old_text.data(), old_text.size(), 4, 12, 48) {}

    void match_functions(const std::vector<Function>& a, const std::vector<Function>& b) {
        constexpr ptrdiff_t MANY = 16;
        for (const Function* f = b.data(); f != b.data() + b.size();) {
            const Group is = group(b, f->name), was = group(a, f->name);
            const ptrdiff_t new_count = is.second - is.first, old_count = was.second - was.first;
            f = is.second;
            if (new_count == 1 && old_count == 1) match_single(*was.first, *is.first);
            else if (old_count > 0 && new_count <= MANY && old_count <= MANY) match_namesakes(was, is);
        }
    }

    Plan run() {
        merge_sort(spans, [](const Span& a, const Span& b) {
            return a.to != b.to ? a.to < b.to : a.size > b.size;
        });
        size_t at = 0;
        int64_t shift = 0;
        bool copied = false;
        for (const Span& s : spans) {
            if (s.to < at) continue;
            if (s.to > at && !(copied && bridge(at, s.to - at, shift, s))) search(at, s.to, shift);
            for (size_t i = s.first; i < s.last; ++i) {
                plan.push_back(found[i]);
                if (found[i].add > 0) shift = (int64_t)found[i].from - (int64_t)found[i].to, copied = true;
            }
            at = s.to + s.size;
        }
        if (at < now.size()) search(at, now.size(), shift);
        return join(plan, 32);
    }
};

inline Plan match_text(const Elf& old, const Section& was, const Elf& now, const Section& is) {
    std::vector<Function> old_functions, new_functions;
    if (is.size >= 4096) {
        old_functions = read_functions(old, was);
        new_functions = read_functions(now, is);
    }
    Bytes old_text = old.bytes(was), new_text = now.bytes(is);
    mask_text(old_text);
    mask_text(new_text);
    TextMatcher m(old_text, new_text);
    m.match_functions(old_functions, new_functions);
    return m.run();
}
