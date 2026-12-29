//! The five functions that a codec may call, and the limits that apply while it runs.
//!
//! Every call works in the same order, so that every host ends a bad one in the same way:
//! check the arguments, charge the fuel, check the output limit, copy.

use crate::code::{Code, Stop};
use crate::engine::HostPrice;
use sha2::{Digest, Sha256};
use std::fs::File;
use std::io;
use std::ops::Range;
use std::os::unix::fs::FileExt;
use wasmtime::{Caller, Engine, Extern, Linker, Memory, ResourceLimiter, Result};

pub struct Input {
    pub file: File,
    pub size: u64,
}

pub struct Host {
    pub inputs: Vec<Input>,
    pub output: Output,
    pub price: HostPrice,
    pub max_memory: usize,
    pub max_table: usize,
    /// Guest memory only grows, so its last size is its largest.
    pub memory_size: usize,
    /// Kept after the first call: a lookup by name in every call would be slow.
    pub memory: Option<Memory>,
}

pub fn linker(engine: &Engine) -> Result<Linker<Host>> {
    let mut linker = Linker::new(engine);
    linker
        .func_wrap("nomon", "input_len", input_len)?
        .func_wrap("nomon", "read", read)?
        .func_wrap("nomon", "write", write)?
        .func_wrap("nomon", "output_len", output_len)?
        .func_wrap("nomon", "read_output", read_output)?;
    Ok(linker)
}

fn input_len(mut caller: Caller<'_, Host>, input: i32) -> Result<i64> {
    let size = caller.data().input(input)?.size;
    charge(&mut caller, 0)?;
    Ok(size.try_into()?)
}

fn read(mut caller: Caller<'_, Host>, input: i32, offset: i64, ptr: i32, len: i32) -> Result<i32> {
    let size = caller.data().input(input)?.size;
    let (memory, range, offset) = span(&mut caller, offset, ptr, len, size)?;
    let (bytes, host) = memory.data_and_store_mut(&mut caller);
    host.input(input)?.file.read_exact_at(&mut bytes[range.clone()], offset)?;
    Ok(range.len().try_into()?)
}

fn write(mut caller: Caller<'_, Host>, ptr: i32, len: i32) -> Result<()> {
    let (memory, range) = guest_range(&mut caller, ptr, len)?;
    charge(&mut caller, range.len() as u64)?;
    let (bytes, host) = memory.data_and_store_mut(&mut caller);
    host.output.append(&bytes[range])
}

fn output_len(mut caller: Caller<'_, Host>) -> Result<i64> {
    charge(&mut caller, 0)?;
    Ok(caller.data().output.size().try_into()?)
}

fn read_output(mut caller: Caller<'_, Host>, offset: i64, ptr: i32, len: i32) -> Result<i32> {
    let size = caller.data().output.size();
    let (memory, range, offset) = span(&mut caller, offset, ptr, len, size)?;
    let (bytes, host) = memory.data_and_store_mut(&mut caller);
    host.output.read_back(offset, &mut bytes[range.clone()])?;
    Ok(range.len().try_into()?)
}

/// Checks and pays for a copy out of `size` bytes. The range is cut to what is there.
fn span(
    caller: &mut Caller<'_, Host>,
    offset: i64,
    ptr: i32,
    len: i32,
    size: u64,
) -> Result<(Memory, Range<usize>, u64)> {
    let offset = u64::try_from(offset).map_err(|_| Stop(Code::BadCall))?;
    let (memory, range) = guest_range(caller, ptr, len)?;
    let count = size.saturating_sub(offset).min(range.len() as u64);
    charge(caller, count)?;
    Ok((memory, range.start..range.start + count as usize, offset))
}

fn guest_range(
    caller: &mut Caller<'_, Host>,
    ptr: i32,
    len: i32,
) -> Result<(Memory, Range<usize>)> {
    let memory = match caller.data().memory {
        Some(memory) => memory,
        None => {
            let export = caller.get_export("memory").and_then(Extern::into_memory);
            let memory = export.ok_or(Stop(Code::Host))?;
            caller.data_mut().memory = Some(memory);
            memory
        }
    };
    // Addresses are unsigned in Wasm, lengths of this interface are not.
    let start = ptr as u32 as usize;
    let len = usize::try_from(len).map_err(|_| Stop(Code::BadCall))?;
    let range = start..start + len;
    if range.end > memory.data_size(&caller) {
        return Err(Stop(Code::BadCall).into());
    }
    Ok((memory, range))
}

/// A tank starts one unit above the limit (`job.rs`), so an empty one means "more than allowed".
fn charge(caller: &mut Caller<'_, Host>, bytes: u64) -> Result<()> {
    let price = caller.data().price;
    let cost = price.call + price.byte * bytes;
    let left = caller.get_fuel()?;
    if left <= cost {
        return Err(Stop(Code::Fuel).into());
    }
    caller.set_fuel(left - cost)
}

impl Host {
    fn input(&self, number: i32) -> Result<&Input, Stop> {
        let input = usize::try_from(number).ok().and_then(|n| self.inputs.get(n));
        input.ok_or(Stop(Code::BadCall))
    }
}

/// A growth beyond the module's own maximum fails inside the module, as the standard says. One
/// beyond our limit ends the run, because a module could take another way after a refusal.
fn growing(desired: usize, maximum: Option<usize>, limit: usize) -> Result<bool> {
    if maximum.is_some_and(|maximum| desired > maximum) {
        return Ok(false);
    }
    if desired > limit {
        return Err(Stop(Code::Memory).into());
    }
    Ok(true)
}

impl ResourceLimiter for Host {
    fn memory_growing(
        &mut self,
        _current: usize,
        desired: usize,
        maximum: Option<usize>,
    ) -> Result<bool> {
        let allowed = growing(desired, maximum, self.max_memory)?;
        if allowed {
            self.memory_size = desired;
        }
        Ok(allowed)
    }

    /// Only reached when the system refuses what we allowed: a failure of this machine.
    fn memory_grow_failed(&mut self, error: wasmtime::Error) -> Result<()> {
        Err(error)
    }

    fn table_growing(
        &mut self,
        _current: usize,
        desired: usize,
        maximum: Option<usize>,
    ) -> Result<bool> {
        growing(desired, maximum, self.max_table)
    }

    fn table_grow_failed(&mut self, error: wasmtime::Error) -> Result<()> {
        Err(error)
    }

    fn instances(&self) -> usize {
        1
    }

    fn memories(&self) -> usize {
        1
    }

    fn tables(&self) -> usize {
        1
    }
}

const BUFFER: usize = 1 << 18;

/// The output on its way to disk. Small writes are collected; a large one is never copied, so
/// that a codec cannot make the host hold more than `BUFFER`.
pub struct Output {
    file: File,
    hash: Sha256,
    limit: u64,
    stored: u64,
    pending: Vec<u8>,
}

impl Output {
    pub fn new(file: File, limit: u64) -> Self {
        Self { file, hash: Sha256::new(), limit, stored: 0, pending: Vec::with_capacity(BUFFER) }
    }

    fn size(&self) -> u64 {
        self.stored + self.pending.len() as u64
    }

    fn append(&mut self, bytes: &[u8]) -> Result<()> {
        if self.size() + bytes.len() as u64 > self.limit {
            return Err(Stop(Code::Output).into());
        }
        if self.pending.len() + bytes.len() > BUFFER {
            self.flush()?;
        }
        if bytes.len() > BUFFER {
            self.store(bytes)?;
        } else {
            self.pending.extend_from_slice(bytes);
        }
        Ok(())
    }

    fn flush(&mut self) -> io::Result<()> {
        let mut pending = std::mem::take(&mut self.pending);
        self.store(&pending)?;
        pending.clear();
        self.pending = pending;
        Ok(())
    }

    fn store(&mut self, bytes: &[u8]) -> io::Result<()> {
        self.file.write_all_at(bytes, self.stored)?;
        self.hash.update(bytes);
        self.stored += bytes.len() as u64;
        Ok(())
    }

    /// The caller has checked that the range was written.
    fn read_back(&self, offset: u64, to: &mut [u8]) -> io::Result<()> {
        let on_disk = self.stored.saturating_sub(offset).min(to.len() as u64) as usize;
        let (from_disk, from_pending) = to.split_at_mut(on_disk);
        self.file.read_exact_at(from_disk, offset)?;
        if !from_pending.is_empty() {
            let start = (offset + on_disk as u64 - self.stored) as usize;
            from_pending.copy_from_slice(&self.pending[start..][..from_pending.len()]);
        }
        Ok(())
    }

    /// Size and SHA-256 of everything written.
    pub fn finish(mut self) -> io::Result<(u64, String)> {
        self.flush()?;
        Ok((self.stored, format!("{:x}", self.hash.finalize())))
    }
}
