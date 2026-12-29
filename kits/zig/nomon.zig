// Minimal freestanding Zig interface to the Nomon sandbox (docs/engine.md, section 2).
// Uses no standard library and zero WASI imports: only the five functions from module "nomon".
//
// Wire format (shared across Rust, C, and Zig starter kits):
// - 0x00 + raw new tree bytes
// - 0x01 + u64le prefix_len + u64le suffix_len + literal middle bytes

pub const MODE_RAW: u8 = 0;
pub const MODE_DELTA: u8 = 1;
pub const HEADER_BYTES: u64 = 17;
pub const CHUNK: usize = 65_536;

pub extern "nomon" fn input_len(input: i32) i64;
pub extern "nomon" fn read(input: i32, offset: i64, ptr: [*]u8, len: i32) i32;
pub extern "nomon" fn write(ptr: [*]const u8, len: i32) void;
pub extern "nomon" fn output_len() i64;
pub extern "nomon" fn read_output(offset: i64, ptr: [*]u8, len: i32) i32;

pub fn readExact(input: i32, start_offset: u64, buf: []u8) bool {
    var offset = start_offset;
    var rest = buf;
    while (rest.len > 0) {
        const got = read(input, @intCast(offset), rest.ptr, @intCast(rest.len));
        if (got <= 0) return false;
        const n: usize = @intCast(got);
        if (n > rest.len) return false;
        offset += n;
        rest = rest[n..];
    }
    return true;
}

pub fn copyStream(input: i32, start_offset: u64, count: u64, buf: *[CHUNK]u8) bool {
    var offset = start_offset;
    var remaining = count;
    while (remaining > 0) {
        const want: usize = if (remaining < CHUNK) @intCast(remaining) else CHUNK;
        if (!readExact(input, offset, buf[0..want])) return false;
        write(buf[0..want].ptr, @intCast(want));
        offset += want;
        remaining -= want;
    }
    return true;
}

pub fn putU64Le(dst: *[8]u8, value: u64) void {
    var i: usize = 0;
    while (i < 8) : (i += 1) {
        dst[i] = @intCast((value >> @intCast(i * 8)) & 0xff);
    }
}

pub fn getU64Le(src: *const [8]u8) u64 {
    var value: u64 = 0;
    var i: usize = 0;
    while (i < 8) : (i += 1) {
        value |= @as(u64, src[i]) << @intCast(i * 8);
    }
    return value;
}
