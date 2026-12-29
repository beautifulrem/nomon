#pragma once
// Little-endian loads and stores, and the byte buffers that all streams of a patch are made of.
#include <cstdint>
#include <cstring>
#include <string>
#include <vector>
#ifndef __wasm__
#include <cstdio>
#include <cstdlib>
#endif

using Bytes = std::vector<uint8_t>;

// Nobody could act on an error code: a codec that cannot go on has failed its task.
[[noreturn]] inline void die([[maybe_unused]] const char* why) {
#ifdef __wasm__
    __builtin_trap();
#else
    fprintf(stderr, "error: %s\n", why);
    exit(1);
#endif
}

inline uint16_t rd16(const uint8_t* p) { uint16_t v; memcpy(&v, p, 2); return v; }
inline uint32_t rd32(const uint8_t* p) { uint32_t v; memcpy(&v, p, 4); return v; }
inline uint64_t rd64(const uint8_t* p) { uint64_t v; memcpy(&v, p, 8); return v; }
inline void wr16(uint8_t* p, uint16_t v) { memcpy(p, &v, 2); }
inline void wr32(uint8_t* p, uint32_t v) { memcpy(p, &v, 4); }
inline void wr64(uint8_t* p, uint64_t v) { memcpy(p, &v, 8); }

// Zigzag: small numbers of either sign become small unsigned numbers.
inline uint64_t zigzag(int64_t v) { return ((uint64_t)v << 1) ^ (uint64_t)(v >> 63); }
inline int64_t unzigzag(uint64_t u) { return (int64_t)(u >> 1) ^ -(int64_t)(u & 1); }
inline uint32_t zigzag32(uint32_t v) { return (v << 1) ^ (uint32_t)((int32_t)v >> 31); }
inline uint32_t unzigzag32(uint32_t u) { return (u >> 1) ^ (0u - (u & 1)); }

struct BufW {
    Bytes d;
    void u8(uint8_t v) { d.push_back(v); }
    void u32(uint32_t v) { bytes((const uint8_t*)&v, 4); }
    void uvar(uint64_t v) {
        for (; v >= 0x80; v >>= 7) u8((uint8_t)(v | 0x80));
        u8((uint8_t)v);
    }
    void svar(int64_t v) { uvar(zigzag(v)); }
    void bytes(const uint8_t* p, size_t n) { d.insert(d.end(), p, p + n); }
    void str(const std::string& s) { uvar(s.size()); bytes((const uint8_t*)s.data(), s.size()); }
};

struct BufR {
    const uint8_t* p = nullptr;
    size_t n = 0, pos = 0;
    BufR() = default;
    BufR(const uint8_t* data, size_t size) : p(data), n(size) {}
    explicit BufR(const Bytes& v) : BufR(v.data(), v.size()) {}
    const uint8_t* slice(size_t len) {
        if (len > n - pos) die("end of stream");
        pos += len;
        return p + pos - len;
    }
    uint8_t u8() { return *slice(1); }
    uint32_t u32() { return rd32(slice(4)); }
    uint64_t uvar() {
        uint64_t v = 0;
        for (int shift = 0; shift < 64; shift += 7) {
            uint8_t b = u8();
            if (shift == 63 && b > 1) break;  // the tenth byte has room for one bit
            v |= (uint64_t)(b & 0x7F) << shift;
            if (!(b & 0x80)) return v;
        }
        die("number too long");
    }
    int64_t svar() { return unzigzag(uvar()); }
    // For lengths and counts: what does not fit into the address space cannot be right.
    size_t size() {
        uint64_t v = uvar();
        if (v > INT32_MAX) die("size too large");
        return (size_t)v;
    }
    std::string str() {
        size_t len = size();
        return std::string((const char*)slice(len), len);
    }
};
