#pragma once
// Sections of 64-bit little-endian ELF files for ARM64, and the tables in them that hold addresses.
#include "sort.h"
#include "tree.h"

struct Section {
    std::string name;
    uint32_t type = 0;
    uint64_t flags = 0, addr = 0, off = 0, size = 0;
    bool in_file() const { return type != 8 && size > 0; }  // SHT_NOBITS
    bool in_memory() const { return (flags & 2) != 0; }     // SHF_ALLOC
    bool is_code() const { return (flags & 4) != 0; }       // SHF_EXECINSTR
};

struct Elf {
    Range file;
    std::vector<Section> secs;
    Bytes bytes(const Section& s) const { return load(file.part(s.off, s.size)); }
    // The last section of this name.
    const Section* find(const std::string& name) const {
        for (size_t i = secs.size(); i-- > 0;)
            if (secs[i].name == name) return &secs[i];
        return nullptr;
    }
};

// Sections must not share bytes, because each is rebuilt on its own.
inline bool sections_overlap(const std::vector<Section>& secs) {
    std::vector<std::pair<uint64_t, uint64_t>> used;
    for (const Section& s : secs)
        if (s.in_file()) used.emplace_back(s.off, s.size);
    merge_sort(used);
    uint64_t end = 0;
    for (auto [off, size] : used) {
        if (off < end) return true;
        end = off + size;
    }
    return false;
}

// False for anything this engine does not know how to take apart. Packages may contain broken files on purpose.
inline bool read_elf(const Range& file, Elf& elf) {
    auto inside = [&](uint64_t off, uint64_t size) { return off <= file.size && size <= file.size - off; };
    if (file.size < 64) return false;
    const Bytes head = load(file.part(0, 64));
    const uint8_t ident[6] = {0x7F, 'E', 'L', 'F', 2, 1};
    constexpr uint16_t ARM64 = 183;
    if (memcmp(head.data(), ident, sizeof ident) != 0 || rd16(&head[18]) != ARM64) return false;
    const uint64_t table = rd64(&head[40]);
    const uint32_t entry = rd16(&head[58]), count = rd16(&head[60]), names = rd16(&head[62]);
    if (count == 0 || entry < 64 || names >= count || !inside(table, (uint64_t)count * entry)) return false;

    const Bytes t = load(file.part(table, (uint64_t)count * entry));
    const uint8_t* n = &t[(size_t)names * entry];
    if (!inside(rd64(n + 24), rd64(n + 32))) return false;
    const Bytes strings = load(file.part(rd64(n + 24), rd64(n + 32)));

    elf = {file, {}};
    for (uint32_t i = 0; i < count; ++i) {
        const uint8_t* e = &t[(size_t)i * entry];
        Section s;
        const size_t name = rd32(e);
        if (name < strings.size())
            s.name.assign((const char*)&strings[name], strnlen((const char*)&strings[name], strings.size() - name));
        s.type = rd32(e + 4);
        s.flags = rd64(e + 8);
        s.addr = rd64(e + 16);
        s.off = rd64(e + 24);
        s.size = rd64(e + 32);
        if (s.in_file() && !inside(s.off, s.size)) return false;
        elf.secs.push_back(std::move(s));
    }
    return !sections_overlap(elf.secs);
}

// The parts of a file that belong to no section, in order.
inline std::vector<Range> gaps(const Range& file, const std::vector<Section>& secs) {
    std::vector<std::pair<uint64_t, uint64_t>> used;
    for (const Section& s : secs)
        if (s.in_file()) used.emplace_back(s.off, s.size);
    used.emplace_back(file.size, 0);
    merge_sort(used);
    std::vector<Range> out;
    uint64_t at = 0;
    for (auto [off, size] : used) {
        if (off > at) out.push_back(file.part(at, off - at));
        at = off + size;
    }
    return out;
}

inline Bytes gap_bytes(const Elf& elf) {
    Bytes out;
    for (const Range& g : gaps(elf.file, elf.secs)) {
        size_t n = out.size();
        out.resize(n + (size_t)g.size);
        read_into(g, out.data() + n);
    }
    return out;
}

// .relr.dyn: addresses that hold a pointer, as a mix of addresses and bitmaps.
inline std::vector<uint64_t> read_relr(const Bytes& b) {
    std::vector<uint64_t> out;
    uint64_t at = 0;
    for (size_t p = 0; p + 8 <= b.size(); p += 8) {
        uint64_t v = rd64(&b[p]);
        if (!(v & 1)) {
            out.push_back(v);
            at = v + 8;
            continue;
        }
        for (int i = 0; i < 63; ++i)
            if ((v >> (i + 1)) & 1) out.push_back(at + (uint64_t)i * 8);
        at += 63 * 8;
    }
    return out;
}

inline Bytes write_relr(const std::vector<uint64_t>& addrs) {
    BufW w;
    auto put = [&](uint64_t v) { w.bytes((const uint8_t*)&v, 8); };
    for (size_t i = 0; i < addrs.size();) {
        uint64_t at = addrs[i++];
        put(at);
        at += 8;
        for (uint64_t bits = 1; bits; at += 63 * 8) {
            bits = 0;
            for (; i < addrs.size() && addrs[i] - at < 63 * 8 && (addrs[i] - at) % 8 == 0; ++i)
                bits |= 1ULL << ((addrs[i] - at) / 8);
            if (bits) put(bits << 1 | 1);
        }
    }
    return w.d;
}

constexpr uint32_t R_AARCH64_RELATIVE = 1027;

// Old addresses that hold a pointer which the loader moves, in order.
inline std::vector<uint64_t> relative_pointers(const Elf& elf) {
    std::vector<uint64_t> out;
    for (const Section& s : elf.secs) {
        if (!s.in_file()) continue;
        if (s.name == ".relr.dyn") {
            auto v = read_relr(elf.bytes(s));
            out.insert(out.end(), v.begin(), v.end());
        } else if (s.name == ".rela.dyn") {
            const Bytes b = elf.bytes(s);
            for (size_t p = 0; p + 24 <= b.size(); p += 24)
                if (rd32(&b[p + 8]) == R_AARCH64_RELATIVE) out.push_back(rd64(&b[p]));
        }
    }
    merge_sort(out);
    out.erase(std::unique(out.begin(), out.end()), out.end());
    return out;
}
