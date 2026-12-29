#include "nomon.h"

static uint8_t buf_a[NOMON_CHUNK];
static uint8_t buf_b[NOMON_CHUNK];

static int common_prefix(uint64_t limit, uint64_t *out) {
    uint64_t offset = 0;
    while (offset < limit) {
        uint64_t left = limit - offset;
        uint32_t want = left < NOMON_CHUNK ? (uint32_t)left : NOMON_CHUNK;
        if (!nomon_read_exact(0, offset, buf_a, want) || !nomon_read_exact(1, offset, buf_b, want)) {
            return 0;
        }
        for (uint32_t i = 0; i < want; i++) {
            if (buf_a[i] != buf_b[i]) {
                *out = offset + i;
                return 1;
            }
        }
        offset += want;
    }
    *out = limit;
    return 1;
}

static int common_suffix(uint64_t old_len, uint64_t new_len, uint64_t limit, uint64_t *out) {
    uint64_t matched = 0;
    while (matched < limit) {
        uint64_t left = limit - matched;
        uint32_t want = left < NOMON_CHUNK ? (uint32_t)left : NOMON_CHUNK;
        if (!nomon_read_exact(0, old_len - matched - want, buf_a, want) ||
            !nomon_read_exact(1, new_len - matched - want, buf_b, want)) {
            return 0;
        }
        for (uint32_t i = 0; i < want; i++) {
            if (buf_a[want - 1 - i] != buf_b[want - 1 - i]) {
                *out = matched + i;
                return 1;
            }
        }
        matched += want;
    }
    *out = limit;
    return 1;
}

NOMON_EXPORT("nomon_run")
int32_t nomon_run(void) {
    int64_t old_raw = nomon_input_len(0);
    int64_t new_raw = nomon_input_len(1);
    if (old_raw < 0 || new_raw < 0) {
        return 1;
    }
    uint64_t old_len = (uint64_t)old_raw;
    uint64_t new_len = (uint64_t)new_raw;
    uint64_t min_len = old_len < new_len ? old_len : new_len;
    uint64_t prefix = 0;
    uint64_t suffix = 0;
    if (!common_prefix(min_len, &prefix) || !common_suffix(old_len, new_len, min_len - prefix, &suffix)) {
        return 1;
    }
    uint64_t mid_len = new_len - prefix - suffix;
    uint64_t delta_size = mid_len <= UINT64_MAX - NOMON_HEADER_BYTES ? NOMON_HEADER_BYTES + mid_len : UINT64_MAX;
    uint64_t raw_size = new_len < UINT64_MAX ? 1ULL + new_len : UINT64_MAX;
    uint64_t expected;
    if (delta_size < raw_size) {
        uint8_t header[NOMON_HEADER_BYTES];
        header[0] = NOMON_MODE_DELTA;
        nomon_put_u64_le(header + 1, prefix);
        nomon_put_u64_le(header + 9, suffix);
        nomon_write(header, (int32_t)NOMON_HEADER_BYTES);
        if (!nomon_copy_stream(1, prefix, mid_len, buf_a)) {
            return 1;
        }
        expected = delta_size;
    } else {
        uint8_t mode = NOMON_MODE_RAW;
        nomon_write(&mode, 1);
        if (!nomon_copy_stream(1, 0, new_len, buf_a)) {
            return 1;
        }
        expected = raw_size;
    }
    return nomon_output_len() == (int64_t)expected ? 0 : 1;
}
