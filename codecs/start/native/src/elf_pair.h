#pragma once
// What packer and unpacker both know about an old and a new ELF file, and the prediction that follows from it.
#include "arm64.h"
#include "eh_frame.h"
#include "elf.h"
#include "symbols.h"

// How a section is rebuilt from the old one of the same name. The numbers stand in the patch.
enum SectionKind : uint8_t {
    SEC_NEW,       // not from an old one
    SEC_PLAIN,     // copied and corrected
    SEC_TEXT,      // program code
    SEC_POINTERS,  // data with pointers that the loader moves
    SEC_BASE,      // other data that the program reads
    SEC_STRTAB,
    SEC_SYMTAB,
    SEC_EH_FRAME,
    SEC_EH_INDEX,  // follows from the new .eh_frame
    SEC_RELR,
    SEC_RELA,
    SECTION_KINDS
};

// Sections whose plans say where addresses went. They come first, because all others hold such addresses.
inline bool has_addresses(uint8_t kind) { return kind == SEC_TEXT || kind == SEC_POINTERS || kind == SEC_BASE; }

constexpr size_t RELOCATION = 24;  // size of a record: place 8, type 8, target 8

struct ElfPair {
    Elf old;
    std::vector<Section> now;
    std::vector<uint8_t> kind;
    std::vector<int32_t> origin;     // index of the old section with the same name, -1 if there is none
    std::vector<uint64_t> pointers;  // old places of pointers that the loader moves
    AddrMap moved;                   // old address → new address
    AddrMap replaced, strings;       // old offset in .strtab → after replacing hashes → in the new .strtab

    const Section& was(size_t i) const { return old.secs[(size_t)origin[i]]; }
    bool has_origin(size_t i) const { return origin[i] >= 0; }

    // Bytes that a plan counts in.
    size_t unit(size_t i) const {
        switch (kind[i]) {
        case SEC_TEXT: case SEC_EH_FRAME: return common_unit(was(i).size, now[i].size, 4);
        case SEC_RELA: return common_unit(was(i).size, now[i].size, RELOCATION);
        case SEC_SYMTAB: return common_unit(was(i).size, now[i].size, SYMBOL);
        default: return 1;
        }
    }

    // Fills `moved` from the plans that are known so far. The order of the calls decides between equal ranges, so
    // both sides must walk through the sections alike.
    void map_addresses(const std::vector<Plan>& plans) {
        moved = {};
        for (size_t i = 0; i < now.size(); ++i) {
            if (!has_origin(i)) continue;
            const uint64_t from = was(i).addr, to = now[i].addr;
            if (now[i].in_memory() && to != 0 && from != 0) moved.add_section(from, was(i).size, (int64_t)(to - from));
            for (const Chunk& c : plans[i]) moved.add(from + c.from, c.add, (int64_t)(to + c.to - from - c.from));
        }
        moved.finish();
    }
};

inline void move_pointers(const ElfPair& p, const Bytes& old, uint64_t old_addr, uint8_t* out, const Plan& plan) {
    for (const Chunk& c : plan) {
        const uint64_t begin = old_addr + c.from, end = begin + c.add;
        auto at = std::lower_bound(p.pointers.begin(), p.pointers.end(), begin);
        for (; at != p.pointers.end() && *at + 8 <= end; ++at) {
            const size_t i = (size_t)(*at - begin);
            const uint64_t target = rd64(&old[c.from + i]);
            uint64_t now;
            if (target != 0 && p.moved.lookup(target, now)) wr64(out + c.to + i, now);
        }
    }
}

// Calls use(old record, new record) for the records that were copied whole.
template <class Use>
void for_records(const Bytes& old, uint8_t* out, const Plan& plan, size_t record, Use use) {
    for (const Chunk& c : plan) {
        if (c.to % record != 0 || c.from % record != 0) continue;
        for (size_t i = 0; i + record <= c.add; i += record) use(&old[c.from + i], out + c.to + i);
    }
}

inline void move_relocations(const ElfPair& p, const Bytes& old, uint8_t* out, const Plan& plan) {
    for_records(old, out, plan, RELOCATION, [&](const uint8_t* was, uint8_t* is) {
        uint64_t now;
        if (p.moved.lookup(rd64(was), now)) wr64(is, now);
        const uint64_t target = rd64(was + 16);
        if (rd32(was + 8) == R_AARCH64_RELATIVE && (int64_t)target > 0 && p.moved.lookup(target, now))
            wr64(is + 16, now);
    });
}

inline void move_symbols(const ElfPair& p, const Bytes& old, uint8_t* out, const Plan& plan) {
    std::vector<int32_t> section_now(p.old.secs.size(), -1);
    for (size_t i = 0; i < p.now.size(); ++i)
        if (p.has_origin(i)) section_now[(size_t)p.origin[i]] = (int32_t)i;

    for_records(old, out, plan, SYMBOL, [&](const uint8_t* was, uint8_t* is) {
        constexpr uint16_t RESERVED = 0xFF00;  // no section, but a special meaning
        const uint32_t name = rd32(was);
        const uint16_t section = rd16(was + 6);
        const uint64_t value = rd64(was + 8);
        uint64_t middle, now;
        if (name != 0 && p.replaced.lookup(name, middle) && p.strings.lookup(middle, now)) wr32(is, (uint32_t)now);
        if (section < section_now.size() && section_now[section] >= 0) wr16(is + 6, (uint16_t)section_now[section]);
        if (section != 0 && section < RESERVED && value != 0 && p.moved.lookup(value, now)) wr64(is + 8, now);
    });
}

// The new section as far as the old one tells: what the plan copies, with every address in it moved.
inline void predict(const ElfPair& p, size_t i, const Bytes& old, const Plan& plan, uint8_t* out) {
    copy_planned(old, plan, out);
    const uint64_t from = p.was(i).addr, to = p.now[i].addr;
    switch (p.kind[i]) {
    case SEC_TEXT: return move_text(old, from, out, to, plan, p.moved);
    case SEC_POINTERS: return move_pointers(p, old, from, out, plan);
    case SEC_EH_FRAME: return move_frames(old, from, out, to, plan, p.moved);
    case SEC_RELA: return move_relocations(p, old, out, plan);
    case SEC_SYMTAB: return move_symbols(p, old, out, plan);
    default: return;
    }
}

// .relr.dyn as it would be if every pointer moved with what surrounds it.
inline Bytes move_relr(const Bytes& old, const AddrMap& moved) {
    std::vector<uint64_t> places;
    for (uint64_t place : read_relr(old)) {
        uint64_t now;
        if (moved.lookup(place, now)) places.push_back(now);
    }
    merge_sort(places);
    places.erase(std::unique(places.begin(), places.end()), places.end());
    return write_relr(places);
}
