//! What a codec needs inside the sandbox: the five host functions (`docs/engine.md`, section 2),
//! the tree stream (`docs/formats.md`, section 4) and an adaptive range coder.
//!
//! [`main!`] turns one function into a Wasm module, and on a computer into a command that does the
//! same.
#![no_std]

extern crate alloc;

#[cfg(target_arch = "wasm32")]
mod heap;
#[cfg(not(target_arch = "wasm32"))]
pub mod native;
pub mod range;
pub mod tree;

use alloc::{vec, vec::Vec};

#[cfg(not(target_arch = "wasm32"))]
use native::host;
#[cfg(target_arch = "wasm32")]
use wasm as host;

#[cfg(target_arch = "wasm32")]
mod wasm {
    #[link(wasm_import_module = "nomon")]
    unsafe extern "C" {
        pub safe fn input_len(input: i32) -> i64;
        pub fn read(input: i32, offset: i64, ptr: *mut u8, len: i32) -> i32;
        pub fn write(ptr: *const u8, len: i32);
        pub safe fn output_len() -> i64;
        pub fn read_output(offset: i64, ptr: *mut u8, len: i32) -> i32;
    }
}

/// Why a codec gave up. `nomon_run` returns the number, and the host counts anything but 0 as a
/// failed task.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Error {
    /// An input is not a tree stream.
    Tree = 1,
    /// The patch is damaged, or was made for another old tree.
    Patch = 2,
}

pub type Result<T> = core::result::Result<T, Error>;

/// One of the two inputs of a run.
#[derive(Clone, Copy)]
pub struct Input(i32);

pub const OLD: Input = Input(0);
/// The second input of a packer.
pub const NEW: Input = Input(1);
/// The second input of an unpacker.
pub const PATCH: Input = Input(1);

impl Input {
    pub fn len(self) -> u64 {
        host::input_len(self.0) as u64
    }

    pub fn is_empty(self) -> bool {
        self.len() == 0
    }

    /// Fills `buffer` from `offset` on and returns how many bytes there were.
    pub fn read(self, offset: u64, buffer: &mut [u8]) -> usize {
        // A larger offset would look negative to the host and end the run. Nothing is there to read
        // anyway, as behind any other end.
        let offset = i64::try_from(offset).unwrap_or(i64::MAX);
        // SAFETY: the host writes at most `len` bytes to `ptr`, and both describe `buffer`.
        unsafe { host::read(self.0, offset, buffer.as_mut_ptr(), length(buffer)) as usize }
    }

    /// The whole input. The caller decides whether it may be this large.
    pub fn read_all(self) -> Vec<u8> {
        let mut all = vec![0; self.len() as usize];
        self.read(0, &mut all);
        all
    }
}

/// The length of a buffer as the host counts it. No slice of a module is longer, so the compiler
/// leaves the check out there. The host on a computer has no limits, and for a file of 2 GiB or
/// more the low bits alone were a wrong answer.
fn length(buffer: &[u8]) -> i32 {
    let Ok(length) = i32::try_from(buffer.len()) else {
        panic!("the host takes less than 2 GiB at once")
    };
    length
}

/// Appends to the output.
pub fn write(bytes: &[u8]) {
    // SAFETY: the host only reads the `len` bytes at `ptr`, and both describe `bytes`.
    unsafe { host::write(bytes.as_ptr(), length(bytes)) }
}

pub fn output_len() -> u64 {
    host::output_len() as u64
}

/// Reads back what was written, as [`Input::read`] does.
pub fn read_output(offset: u64, buffer: &mut [u8]) -> usize {
    let offset = i64::try_from(offset).unwrap_or(i64::MAX);
    // SAFETY: as in `Input::read`.
    unsafe { host::read_output(offset, buffer.as_mut_ptr(), length(buffer)) as usize }
}

/// Makes a program of `run`, a `fn() -> Result<()>`. On Wasm it is the module's `nomon_run`;
/// elsewhere a command that takes the files `OLD NEW PATCH` or `OLD PATCH NEW` and writes the last.
#[macro_export]
macro_rules! main {
    ($run:path) => {
        #[cfg(target_arch = "wasm32")]
        #[unsafe(no_mangle)]
        extern "C" fn nomon_run() -> i32 {
            $run().map_or_else(|error| error as i32, |()| 0)
        }

        #[cfg(target_arch = "wasm32")]
        #[panic_handler]
        fn panic(_: &core::panic::PanicInfo) -> ! {
            core::arch::wasm32::unreachable()
        }

        #[cfg(not(target_arch = "wasm32"))]
        fn main() -> std::process::ExitCode {
            $crate::native::main($run)
        }
    };
}
