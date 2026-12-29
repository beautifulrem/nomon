//! The host on a computer, so that a codec can be tested and compared without Wasm. It has no
//! limits.
use alloc::vec::Vec;
use core::cell::RefCell;
use std::process::ExitCode;
use std::{env, eprintln, fs, thread_local};

use crate::Result;

extern crate std;

#[derive(Default)]
struct Host {
    inputs: [Vec<u8>; 2],
    output: Vec<u8>,
}

thread_local! {
    static HOST: RefCell<Host> = RefCell::default();
}

/// The five functions with the signatures of the Wasm imports.
pub(crate) mod host {
    use super::HOST;

    pub fn input_len(input: i32) -> i64 {
        HOST.with_borrow(|host| host.inputs[input as usize].len() as i64)
    }

    pub fn output_len() -> i64 {
        HOST.with_borrow(|host| host.output.len() as i64)
    }

    pub unsafe fn read(input: i32, offset: i64, ptr: *mut u8, len: i32) -> i32 {
        // SAFETY: the caller owns `len` bytes at `ptr`.
        HOST.with_borrow(|host| unsafe { copy(&host.inputs[input as usize], offset, ptr, len) })
    }

    pub unsafe fn read_output(offset: i64, ptr: *mut u8, len: i32) -> i32 {
        // SAFETY: as in `read`.
        HOST.with_borrow(|host| unsafe { copy(&host.output, offset, ptr, len) })
    }

    pub unsafe fn write(ptr: *const u8, len: i32) {
        // SAFETY: the caller owns `len` bytes at `ptr`.
        let bytes = unsafe { core::slice::from_raw_parts(ptr, len as usize) };
        HOST.with_borrow_mut(|host| host.output.extend_from_slice(bytes));
    }

    unsafe fn copy(from: &[u8], offset: i64, ptr: *mut u8, len: i32) -> i32 {
        let rest = from.get(offset as usize..).unwrap_or_default();
        let count = rest.len().min(len as usize);
        // SAFETY: `count` is at most `len`, and `from` belongs to the host.
        unsafe { ptr.copy_from_nonoverlapping(rest.as_ptr(), count) };
        count as i32
    }
}

/// Runs a packer on `old` and the new tree, or an unpacker on `old` and the patch, and returns the
/// output.
pub fn run(side: fn() -> Result<()>, old: &[u8], second: &[u8]) -> Result<Vec<u8>> {
    struct Clear;
    impl Drop for Clear {
        fn drop(&mut self) {
            _ = HOST.take();
        }
    }
    let _clear = Clear;
    let inputs = [old.to_vec(), second.to_vec()];
    HOST.set(Host { inputs, output: Vec::new() });
    let result = side();
    let host = HOST.take();
    result.map(|()| host.output)
}

/// The command behind [`crate::main!`].
pub fn main(side: fn() -> Result<()>) -> ExitCode {
    let files: Vec<_> = env::args_os().skip(1).collect();
    let [old, second, output] = &files[..] else {
        eprintln!("usage: pack OLD NEW PATCH, or unpack OLD PATCH NEW");
        return ExitCode::from(64);
    };
    let read = |file| fs::read(file).unwrap_or_else(|error| panic!("{file:?}: {error}"));
    match run(side, &read(old), &read(second)) {
        Ok(bytes) => {
            fs::write(output, bytes).unwrap_or_else(|error| panic!("{output:?}: {error}"));
            ExitCode::SUCCESS
        }
        Err(error) => {
            eprintln!("{error:?}");
            ExitCode::from(error as u8)
        }
    }
}

/// Numbers for tests that look random and are the same in every run (SplitMix64).
pub struct Noise(pub u64);

impl Noise {
    pub fn below(&mut self, limit: usize) -> usize {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut x = self.0;
        x = (x ^ x >> 30).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        x = (x ^ x >> 27).wrapping_mul(0x94D0_49BB_1331_11EB);
        (x ^ x >> 31) as usize % limit
    }
}
