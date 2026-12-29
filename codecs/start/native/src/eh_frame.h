#pragma once
// .eh_frame: one description per function, with its address, that of its exception table and the way to a common
// record. .eh_frame_hdr is a sorted index of it and follows from it completely.
#include "addr_map.h"
#include "plan.h"

constexpr uint8_t PTR_NONE = 0xFF, PTR_PCREL_S4 = 0x1B;

inline size_t pointer_size(uint8_t encoding) {
    switch (encoding & 0x0F) {
    case 0x02: case 0x0A: return 2;
    case 0x03: case 0x0B: return 4;
    case 0x04: case 0x0C: return 8;
    default: return 0;
    }
}

// Reads the address that is stored at `pos`. False for encodings that compilers for ARM64 do not write.
inline bool read_pointer(const uint8_t* d, size_t end, size_t pos, uint64_t section, uint8_t encoding, uint64_t& out) {
    const size_t size = pointer_size(encoding);
    const uint8_t relative = encoding & 0x70;
    if (encoding == PTR_NONE || size < 4 || size > end || pos > end - size || (relative != 0 && relative != 0x10))
        return false;
    out = size == 8 ? rd64(d + pos) : (encoding & 0x08) ? (uint64_t)(int64_t)(int32_t)rd32(d + pos) : rd32(d + pos);
    if (relative) out += section + pos;
    return true;
}

// Reads the variable parts of a record and stays inside it.
struct RecordReader {
    const uint8_t* d;
    size_t pos, end;
    uint8_t u8() { return pos < end ? d[pos++] : 0; }
    uint64_t uleb() {
        uint64_t v = 0;
        for (int shift = 0;; shift += 7) {
            const uint8_t b = u8();
            if (shift < 64) v |= (uint64_t)(b & 0x7F) << shift;
            if (!(b & 0x80)) return v;
        }
    }
    void skip(uint64_t n) { pos += (size_t)std::min<uint64_t>(n, end - pos); }
};

// Common record: how the descriptions that refer to it write their pointers.
struct Cie {
    size_t off;
    uint8_t function = 0, table = PTR_NONE;
};

struct Fde {
    size_t off, size, cie;
    uint64_t function = 0;  // address of the code
    uint8_t function_encoding = PTR_NONE, table_encoding = PTR_NONE;
    size_t table_at = 0;    // where the pointer to the exception table stands, 0 if there is none
};

inline Cie read_cie(const uint8_t* d, size_t off, size_t end) {
    Cie cie{off};
    RecordReader r{d, off + 8, end};
    const uint8_t version = r.u8();
    const size_t letters = r.pos;
    while (r.u8() != 0) {}
    const size_t count = r.pos - letters;
    r.uleb();  // code alignment
    r.uleb();  // data alignment
    if (version == 1) r.u8();
    else r.uleb();  // register of the return address
    if (count < 2 || d[letters] != 'z') return cie;
    const uint64_t size = r.uleb();
    r.end = r.pos + (size_t)std::min<uint64_t>(size, end - r.pos);
    for (size_t i = letters + 1; i < letters + count && r.pos < r.end; ++i) {
        if (d[i] == 'R') cie.function = r.u8();
        else if (d[i] == 'L') cie.table = r.u8();
        else if (d[i] == 'P') r.skip(pointer_size(r.u8()));
    }
    return cie;
}

inline bool read_fde(const uint8_t* d, size_t end, uint64_t section, const Cie& cie, Fde& f) {
    f.function_encoding = cie.function;
    f.table_encoding = cie.table;
    if (!read_pointer(d, end, f.off + 8, section, cie.function, f.function)) return false;
    if (cie.table == PTR_NONE) return true;
    const size_t at = f.off + 8 + 2 * pointer_size(cie.function), size = pointer_size(cie.table);
    if (at >= end) return true;
    RecordReader r{d, at, end};
    if (r.uleb() >= size && size <= end - r.pos) f.table_at = r.pos;
    return true;
}

// The function descriptions in a section, in order.
inline std::vector<Fde> read_fdes(const Bytes& b, uint64_t section) {
    std::vector<Fde> out;
    std::vector<Cie> cies;
    const uint8_t* d = b.data();
    for (size_t pos = 0; b.size() - pos >= 8;) {
        const size_t len = rd32(d + pos), back = rd32(d + pos + 4);
        if (len < 4 || len > b.size() - pos - 4) break;
        const size_t end = pos + 4 + len;
        if (back == 0) {
            cies.push_back(read_cie(d, pos, end));
        } else if (back <= pos + 4) {
            const size_t at = pos + 4 - back;
            auto cie = std::lower_bound(cies.begin(), cies.end(), at, [](const Cie& c, size_t v) { return c.off < v; });
            Fde f{pos, 4 + len, at};
            if (cie != cies.end() && cie->off == at && read_fde(d, end, section, *cie, f)) out.push_back(f);
        }
        pos = end;
    }
    return out;
}

// Corrects the three pointers of every description that was copied whole.
inline void move_frames(const Bytes& old, uint64_t old_addr, uint8_t* out, uint64_t new_addr, const Plan& plan,
                        const AddrMap& moved) {
    const std::vector<Fde> fdes = read_fdes(old, old_addr);
    AddrMap inside;  // old offset in the section → new one
    for (const Chunk& c : plan) inside.add(c.from, c.add, (int64_t)c.to - (int64_t)c.from);
    inside.finish();

    for (const Chunk& c : plan) {
        auto f = std::lower_bound(fdes.begin(), fdes.end(), c.from, [](const Fde& x, size_t v) { return x.off < v; });
        for (; f != fdes.end() && f->off + f->size <= c.from + c.add; ++f) {
            const size_t shift = c.to - c.from, at = f->off + shift;
            uint64_t now;
            if (inside.lookup(f->cie, now)) wr32(out + at + 4, (uint32_t)(at + 4 - now));
            if (f->function_encoding == PTR_PCREL_S4 && moved.lookup(f->function, now))
                wr32(out + at + 8, (uint32_t)(now - (new_addr + at + 8)));
            const uint8_t e = f->table_encoding;
            uint64_t table;
            if (f->table_at != 0 && (e == PTR_PCREL_S4 || e == 0x13 || e == 0x1C) &&
                read_pointer(old.data(), old.size(), f->table_at, old_addr, e, table) && moved.lookup(table, now)) {
                const size_t to = f->table_at + shift;
                wr32(out + to, (uint32_t)(now - (new_addr + to)));
            }
        }
    }
}

// The index that linkers write for a finished .eh_frame.
inline Bytes frame_index(const Bytes& frames, uint64_t frames_addr, uint64_t addr, size_t size) {
    Bytes out(size);
    if (size < 12) return out;
    const std::vector<Fde> fdes = read_fdes(frames, frames_addr);
    const uint8_t encodings[4] = {1, PTR_PCREL_S4, 0x03, 0x3B};
    memcpy(out.data(), encodings, 4);
    wr32(&out[4], (uint32_t)(frames_addr - (addr + 4)));
    wr32(&out[8], (uint32_t)fdes.size());
    std::vector<std::pair<int32_t, int32_t>> rows;
    for (const Fde& f : fdes) rows.emplace_back((int32_t)(f.function - addr), (int32_t)(frames_addr + f.off - addr));
    merge_sort(rows);
    rows.resize(std::min(rows.size(), (size - 12) / 8));
    for (size_t i = 0; i < rows.size(); ++i) {
        wr32(&out[12 + i * 8], (uint32_t)rows[i].first);
        wr32(&out[16 + i * 8], (uint32_t)rows[i].second);
    }
    return out;
}
