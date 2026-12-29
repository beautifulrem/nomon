const nomon = @import("nomon.zig");

var buf_a: [nomon.CHUNK]u8 = undefined;
var buf_b: [nomon.CHUNK]u8 = undefined;

fn commonPrefix(limit: u64) ?u64 {
    var offset: u64 = 0;
    while (offset < limit) {
        const left = limit - offset;
        const want: usize = if (left < nomon.CHUNK) @intCast(left) else nomon.CHUNK;
        if (!nomon.readExact(0, offset, buf_a[0..want]) or
            !nomon.readExact(1, offset, buf_b[0..want]))
        {
            return null;
        }
        var i: usize = 0;
        while (i < want) : (i += 1) {
            if (buf_a[i] != buf_b[i]) return offset + i;
        }
        offset += want;
    }
    return limit;
}

fn commonSuffix(old_len: u64, new_len: u64, limit: u64) ?u64 {
    var matched: u64 = 0;
    while (matched < limit) {
        const left = limit - matched;
        const want: usize = if (left < nomon.CHUNK) @intCast(left) else nomon.CHUNK;
        if (!nomon.readExact(0, old_len - matched - want, buf_a[0..want]) or
            !nomon.readExact(1, new_len - matched - want, buf_b[0..want]))
        {
            return null;
        }
        var i: usize = 0;
        while (i < want) : (i += 1) {
            if (buf_a[want - 1 - i] != buf_b[want - 1 - i]) return matched + i;
        }
        matched += want;
    }
    return limit;
}

export fn nomon_run() i32 {
    const old_raw = nomon.input_len(0);
    const new_raw = nomon.input_len(1);
    if (old_raw < 0 or new_raw < 0) return 1;
    const old_len: u64 = @intCast(old_raw);
    const new_len: u64 = @intCast(new_raw);
    const min_len = if (old_len < new_len) old_len else new_len;
    const prefix = commonPrefix(min_len) orelse return 1;
    const suffix = commonSuffix(old_len, new_len, min_len - prefix) orelse return 1;
    const mid_len = new_len - prefix - suffix;
    const max_u64: u64 = ~@as(u64, 0);
    const delta_size = if (mid_len <= max_u64 - nomon.HEADER_BYTES) nomon.HEADER_BYTES + mid_len else max_u64;
    const raw_size = if (new_len < max_u64) 1 + new_len else max_u64;
    const expected = if (delta_size < raw_size) blk: {
        var header: [17]u8 = undefined;
        header[0] = nomon.MODE_DELTA;
        nomon.putU64Le(header[1..9], prefix);
        nomon.putU64Le(header[9..17], suffix);
        nomon.write(&header, 17);
        if (!nomon.copyStream(1, prefix, mid_len, &buf_a)) return 1;
        break :blk delta_size;
    } else blk: {
        var mode = [1]u8{nomon.MODE_RAW};
        nomon.write(&mode, 1);
        if (!nomon.copyStream(1, 0, new_len, &buf_a)) return 1;
        break :blk raw_size;
    };
    return if (nomon.output_len() == @as(i64, @intCast(expected))) 0 else 1;
}
