#ifndef NOMON_ANDROID_DEX_H
#define NOMON_ANDROID_DEX_H
// Dalvik Executable (DEX 035..041) constants, pure-integer SHA-1 & Adler-32, LEB128, and opcode tables.
#include "bytes.h"

constexpr uint32_t DEX_NO_INDEX = 0xFFFFFFFFu;
constexpr uint32_t DEX_ENDIAN = 0x12345678u;
// What the unpacker takes. The packer keeps to the same limits, or its patch could not be unpacked.
constexpr size_t MAX_DEX_SHARDS = 4096, MAX_DEX_PARTS = 32, MAX_DEX_SECTIONS = 64;

enum DexSectionType : uint16_t {
    TY_HEADER = 0x0000,
    TY_STRING_ID = 0x0001,
    TY_TYPE_ID = 0x0002,
    TY_PROTO_ID = 0x0003,
    TY_FIELD_ID = 0x0004,
    TY_METHOD_ID = 0x0005,
    TY_CLASS_DEF = 0x0006,
    TY_CALL_SITE_ID = 0x0007,
    TY_METHOD_HANDLE = 0x0008,
    TY_MAP_LIST = 0x1000,
    TY_TYPE_LIST = 0x1001,
    TY_ANNOT_REF_LIST = 0x1002,
    TY_ANNOT_SET = 0x1003,
    TY_CLASS_DATA = 0x2000,
    TY_CODE = 0x2001,
    TY_STRING_DATA = 0x2002,
    TY_DEBUG_INFO = 0x2003,
    TY_ANNOTATION = 0x2004,
    TY_ENCODED_ARRAY = 0x2005,
    TY_ANNOT_DIR = 0x2006,
    TY_HIDDENAPI = 0xF000,
};

inline uint32_t rotl32(uint32_t x, int n) { return (x << n) | (x >> (32 - n)); }

inline void sha1_block(const uint8_t blk[64], uint32_t h[5]) {
    uint32_t w[80];
    for (int i = 0; i < 16; ++i)
        w[i] = ((uint32_t)blk[4 * i] << 24) | ((uint32_t)blk[4 * i + 1] << 16) |
               ((uint32_t)blk[4 * i + 2] << 8) | blk[4 * i + 3];
    for (int i = 16; i < 80; ++i) w[i] = rotl32(w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16], 1);
    uint32_t a = h[0], b = h[1], c = h[2], d = h[3], e = h[4];
    for (int i = 0; i < 80; ++i) {
        uint32_t f = i < 20 ? ((b & c) | (~b & d)) + 0x5A827999u
                   : i < 40 ? (b ^ c ^ d) + 0x6ED9EBA1u
                   : i < 60 ? ((b & c) | (b & d) | (c & d)) + 0x8F1BBCDCu
                            : (b ^ c ^ d) + 0xCA62C1D6u;
        uint32_t t = rotl32(a, 5) + f + e + w[i];
        e = d; d = c; c = rotl32(b, 30); b = a; a = t;
    }
    h[0] += a; h[1] += b; h[2] += c; h[3] += d; h[4] += e;
}

inline void dex_sha1(const uint8_t* data, size_t len, uint8_t out[20]) {
    uint32_t h[5] = {0x67452301u, 0xEFCDAB89u, 0x98BADCFEu, 0x10325476u, 0xC3D2E1F0u};
    size_t pos = 0;
    for (; pos + 64 <= len; pos += 64) sha1_block(data + pos, h);
    uint8_t tail[128] = {};
    size_t rem = len - pos;
    if (rem) memcpy(tail, data + pos, rem);
    tail[rem] = 0x80;
    size_t pad_len = rem < 56 ? 64 : 128;
    uint64_t bits = (uint64_t)len * 8;
    for (int i = 0; i < 8; ++i) tail[pad_len - 1 - i] = (uint8_t)(bits >> (8 * i));
    sha1_block(tail, h);
    if (pad_len == 128) sha1_block(tail + 64, h);
    for (int i = 0; i < 5; ++i) {
        out[4 * i] = (uint8_t)(h[i] >> 24);
        out[4 * i + 1] = (uint8_t)(h[i] >> 16);
        out[4 * i + 2] = (uint8_t)(h[i] >> 8);
        out[4 * i + 3] = (uint8_t)h[i];
    }
}

inline uint32_t dex_adler32(const uint8_t* data, size_t len) {
    uint32_t a = 1, b = 0;
    for (size_t pos = 0; pos < len;) {
        size_t chunk = len - pos < 5552 ? len - pos : 5552;
        for (size_t i = 0; i < chunk; ++i) {
            a += data[pos + i];
            b += a;
        }
        a %= 65521u;
        b %= 65521u;
        pos += chunk;
    }
    return (b << 16) | a;
}

inline size_t uleb_len(uint32_t v) {
    size_t n = 1;
    for (; v >= 0x80; v >>= 7) ++n;
    return n;
}

inline void put_uleb(Bytes& out, uint32_t v) {
    for (; v >= 0x80; v >>= 7) out.push_back((uint8_t)((v & 0x7Fu) | 0x80u));
    out.push_back((uint8_t)v);
}

inline bool read_uleb(const uint8_t* b, size_t& pos, size_t end, uint32_t& val, bool* canonical = nullptr) {
    const size_t start = pos;
    uint32_t res = 0;
    for (int shift = 0; shift <= 28; shift += 7) {
        if (pos >= end) return false;
        uint8_t c = b[pos++];
        if (shift == 28 && c > 0x0Fu) return false;
        res |= (uint32_t)(c & 0x7Fu) << shift;
        if (c < 0x80u) {
            val = res;
            if (canonical && (pos - start) != uleb_len(res)) *canonical = false;
            return true;
        }
    }
    return false;
}

inline void put_sleb(Bytes& out, int32_t v) {
    uint32_t u = (uint32_t)v;
    for (;;) {
        uint8_t byte = (uint8_t)(u & 0x7Fu);
        u = (u >> 7) | ((u & 0x80000000u) ? 0xFE000000u : 0u);
        if ((u == 0u && !(byte & 0x40u)) || (u == 0xFFFFFFFFu && (byte & 0x40u))) {
            out.push_back(byte);
            return;
        }
        out.push_back((uint8_t)(byte | 0x80u));
    }
}

inline size_t sleb_len(int32_t v) {
    size_t n = 1;
    uint32_t u = (uint32_t)v;
    for (;; ++n) {
        uint8_t byte = (uint8_t)(u & 0x7Fu);
        u = (u >> 7) | ((u & 0x80000000u) ? 0xFE000000u : 0u);
        if ((u == 0u && !(byte & 0x40u)) || (u == 0xFFFFFFFFu && (byte & 0x40u))) return n;
    }
}

inline bool read_sleb(const uint8_t* b, size_t& pos, size_t end, int32_t& val, bool* canonical = nullptr) {
    const size_t start = pos;
    uint32_t res = 0;
    for (int shift = 0; shift <= 28; shift += 7) {
        if (pos >= end) return false;
        uint8_t c = b[pos++];
        if (shift == 28 && (c & 0x78u) != 0x00u && (c & 0x78u) != 0x78u) return false;
        res |= (uint32_t)(c & 0x7Fu) << shift;
        if (c < 0x80u) {
            if (shift < 28 && (c & 0x40u)) res |= ~0u << (shift + 7);
            val = (int32_t)res;
            if (canonical && (pos - start) != sleb_len(val)) *canonical = false;
            return true;
        }
    }
    return false;
}

enum DexRef : uint8_t {
    REF_NONE = 0, REF_STR16, REF_STR32, REF_TYPE, REF_FIELD, REF_METHOD, REF_POLY, REF_CS, REF_MH, REF_PROTO
};

// Width in 16-bit units of a primary Dalvik opcode (0 means unassigned in DEX 035..041).
inline uint8_t dex_op_width(uint8_t op) {
    if (op <= 0x09) return op == 0x00 || op == 0x01 || op == 0x04 || op == 0x07 ? 1 : (op % 3 == 2 ? 2 : 3);
    if (op <= 0x12) return 1;
    if (op == 0x13 || op == 0x15 || op == 0x16 || op == 0x19 || op == 0x1A || op == 0x1C || op == 0x1F || op == 0x20 ||
        op == 0x22 || op == 0x23)
        return 2;
    if (op == 0x14 || op == 0x17 || op == 0x1B || op == 0x24 || op == 0x25 || op == 0x26) return 3;
    if (op == 0x18) return 5;
    if (op == 0x1D || op == 0x1E || op == 0x21 || op == 0x27 || op == 0x28) return 1;
    if (op == 0x29) return 2;
    if (op >= 0x2A && op <= 0x2C) return 3;
    if (op >= 0x2D && op <= 0x3D) return 2;
    if (op >= 0x3E && op <= 0x43) return 0;
    if (op >= 0x44 && op <= 0x6D) return 2;
    if (op >= 0x6E && op <= 0x72) return 3;
    if (op == 0x73) return 0;
    if (op >= 0x74 && op <= 0x78) return 3;
    if (op == 0x79 || op == 0x7A) return 0;
    if (op >= 0x7B && op <= 0x8F) return 1;
    if (op >= 0x90 && op <= 0xAF) return 2;
    if (op >= 0xB0 && op <= 0xCF) return 1;
    if (op >= 0xD0 && op <= 0xE2) return 2;
    if (op >= 0xE3 && op <= 0xF9) return 0;
    if (op == 0xFA || op == 0xFB) return 4;
    if (op == 0xFC || op == 0xFD) return 3;
    return 2;  // 0xFE, 0xFF
}

inline DexRef dex_op_ref(uint8_t op) {
    if (op == 0x1A) return REF_STR16;
    if (op == 0x1B) return REF_STR32;
    if (op == 0x1C || op == 0x1F || op == 0x20 || op == 0x22 || op == 0x23 || op == 0x24 || op == 0x25) return REF_TYPE;
    if (op >= 0x52 && op <= 0x6D) return REF_FIELD;
    if ((op >= 0x6E && op <= 0x72) || (op >= 0x74 && op <= 0x78)) return REF_METHOD;
    if (op == 0xFA || op == 0xFB) return REF_POLY;
    if (op == 0xFC || op == 0xFD) return REF_CS;
    if (op == 0xFE) return REF_MH;
    if (op == 0xFF) return REF_PROTO;
    return REF_NONE;
}

// Step in 16-bit code units at little-endian byte stream p + 2*ip (0 on invalid/truncated insn).
inline uint32_t dex_insn_step_bytes(const uint8_t* p, uint32_t ip, uint32_t insns_sz) {
    const uint16_t word = rd16(p + 2u * ip);
    const uint8_t op = (uint8_t)(word & 0xFFu);
    uint64_t step = 0;
    if (op == 0 && word != 0) {
        if (word == 0x0100u && ip + 1 < insns_sz) step = (uint64_t)rd16(p + 2u * (ip + 1u)) * 2u + 4u;
        else if (word == 0x0200u && ip + 1 < insns_sz) step = (uint64_t)rd16(p + 2u * (ip + 1u)) * 4u + 2u;
        else if (word == 0x0300u && ip + 3 < insns_sz) {
            uint64_t ew = rd16(p + 2u * (ip + 1u));
            uint64_t cnt = (uint64_t)rd16(p + 2u * (ip + 2u)) | ((uint64_t)rd16(p + 2u * (ip + 3u)) << 16);
            step = (ew * cnt + 1u) / 2u + 4u;
        } else return 0;
    } else {
        step = dex_op_width(op);
    }
    if (step == 0 || step > insns_sz - ip) return 0;
    return (uint32_t)step;
}

struct DexSec {
    uint16_t type = 0, unused = 0;
    uint32_t count = 0, offset = 0, byte_len = 0;
    std::vector<uint32_t> item_offs;  // count + 1 physical offsets [start .. end] for variable-length items
};

struct LogicalDex {
    uint8_t ver = 39, hdr_flags = 3;
    uint8_t raw_sig[20] = {};
    uint32_t raw_csum = 0;
    uint32_t hoff = 0, fsize = 0, link_size = 0, link_off = 0, map_off = 0, data_size = 0, data_off = 0;
    uint32_t hdr_tables[12] = {};
    bool std_tables = true;
    std::vector<DexSec> secs;

    const DexSec* find(uint16_t type) const {
        for (const DexSec& s : secs) if (s.type == type) return &s;
        return nullptr;
    }
};

struct DexFile {
    Bytes raw;
    std::vector<LogicalDex> parts;
};

#endif
