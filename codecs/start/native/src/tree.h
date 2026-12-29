#pragma once
// Reads the tree stream of docs/formats.md, section 4, without loading any file of it.
#include "bytes.h"
#include "host.h"

#include <algorithm>

// Part of an input. Large files do not fit into memory twice, so bytes are fetched where they are used.
struct Range {
    int32_t input = 0;
    uint64_t off = 0, size = 0;
    Range part(uint64_t at, uint64_t len) const {
        if (at > size || len > size - at) die("range outside its file");
        return {input, off + at, len};
    }
};

inline void read_into(const Range& r, uint8_t* to) {
    if (r.size > INT32_MAX) die("range too large");
    if (nomon_read(r.input, (int64_t)r.off, to, (int32_t)r.size) != (int32_t)r.size) die("short read");
}

inline Bytes load(const Range& r) {
    if (r.size > INT32_MAX) die("range too large");
    Bytes b((size_t)r.size);
    read_into(r, b.data());
    return b;
}

inline void write_out(const uint8_t* p, size_t n) { nomon_write(p, (int32_t)n); }
inline void write_out(const Bytes& b) { write_out(b.data(), b.size()); }

// Passes a range on in pieces.
template <class Use>
void for_pieces(const Range& r, Use use) {
    constexpr uint64_t PIECE = 1 << 18;
    for (uint64_t at = 0; at < r.size; at += PIECE)
        if (!use(at, load(r.part(at, std::min(PIECE, r.size - at))))) return;
}

inline void copy_out(const Range& r) {
    for_pieces(r, [](uint64_t, const Bytes& piece) { write_out(piece); return true; });
}

struct TreeFile {
    std::string path;
    Range body;
};

inline std::vector<TreeFile> read_tree(int32_t input) {
    constexpr uint64_t HEADER = 1024 + 1 + 20 + 1;  // longest path, zero byte, digits, line break
    std::vector<TreeFile> files;
    const Range all{input, 0, (uint64_t)nomon_input_len(input)};
    for (uint64_t at = 0; at < all.size;) {
        Bytes h = load(all.part(at, std::min(HEADER, all.size - at)));
        size_t zero = std::find(h.begin(), h.end(), 0) - h.begin();
        uint64_t size = 0;
        size_t i = zero + 1;
        for (; i < h.size() && h[i] >= '0' && h[i] <= '9' && size <= (UINT64_MAX - 9) / 10; ++i)
            size = size * 10 + (h[i] - '0');
        if (i >= h.size() || h[i] != '\n') die("not a tree stream");
        TreeFile f{std::string((const char*)h.data(), zero), all.part(at + i + 1, size)};
        at = f.body.off + size;
        files.push_back(std::move(f));
    }
    return files;
}
