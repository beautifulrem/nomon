const nomon = @import("nomon.zig");

var buf: [nomon.CHUNK]u8 = undefined;

export fn nomon_run() i32 {
    const old_raw = nomon.input_len(0);
    const patch_raw = nomon.input_len(1);
    if (old_raw < 0 or patch_raw < 1) return 2;
    const old_len: u64 = @intCast(old_raw);
    const patch_len: u64 = @intCast(patch_raw);
    var mode: [1]u8 = undefined;
    if (!nomon.readExact(1, 0, &mode)) return 2;
    if (mode[0] == nomon.MODE_RAW) {
        const out_len = patch_len - 1;
        if (!nomon.copyStream(1, 1, out_len, &buf)) return 2;
        return if (nomon.output_len() == @as(i64, @intCast(out_len))) 0 else 2;
    }
    if (mode[0] != nomon.MODE_DELTA or patch_len < nomon.HEADER_BYTES) return 2;
    var hdr: [16]u8 = undefined;
    if (!nomon.readExact(1, 1, &hdr)) return 2;
    const prefix = nomon.getU64Le(hdr[0..8]);
    const suffix = nomon.getU64Le(hdr[8..16]);
    if (prefix > old_len or suffix > old_len - prefix) return 2;
    const mid_len = patch_len - nomon.HEADER_BYTES;
    const max_u64: u64 = ~@as(u64, 0);
    if (mid_len > max_u64 - prefix or suffix > max_u64 - (prefix + mid_len)) return 2;
    const expected = prefix + mid_len + suffix;
    if (!nomon.copyStream(0, 0, prefix, &buf) or
        !nomon.copyStream(1, nomon.HEADER_BYTES, mid_len, &buf) or
        !nomon.copyStream(0, old_len - suffix, suffix, &buf))
    {
        return 2;
    }
    return if (nomon.output_len() == @as(i64, @intCast(expected))) 0 else 2;
}
