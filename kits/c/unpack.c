#include "nomon.h"

static uint8_t buf[NOMON_CHUNK];

NOMON_EXPORT("nomon_run")
int32_t nomon_run(void) {
    int64_t old_raw = nomon_input_len(0);
    int64_t patch_raw = nomon_input_len(1);
    if (old_raw < 0 || patch_raw < 1) {
        return 2;
    }
    uint64_t old_len = (uint64_t)old_raw;
    uint64_t patch_len = (uint64_t)patch_raw;
    uint8_t mode = 0;
    if (!nomon_read_exact(1, 0, &mode, 1)) {
        return 2;
    }
    if (mode == NOMON_MODE_RAW) {
        uint64_t out_len = patch_len - 1;
        if (!nomon_copy_stream(1, 1, out_len, buf)) {
            return 2;
        }
        return nomon_output_len() == (int64_t)out_len ? 0 : 2;
    }
    if (mode != NOMON_MODE_DELTA || patch_len < NOMON_HEADER_BYTES) {
        return 2;
    }
    uint8_t hdr[16];
    if (!nomon_read_exact(1, 1, hdr, 16)) {
        return 2;
    }
    uint64_t prefix = nomon_get_u64_le(hdr);
    uint64_t suffix = nomon_get_u64_le(hdr + 8);
    if (prefix > old_len || suffix > old_len - prefix) {
        return 2;
    }
    uint64_t mid_len = patch_len - NOMON_HEADER_BYTES;
    if (mid_len > UINT64_MAX - prefix || suffix > UINT64_MAX - (prefix + mid_len)) {
        return 2;
    }
    uint64_t expected = prefix + mid_len + suffix;
    if (!nomon_copy_stream(0, 0, prefix, buf) || !nomon_copy_stream(1, NOMON_HEADER_BYTES, mid_len, buf) ||
        !nomon_copy_stream(0, old_len - suffix, suffix, buf)) {
        return 2;
    }
    return nomon_output_len() == (int64_t)expected ? 0 : 2;
}
