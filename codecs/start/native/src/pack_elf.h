#pragma once
// Writes an ELF file as the difference to an old one, section by section.
#include "elf_pair.h"
#include "match_text.h"
#include "pack_text.h"

struct Patch {
    BufW st[STREAMS];
    TextCoder text;

    // Bytes that no rule about their content helps with.
    void write_plain(const Bytes& old, const Bytes& now, StreamId extra = ST_DATA_EXTRA) {
        const Plan plan = make_plan(old, now);
        write_plan(plan, 1, st, PLAN_DATA);
        Bytes guess(now.size());
        copy_planned(old, plan, guess.data());
        write_residual(plan, now, guess, st[ST_DATA_DIFF], st[extra]);
    }
};

class ElfPacker {
    Patch& patch;
    const Elf& now;
    ElfPair p;
    std::vector<Plan> plans;  // of the sections with addresses

    BufW& stream(StreamId id) { return patch.st[id]; }
    Bytes old_bytes(size_t i) const { return p.old.bytes(p.was(i)); }
    Bytes new_bytes(size_t i) const { return now.bytes(now.secs[i]); }

    bool has_pointers(const Section& s) const {
        auto at = std::lower_bound(p.pointers.begin(), p.pointers.end(), s.addr);
        return s.in_memory() && at != p.pointers.end() && *at + 8 <= s.addr + s.size;
    }

    SectionKind choose_kind(size_t i) const {
        const Section& is = p.now[i];
        if (!is.in_file() || !p.has_origin(i) || !p.was(i).in_file()) return SEC_NEW;
        const std::string& name = is.name;
        if (name == ".eh_frame") return SEC_EH_FRAME;
        if (name == ".eh_frame_hdr") return SEC_EH_INDEX;
        if (name == ".relr.dyn") return SEC_RELR;
        if (name == ".rela.dyn" || name == ".rela.plt") return SEC_RELA;
        if (name == ".strtab") return SEC_STRTAB;
        if (name == ".symtab") return SEC_SYMTAB;
        if (!is.in_memory()) return SEC_PLAIN;
        if (is.is_code() && p.was(i).is_code()) return SEC_TEXT;
        if (has_pointers(p.was(i))) return SEC_POINTERS;
        // Tables for the loader: nothing in the program points into them.
        for (const char* table : {".dynsym", ".dynstr", ".gnu.hash", ".gnu.version", ".note"})
            if (name.compare(0, strlen(table), table) == 0) return SEC_PLAIN;
        return SEC_BASE;
    }

    void choose_kinds() {
        bool frames = false, strings = false;
        for (size_t i = 0; i < p.now.size(); ++i) {
            const Section* old = p.now[i].name.empty() ? nullptr : p.old.find(p.now[i].name);
            p.origin.push_back(old ? (int32_t)(old - p.old.secs.data()) : -1);
            p.kind.push_back(choose_kind(i));
            frames |= p.kind[i] == SEC_EH_FRAME;
            strings |= p.kind[i] == SEC_STRTAB;
        }
        for (uint8_t& k : p.kind)
            if ((k == SEC_EH_INDEX && !frames) || (k == SEC_SYMTAB && !strings)) k = SEC_PLAIN;
    }

    void write_sections() {
        BufW& meta = stream(ST_META);
        meta.uvar(p.now.size());
        for (size_t i = 0; i < p.now.size(); ++i) {
            const Section& s = p.now[i];
            meta.str(s.name);
            for (uint64_t v : {(uint64_t)s.type, s.flags, s.addr, s.off, s.size}) meta.uvar(v);
            meta.u8(p.kind[i]);
            meta.svar(p.origin[i]);
        }
    }

    // The old section with every address in it moved. It resembles the new one more than the old one does.
    Bytes moved_whole(size_t i, const Bytes& old) const {
        Bytes out(old.size());
        predict(p, i, old, {{0, 0, old.size(), 0}}, out.data());
        return out;
    }

    // Code and constants first: where they went tells what the pointers in the other data have become.
    void plan_addresses() {
        plans.resize(p.now.size());
        for (size_t i = 0; i < plans.size(); ++i) {
            if (p.kind[i] == SEC_TEXT) plans[i] = match_text(p.old, p.was(i), now, now.secs[i]);
            if (p.kind[i] == SEC_BASE) plans[i] = make_plan(old_bytes(i), new_bytes(i));
        }
        p.map_addresses(plans);
        for (size_t i = 0; i < plans.size(); ++i)
            if (p.kind[i] == SEC_POINTERS) plans[i] = make_plan(moved_whole(i, old_bytes(i)), new_bytes(i));
        for (size_t i = 0; i < plans.size(); ++i)
            if (has_addresses(p.kind[i])) write_plan(plans[i], p.unit(i), patch.st, p.kind[i] == SEC_TEXT ? PLAN_TEXT : PLAN_DATA);
        p.map_addresses(plans);
    }

    void write_section(size_t i, const Bytes& old, const Plan& plan) {
        const Bytes is = new_bytes(i);
        Bytes guess(is.size());
        predict(p, i, old, plan, guess.data());
        switch (p.kind[i]) {
        case SEC_TEXT: return TextResidual(patch.text, patch.st).write(plan, is, guess, p.now[i].addr);
        case SEC_SYMTAB: return write_symbols(plan, is, guess, stream(ST_SYM_DIFF), stream(ST_SYM_EXTRA));
        case SEC_STRTAB: return write_residual(plan, is, guess, stream(ST_SYM_DIFF), stream(ST_SYM_EXTRA));
        default: return write_residual(plan, is, guess, stream(ST_DATA_DIFF), stream(ST_DATA_EXTRA));
        }
    }

    void write_strings(size_t i) {
        constexpr size_t WORTH_RULES = 65536;
        Bytes old = old_bytes(i);
        const Bytes is = new_bytes(i);
        const Rules rules = is.size() >= WORTH_RULES ? find_rules(old, is) : Rules();
        stream(ST_META).uvar(rules.size());
        for (const auto& [from, to] : rules) {
            stream(ST_META).str(from);
            stream(ST_META).str(to);
        }
        old = replace_hashes(std::move(old), rules, p.replaced);
        const Plan plan = make_plan(old, is);
        write_plan(plan, 1, patch.st, PLAN_SYM);
        for (const Chunk& c : plan) p.strings.add(c.from, c.add, (int64_t)c.to - (int64_t)c.from);
        p.strings.finish();
        write_section(i, old, plan);
    }

    // Frame descriptions with new absolute addresses in the place of relative ones, so that equal ones look equal.
    Bytes frame_key(Bytes b, uint64_t addr, bool old) const {
        auto absolute = [&](uint64_t a) {
            uint64_t moved = a;
            return !old || p.moved.lookup(a, moved) ? (uint32_t)moved : 0;
        };
        for (const Fde& f : read_fdes(b, addr)) {
            wr32(&b[f.off + 4], 0);
            wr32(&b[f.off + 8], absolute(f.function));
            if (f.table_at == 0 || f.table_at + 4 > b.size()) continue;
            uint64_t table;
            const bool known = read_pointer(b.data(), b.size(), f.table_at, addr, f.table_encoding, table);
            wr32(&b[f.table_at], known ? absolute(table) : 0);
        }
        return b;
    }

    // Symbols without their names, which follow from the string table. Those without a value keep them.
    static Bytes symbol_key(Bytes b) {
        for (size_t i = 0; i + SYMBOL <= b.size(); i += SYMBOL)
            if (rd64(&b[i + 8]) != 0) wr32(&b[i], 0);
        return b;
    }

    Plan plan_by_key(size_t i, const Bytes& old) const {
        const size_t unit = p.unit(i);
        switch (p.kind[i]) {
        case SEC_EH_FRAME:
            return make_plan(frame_key(old, p.was(i).addr, true), frame_key(new_bytes(i), p.now[i].addr, false), unit, 16);
        case SEC_SYMTAB:
            return make_plan(symbol_key(moved_whole(i, old)), symbol_key(new_bytes(i)), unit, std::max<size_t>(unit, 8));
        case SEC_RELA: return make_plan(moved_whole(i, old), new_bytes(i), unit, std::max<size_t>(unit, 8));
        default: return make_plan(old, new_bytes(i));
        }
    }

    // Any section that others do not depend on.
    void write_other(size_t i) {
        const Bytes old = p.kind[i] == SEC_RELR ? move_relr(old_bytes(i), p.moved) : old_bytes(i);
        const Plan plan = plan_by_key(i, old);
        write_plan(plan, p.unit(i), patch.st, p.kind[i] == SEC_SYMTAB ? PLAN_SYM : PLAN_DATA);
        write_section(i, old, plan);
    }

    void write_index(size_t i, const Section& frames) {
        const Bytes is = new_bytes(i);
        Bytes guess = frame_index(now.bytes(frames), frames.addr, p.now[i].addr, is.size());
        subtract(is.data(), guess.data(), is.size());
        write_sparse(guess.data(), is.size(), stream(ST_DATA_DIFF));
    }

public:
    ElfPacker(Patch& out, Elf old, const Elf& is) : patch(out), now(is) {
        p.old = std::move(old);
        p.now = is.secs;
        p.pointers = relative_pointers(p.old);
    }

    void run() {
        choose_kinds();
        const Bytes rest = gap_bytes(now);
        stream(ST_META).uvar(now.file.size);
        stream(ST_META).uvar(rest.size());
        patch.write_plain(gap_bytes(p.old), rest);
        write_sections();

        plan_addresses();
        for (size_t i = 0; i < plans.size(); ++i)
            if (has_addresses(p.kind[i])) write_section(i, old_bytes(i), plans[i]);
        plans.clear();

        const Section* frames = nullptr;
        for (size_t i = 0; i < p.now.size(); ++i) {
            const uint8_t k = p.kind[i];
            if (k == SEC_EH_FRAME) frames = &now.secs[i];
            if (k == SEC_NEW && p.now[i].in_file()) stream(ST_DATA_EXTRA).bytes(new_bytes(i).data(), (size_t)p.now[i].size);
            else if (k == SEC_STRTAB) write_strings(i);
            else if (k == SEC_PLAIN || k == SEC_EH_FRAME || k == SEC_RELR || k == SEC_RELA) write_other(i);
        }
        for (size_t i = 0; i < p.now.size(); ++i) {
            if (p.kind[i] == SEC_SYMTAB) write_other(i);
            if (p.kind[i] == SEC_EH_INDEX) write_index(i, *frames);
        }
    }
};
