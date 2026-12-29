#pragma once
/*
 * Minimal freestanding C interface to the Nomon sandbox (docs/engine.md, section 2).
 * Declares all five host functions from module "nomon", with zero WASI or libc imports.
 *
 * Wire format (shared across Rust, C, and Zig starter kits):
 * - 0x00 + raw new tree bytes
 * - 0x01 + u64le prefix_len + u64le suffix_len + literal middle bytes
 */
#include <stdint.h>

#define NOMON_MODE_RAW 0
#define NOMON_MODE_DELTA 1
#define NOMON_HEADER_BYTES 17ULL
#define NOMON_CHUNK 65536U

#ifdef __wasm__
#define NOMON_IMPORT(name) __attribute__((import_module("nomon"), import_name(name)))
#define NOMON_EXPORT(name) __attribute__((export_name(name)))
#else
#define NOMON_IMPORT(name)
#define NOMON_EXPORT(name)
#endif

NOMON_IMPORT("input_len") int64_t nomon_input_len(int32_t input);
NOMON_IMPORT("read") int32_t nomon_read(int32_t input, int64_t offset, void *to, int32_t len);
NOMON_IMPORT("write") void nomon_write(const void *from, int32_t len);
NOMON_IMPORT("output_len") int64_t nomon_output_len(void);
NOMON_IMPORT("read_output") int32_t nomon_read_output(int64_t offset, void *to, int32_t len);

static inline int nomon_read_exact(int32_t input, uint64_t offset, uint8_t *buf, uint32_t len) {
    while (len > 0) {
        int32_t got = nomon_read(input, (int64_t)offset, buf, (int32_t)len);
        if (got <= 0 || (uint32_t)got > len) {
            return 0;
        }
        offset += (uint64_t)got;
        buf += got;
        len -= (uint32_t)got;
    }
    return 1;
}

static inline int nomon_copy_stream(int32_t input, uint64_t offset, uint64_t remaining, uint8_t *buf) {
    while (remaining > 0) {
        uint32_t want = remaining < NOMON_CHUNK ? (uint32_t)remaining : NOMON_CHUNK;
        if (!nomon_read_exact(input, offset, buf, want)) {
            return 0;
        }
        nomon_write(buf, (int32_t)want);
        offset += want;
        remaining -= want;
    }
    return 1;
}

static inline void nomon_put_u64_le(uint8_t *dst, uint64_t value) {
    for (uint32_t i = 0; i < 8; i++) {
        dst[i] = (uint8_t)((value >> (i * 8)) & 0xffU);
    }
}

static inline uint64_t nomon_get_u64_le(const uint8_t *src) {
    uint64_t value = 0;
    for (uint32_t i = 0; i < 8; i++) {
        value |= ((uint64_t)src[i]) << (i * 8);
    }
    return value;
}
