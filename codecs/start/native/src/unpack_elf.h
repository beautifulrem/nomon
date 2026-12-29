#pragma once
// Rebuilds an ELF file from an old one and the streams that pack_elf.h wrote, in the same order.
#include "decompress.h"
#include "elf_pair.h"
#include "names.h"
#include "unpack_text.h"

struct Streams {
    Bytes data[STREAMS];
    BufR st[STREAMS];

    explicit Streams(const Bytes& patch) {
        BufR in(patch);
        in.slice(sizeof PATCH);
        for (int i = 0; i < STREAMS; ++i) {
            data[i] = read_stream(in);
            st[i] = BufR(data[i]);
        }
    }

    Bytes read_plain(const Bytes& old, size_t size, StreamId extra = ST_DATA_EXTRA) {
        Bytes out(size);
        const Plan plan = read_plan(st, PLAN_DATA, size, 1);
        copy_planned(old, plan, out.data());
        apply_residual(plan, out.data(), st[ST_DATA_DIFF], st[extra]);
        return out;
    }
};

class ElfUnpacker {
    Streams& s;
    TextDecoder& text;
    ElfPair p;
    Bytes out;

    Bytes old_bytes(size_t i) const { return p.old.bytes(p.was(i)); }

    void read_sections() {
        BufR& meta = s.st[ST_META];
        p.now.resize(meta.size());
        for (Section& is : p.now) {
            is.name = meta.str();
            is.type = (uint32_t)meta.uvar();
            is.flags = meta.uvar();
            is.addr = meta.uvar();
            is.off = meta.uvar();
            is.size = meta.uvar();
            p.kind.push_back(meta.u8());
            p.origin.push_back((int32_t)meta.svar());
            const bool rebuilt = p.kind.back() != SEC_NEW, known = p.origin.back() >= 0;
            if ((known && (size_t)p.origin.back() >= p.old.secs.size()) || (rebuilt && !known)) die("unknown old section");
            if (rebuilt || is.in_file()) (void)Range{0, 0, out.size()}.part(is.off, is.size);
        }
    }

    Plan read_section_plan(size_t i) {
        const PlanId id = p.kind[i] == SEC_TEXT ? PLAN_TEXT : p.kind[i] == SEC_SYMTAB || p.kind[i] == SEC_STRTAB ? PLAN_SYM : PLAN_DATA;
        return read_plan(s.st, id, (size_t)p.now[i].size, p.unit(i));
    }

    void rebuild(size_t i, const Bytes& old, const Plan& plan) {
        uint8_t* to = out.data() + p.now[i].off;
        predict(p, i, old, plan, to);
        switch (p.kind[i]) {
        case SEC_TEXT: return TextRestorer(text, s.st).restore(plan, to, p.now[i].addr);
        case SEC_SYMTAB: return apply_symbols(plan, to, s.st[ST_SYM_DIFF], s.st[ST_SYM_EXTRA]);
        case SEC_STRTAB: return apply_residual(plan, to, s.st[ST_SYM_DIFF], s.st[ST_SYM_EXTRA]);
        default: return apply_residual(plan, to, s.st[ST_DATA_DIFF], s.st[ST_DATA_EXTRA]);
        }
    }

    void rebuild_addresses() {
        std::vector<Plan> plans(p.now.size());
        for (size_t i = 0; i < plans.size(); ++i)
            if (has_addresses(p.kind[i])) plans[i] = read_section_plan(i);
        p.map_addresses(plans);
        for (size_t i = 0; i < plans.size(); ++i)
            if (has_addresses(p.kind[i])) rebuild(i, old_bytes(i), plans[i]);
    }

    void rebuild_strings(size_t i) {
        BufR& meta = s.st[ST_META];
        Rules rules;
        for (size_t n = meta.size(); n > 0; --n) {
            std::string from = meta.str();
            rules[std::move(from)] = meta.str();
        }
        const Bytes old = replace_hashes(old_bytes(i), rules, p.replaced);
        const Plan plan = read_section_plan(i);
        for (const Chunk& c : plan) p.strings.add(c.from, c.add, (int64_t)c.to - (int64_t)c.from);
        p.strings.finish();
        rebuild(i, old, plan);
    }

    void rebuild_other(size_t i) {
        rebuild(i, p.kind[i] == SEC_RELR ? move_relr(old_bytes(i), p.moved) : old_bytes(i), read_section_plan(i));
    }

    void rebuild_index(size_t i, const Section& frames) {
        const uint8_t* at = out.data() + frames.off;
        const Bytes guess = frame_index(Bytes(at, at + frames.size), frames.addr, p.now[i].addr, (size_t)p.now[i].size);
        uint8_t* to = out.data() + p.now[i].off;
        std::copy(guess.begin(), guess.end(), to);
        add_sparse(to, guess.size(), s.st[ST_DATA_DIFF]);
    }

public:
    ElfUnpacker(Streams& streams, TextDecoder& t, Elf old) : s(streams), text(t) {
        p.old = std::move(old);
        p.pointers = relative_pointers(p.old);
    }

    Bytes run() {
        BufR& meta = s.st[ST_META];
        out.resize(meta.size());
        const size_t rest_size = meta.size();
        const Bytes rest = s.read_plain(gap_bytes(p.old), rest_size);
        read_sections();
        rebuild_addresses();

        const Section* frames = nullptr;
        for (size_t i = 0; i < p.now.size(); ++i) {
            const uint8_t k = p.kind[i];
            const Section& is = p.now[i];
            if (k == SEC_EH_FRAME) frames = &is;
            if (k == SEC_NEW && is.in_file()) memcpy(out.data() + is.off, s.st[ST_DATA_EXTRA].slice((size_t)is.size), (size_t)is.size);
            else if (k == SEC_STRTAB) rebuild_strings(i);
            else if (k == SEC_PLAIN || k == SEC_EH_FRAME || k == SEC_RELR || k == SEC_RELA) rebuild_other(i);
        }
        for (size_t i = 0; i < p.now.size(); ++i) {
            if (p.kind[i] == SEC_SYMTAB) rebuild_other(i);
            if (p.kind[i] == SEC_EH_INDEX && !frames) die("index without frame descriptions");
            if (p.kind[i] == SEC_EH_INDEX) rebuild_index(i, *frames);
        }
        BufR between(rest);
        for (const Range& g : gaps({0, 0, out.size()}, p.now)) memcpy(out.data() + g.off, between.slice((size_t)g.size), (size_t)g.size);
        return std::move(out);
    }
};
