//! Minimal zero-dependency starter codec in Rust (`#![no_std]` on `wasm32`).
//!
//! Wire format (shared across Rust, C, and Zig starter kits):
//! - `0x00` + raw new tree bytes
//! - `0x01` + `u64le prefix_len` + `u64le suffix_len` + literal middle bytes
#![no_std]

pub const MODE_RAW: u8 = 0;
pub const MODE_DELTA: u8 = 1;
pub const HEADER_BYTES: u64 = 17;
pub const CHUNK: usize = 65_536;

/// The five host functions from `docs/engine.md`, section 2.
pub trait Host {
    fn input_len(&self, input: i32) -> i64;
    fn read(&self, input: i32, offset: i64, buf: &mut [u8]) -> i32;
    fn write(&self, buf: &[u8]);
    fn output_len(&self) -> i64;
    fn read_output(&self, offset: i64, buf: &mut [u8]) -> i32;
}

/// Wasm host bindings: imports only from module `nomon`, with zero WASI imports.
#[cfg(target_arch = "wasm32")]
pub struct WasmHost;

#[cfg(target_arch = "wasm32")]
#[link(wasm_import_module = "nomon")]
unsafe extern "C" {
    fn input_len(input: i32) -> i64;
    fn read(input: i32, offset: i64, ptr: *mut u8, len: i32) -> i32;
    fn write(ptr: *const u8, len: i32);
    fn output_len() -> i64;
    fn read_output(offset: i64, ptr: *mut u8, len: i32) -> i32;
}

#[cfg(target_arch = "wasm32")]
impl Host for WasmHost {
    fn input_len(&self, input: i32) -> i64 {
        unsafe { input_len(input) }
    }

    fn read(&self, input: i32, offset: i64, buf: &mut [u8]) -> i32 {
        unsafe { read(input, offset, buf.as_mut_ptr(), buf.len() as i32) }
    }

    fn write(&self, buf: &[u8]) {
        unsafe { write(buf.as_ptr(), buf.len() as i32) }
    }

    fn output_len(&self) -> i64 {
        unsafe { output_len() }
    }

    fn read_output(&self, offset: i64, buf: &mut [u8]) -> i32 {
        unsafe { read_output(offset, buf.as_mut_ptr(), buf.len() as i32) }
    }
}

pub fn read_exact(host: &impl Host, input: i32, mut offset: u64, mut buf: &mut [u8]) -> bool {
    while !buf.is_empty() {
        let got = host.read(input, offset as i64, buf);
        if got <= 0 {
            return false;
        }
        let n = got as usize;
        if n > buf.len() {
            return false;
        }
        offset += n as u64;
        buf = &mut buf[n..];
    }
    true
}

fn copy_stream(
    host: &impl Host,
    input: i32,
    mut offset: u64,
    mut remaining: u64,
    buf: &mut [u8; CHUNK],
) -> bool {
    while remaining > 0 {
        let want = remaining.min(CHUNK as u64) as usize;
        if !read_exact(host, input, offset, &mut buf[..want]) {
            return false;
        }
        host.write(&buf[..want]);
        offset += want as u64;
        remaining -= want as u64;
    }
    true
}

fn common_prefix(
    host: &impl Host,
    limit: u64,
    a: &mut [u8; CHUNK],
    b: &mut [u8; CHUNK],
) -> Option<u64> {
    let mut offset = 0u64;
    while offset < limit {
        let want = (limit - offset).min(CHUNK as u64) as usize;
        if !read_exact(host, 0, offset, &mut a[..want])
            || !read_exact(host, 1, offset, &mut b[..want])
        {
            return None;
        }
        for i in 0..want {
            if a[i] != b[i] {
                return Some(offset + i as u64);
            }
        }
        offset += want as u64;
    }
    Some(limit)
}

fn common_suffix(
    host: &impl Host,
    old_len: u64,
    new_len: u64,
    limit: u64,
    a: &mut [u8; CHUNK],
    b: &mut [u8; CHUNK],
) -> Option<u64> {
    let mut matched = 0u64;
    while matched < limit {
        let want = (limit - matched).min(CHUNK as u64) as usize;
        let old_off = old_len - matched - want as u64;
        let new_off = new_len - matched - want as u64;
        if !read_exact(host, 0, old_off, &mut a[..want])
            || !read_exact(host, 1, new_off, &mut b[..want])
        {
            return None;
        }
        for i in 0..want {
            if a[want - 1 - i] != b[want - 1 - i] {
                return Some(matched + i as u64);
            }
        }
        matched += want as u64;
    }
    Some(limit)
}

pub fn pack_with(host: &impl Host, a: &mut [u8; CHUNK], b: &mut [u8; CHUNK]) -> i32 {
    let old_raw = host.input_len(0);
    let new_raw = host.input_len(1);
    if old_raw < 0 || new_raw < 0 {
        return 1;
    }
    let (old_len, new_len) = (old_raw as u64, new_raw as u64);
    let min_len = old_len.min(new_len);
    let Some(prefix) = common_prefix(host, min_len, a, b) else {
        return 1;
    };
    let Some(suffix) = common_suffix(host, old_len, new_len, min_len - prefix, a, b) else {
        return 1;
    };
    let mid_len = new_len - prefix - suffix;
    let delta_size = HEADER_BYTES.saturating_add(mid_len);
    let raw_size = 1u64.saturating_add(new_len);
    let expected = if delta_size < raw_size {
        let mut header = [0u8; HEADER_BYTES as usize];
        header[0] = MODE_DELTA;
        header[1..9].copy_from_slice(&prefix.to_le_bytes());
        header[9..17].copy_from_slice(&suffix.to_le_bytes());
        host.write(&header);
        if !copy_stream(host, 1, prefix, mid_len, a) {
            return 1;
        }
        delta_size
    } else {
        host.write(&[MODE_RAW]);
        if !copy_stream(host, 1, 0, new_len, a) {
            return 1;
        }
        raw_size
    };
    if host.output_len() == expected as i64 { 0 } else { 1 }
}

pub fn unpack_with(host: &impl Host, buf: &mut [u8; CHUNK]) -> i32 {
    let old_raw = host.input_len(0);
    let patch_raw = host.input_len(1);
    if old_raw < 0 || patch_raw < 1 {
        return 2;
    }
    let (old_len, patch_len) = (old_raw as u64, patch_raw as u64);
    let mut mode = [0u8; 1];
    if !read_exact(host, 1, 0, &mut mode) {
        return 2;
    }
    if mode[0] == MODE_RAW {
        let out_len = patch_len - 1;
        if !copy_stream(host, 1, 1, out_len, buf) {
            return 2;
        }
        return if host.output_len() == out_len as i64 { 0 } else { 2 };
    }
    if mode[0] != MODE_DELTA || patch_len < HEADER_BYTES {
        return 2;
    }
    let mut hdr = [0u8; 16];
    if !read_exact(host, 1, 1, &mut hdr) {
        return 2;
    }
    let prefix =
        u64::from_le_bytes([hdr[0], hdr[1], hdr[2], hdr[3], hdr[4], hdr[5], hdr[6], hdr[7]]);
    let suffix =
        u64::from_le_bytes([hdr[8], hdr[9], hdr[10], hdr[11], hdr[12], hdr[13], hdr[14], hdr[15]]);
    if prefix > old_len || suffix > old_len - prefix {
        return 2;
    }
    let mid_len = patch_len - HEADER_BYTES;
    let Some(expected) = prefix.checked_add(mid_len).and_then(|v| v.checked_add(suffix)) else {
        return 2;
    };
    if !copy_stream(host, 0, 0, prefix, buf)
        || !copy_stream(host, 1, HEADER_BYTES, mid_len, buf)
        || !copy_stream(host, 0, old_len - suffix, suffix, buf)
    {
        return 2;
    }
    if host.output_len() == expected as i64 { 0 } else { 2 }
}

#[cfg(test)]
mod tests {
    extern crate std;
    use super::*;
    use core::cell::RefCell;
    use std::vec;
    use std::vec::Vec;

    struct MemHost {
        inputs: [Vec<u8>; 2],
        out: RefCell<Vec<u8>>,
    }

    impl Host for MemHost {
        fn input_len(&self, input: i32) -> i64 {
            self.inputs[input as usize].len() as i64
        }

        fn read(&self, input: i32, offset: i64, buf: &mut [u8]) -> i32 {
            let src = &self.inputs[input as usize];
            let start = (offset as usize).min(src.len());
            let n = buf.len().min(src.len() - start);
            buf[..n].copy_from_slice(&src[start..start + n]);
            n as i32
        }

        fn write(&self, buf: &[u8]) {
            self.out.borrow_mut().extend_from_slice(buf);
        }

        fn output_len(&self) -> i64 {
            self.out.borrow().len() as i64
        }

        fn read_output(&self, offset: i64, buf: &mut [u8]) -> i32 {
            let src = self.out.borrow();
            let start = (offset as usize).min(src.len());
            let n = buf.len().min(src.len() - start);
            buf[..n].copy_from_slice(&src[start..start + n]);
            n as i32
        }
    }

    fn round_trip(old: &[u8], new: &[u8]) -> Vec<u8> {
        let (mut a, mut b) = ([0u8; CHUNK], [0u8; CHUNK]);
        let pack_host = MemHost { inputs: [old.to_vec(), new.to_vec()], out: RefCell::default() };
        assert_eq!(pack_with(&pack_host, &mut a, &mut b), 0);
        let patch = pack_host.out.into_inner();
        let unpack_host =
            MemHost { inputs: [old.to_vec(), patch.clone()], out: RefCell::default() };
        assert_eq!(unpack_with(&unpack_host, &mut a), 0);
        assert_eq!(unpack_host.out.into_inner(), new);
        patch
    }

    #[test]
    fn round_trip_cases() {
        assert_eq!(round_trip(b"", b""), vec![MODE_RAW]);
        assert_eq!(round_trip(b"", b"hi"), b"\x00hi");
        let big = vec![b'a'; 100_000];
        assert_eq!(round_trip(&big, &big).len(), HEADER_BYTES as usize);
        let mut edited = big.clone();
        edited[40_000..40_004].copy_from_slice(b"test");
        let patch = round_trip(&big, &edited);
        assert_eq!(patch.len(), HEADER_BYTES as usize + 4);
    }

    #[test]
    fn rejects_damaged_patches() {
        let mut buf = [0u8; CHUNK];
        for bad in [
            b"".as_slice(),
            b"\x02",
            b"\x01short",
            &[1, 10, 0, 0, 0, 0, 0, 0, 0, 10, 0, 0, 0, 0, 0, 0, 0],
        ] {
            let host =
                MemHost { inputs: [b"12345".to_vec(), bad.to_vec()], out: RefCell::default() };
            assert_ne!(unpack_with(&host, &mut buf), 0);
        }
    }
}
