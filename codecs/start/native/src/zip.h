#pragma once
// ZIP archives, APKs among them: the data of the entries and everything else.
#include "sort.h"
#include "tree.h"

struct ZipEntry {
    std::string name;
    uint16_t method;                     // 0 = not compressed
    uint32_t size, header, data, record;  // compressed size; places of local header, data and directory record
};

struct Zip {
    Range file;
    std::vector<ZipEntry> entries;  // as in the directory
    std::vector<uint32_t> order;    // the same by position in the file
    uint32_t directory = 0, directory_size = 0, end = 0;
    Range data(const ZipEntry& e) const { return file.part(e.data, e.size); }
};

// Finds the record at the very end that points to the directory.
inline bool read_zip_end(Zip& z) {
    constexpr uint64_t END = 22, LONGEST_COMMENT = 65535;
    constexpr uint32_t MAGIC_END = 0x06054b50;
    const uint64_t n = z.file.size;
    if (n < END) return false;
    const uint64_t start = n - std::min(n, END + LONGEST_COMMENT);
    const Bytes tail = load(z.file.part(start, n - start));
    for (size_t p = tail.size() - END + 1; p-- > 0;) {
        const uint8_t* d = &tail[p];
        if (rd32(d) != MAGIC_END || p + END + rd16(d + 20) != tail.size()) continue;
        const bool one_disk = rd16(d + 4) == 0 && rd16(d + 6) == 0;
        z.end = (uint32_t)(start + p);
        z.directory_size = rd32(d + 12);
        z.directory = rd32(d + 16);
        z.entries.resize(rd16(d + 10));
        return one_disk && z.entries.size() < 0xFFFF && (uint64_t)z.directory + z.directory_size <= n;
    }
    return false;
}

inline bool read_zip_entry(const Zip& z, const Bytes& directory, size_t& pos, ZipEntry& e) {
    constexpr size_t RECORD = 46, HEADER = 30;
    constexpr uint32_t MAGIC_RECORD = 0x02014b50, MAGIC_HEADER = 0x04034b50;
    if (directory.size() - pos < RECORD || rd32(&directory[pos]) != MAGIC_RECORD) return false;
    const uint8_t* d = &directory[pos];
    const size_t name = rd16(d + 28), size = RECORD + name + rd16(d + 30) + rd16(d + 32);
    if (directory.size() - pos < size) return false;
    e = {std::string((const char*)d + RECORD, name), rd16(d + 10), rd32(d + 20), rd32(d + 42), 0,
         z.directory + (uint32_t)pos};
    pos += size;
    if ((uint64_t)e.header + HEADER > z.file.size) return false;
    const Bytes h = load(z.file.part(e.header, HEADER));
    if (rd32(h.data()) != MAGIC_HEADER) return false;
    const uint64_t data = (uint64_t)e.header + HEADER + rd16(&h[26]) + rd16(&h[28]);
    e.data = (uint32_t)data;
    return data + e.size <= z.file.size;
}

// False for archives whose parts overlap or that this engine cannot rebuild for another reason.
inline bool read_zip(const Range& file, Zip& z) {
    z = {};
    z.file = file;
    if (!read_zip_end(z)) return false;
    const Bytes directory = load(file.part(z.directory, z.directory_size));
    size_t pos = 0;
    for (ZipEntry& e : z.entries)
        if (!read_zip_entry(z, directory, pos, e)) return false;
    if (pos != directory.size()) return false;

    for (uint32_t i = 0; i < z.entries.size(); ++i) z.order.push_back(i);
    merge_sort(z.order, [&](uint32_t a, uint32_t b) { return z.entries[a].data < z.entries[b].data; });
    uint64_t at = 0;
    for (uint32_t i : z.order) {
        const ZipEntry& e = z.entries[i];
        const uint64_t end = (uint64_t)e.data + e.size;
        const bool in_directory = end > z.directory && e.data < (uint64_t)z.directory + z.directory_size;
        if (e.header < at || (e.size > 0 && in_directory)) return false;
        at = end;
    }
    return true;
}

// The archive without the data of its entries. The places of the local headers are cleared, because they follow from
// the sizes.
inline Bytes zip_frame(const Zip& z) {
    Bytes frame;
    size_t directory = z.directory;
    auto append = [&](uint64_t from, uint64_t to) {
        const size_t n = frame.size();
        frame.resize(n + (size_t)(to - from));
        read_into(z.file.part(from, to - from), frame.data() + n);
    };
    uint64_t at = 0;
    for (uint32_t i : z.order) {
        const ZipEntry& e = z.entries[i];
        append(at, e.data);
        at = (uint64_t)e.data + e.size;
        if (e.data < z.directory) directory -= e.size;
    }
    append(at, z.file.size);
    for (const ZipEntry& e : z.entries) wr32(&frame[directory + (e.record - z.directory) + 42], 0);
    return frame;
}
