//! A codec to start from. It copies what is already known and codes each other byte with the byte
//! that stood in its place as a hint.
//!
//! What is known stands in one long piece, `all`: the old tree, then the new one as far as it is
//! done. A patch is a list of [`Part`]s. Packer and unpacker pass them through the same [`Model`],
//! one with a coder that writes, the other with a coder that reads, so they cannot disagree.
#![no_std]

extern crate alloc;

use alloc::{vec, vec::Vec};
use core::iter::once;

use nomon_guest::range::{Bit, Coder, Decoder, Encoder, code_number, code_tree};
use nomon_guest::{Error, NEW, OLD, PATCH, Result, tree, write};

/// The shortest piece worth a copy.
const BLOCK: usize = 16;

/// Some fresh bytes, then a copy of `copy` bytes that stand at `from` in `all`. The first part
/// without a copy is the last one.
#[derive(Clone, Copy, Default)]
struct Part {
    fresh: usize,
    from: usize,
    copy: usize,
}

pub fn pack() -> Result<()> {
    let (mut all, new) = (OLD.read_all(), NEW.read_all());
    let mut done = all.len();
    all.extend_from_slice(&new);
    let (mut encoder, mut model) = (Encoder::default(), Model::new()?);
    for part in parts(&all, done) {
        model.part(&mut encoder, part);
        for at in done..done + part.fresh {
            model.byte(&mut encoder, &all[..at], all[at]);
        }
        model.hint = part.from + part.copy;
        done += part.fresh + part.copy;
    }
    let patch = encoder.finish();
    // A code begins with a zero byte and no tree does. So the new tree is a patch as well.
    write(if patch.len() < new.len() { &patch } else { &new });
    Ok(())
}

pub fn unpack() -> Result<()> {
    let (mut all, patch) = (OLD.read_all(), PATCH.read_all());
    if patch.first() != Some(&0) {
        write(&patch);
        return Ok(());
    }
    let start = all.len();
    let (mut decoder, mut model) = (Decoder::new(&patch[1..]), Model::new()?);
    loop {
        let part = model.part(&mut decoder, Part::default());
        for _ in 0..part.fresh {
            decoder.check()?;
            let byte = model.byte(&mut decoder, &all, 0);
            all.push(byte);
        }
        if part.copy == 0 {
            write(&all[start..]);
            return decoder.finish();
        }
        let end = part.from.checked_add(part.copy).filter(|&end| end <= all.len());
        model.hint = end.ok_or(Error::Patch)?;
        // Nothing here bounds the new tree: copy after copy, a damaged patch can double `all`
        // until the memory of the sandbox ends. That limit of the host is the bound.
        all.extend_from_within(part.from..model.hint);
    }
}

/// Cuts the new tree, which begins at `start`, into parts.
fn parts(all: &[u8], start: usize) -> Vec<Part> {
    let slots = (all.len() / BLOCK + 1).next_power_of_two() * 2;
    let slot = |block: &[u8]| {
        let half = |i| u64::from_le_bytes(block[i..i + 8].try_into().unwrap());
        let mixed = (half(0) ^ half(8).rotate_left(29)).wrapping_mul(0x9E37_79B9_7F4A_7C15);
        (mixed >> 32) as usize & (slots - 1)
    };
    // Where a block with this hash stood last. Only every 16th place is noted.
    let (mut places, mut noted) = (vec![0u32; slots], 0);

    let (mut parts, mut done, mut at, mut hint) = (vec![], start, start, 0);
    while at + BLOCK <= all.len() {
        while noted + BLOCK <= at {
            places[slot(&all[noted..])] = noted as u32;
            noted += BLOCK;
        }
        let block = &all[at..at + BLOCK];
        let same = |from: &usize| from + BLOCK <= at && all[*from..from + BLOCK] == *block;
        // The best place is the one that goes on behind the last copy.
        let known = [hint + at - done, places[slot(block)] as usize].into_iter().find(same);
        let Some(mut from) = known else {
            at += 1;
            continue;
        };
        while at > done && from > 0 && all[from - 1] == all[at - 1] {
            (at, from) = (at - 1, from - 1);
        }
        let copy = all[from..at].iter().zip(&all[at..]).take_while(|(a, b)| a == b).count();
        parts.push(Part { fresh: at - done, from, copy });
        (at, hint) = (at + copy, from + copy);
        done = at;
    }
    let fresh = all.len() - done;
    parts.push(Part { fresh, from: hint + fresh, copy: 0 });
    parts
}

/// What both sides have learned so far.
struct Model {
    /// Where the old tree and the content of each of its files begin.
    files: Vec<usize>,
    /// The place in `all` of the byte that the next one probably replaces.
    hint: usize,
    /// Whether the last hint was wrong.
    wrong: bool,
    /// For each hint, how likely every byte is.
    bytes: Vec<[Bit; 256]>,
    /// For each number of a [`Part`], how long it is and what its bits are.
    numbers: Vec<([Bit; 32], [[Bit; 32]; 32])>,
}

impl Model {
    fn new() -> Result<Self> {
        let files = tree::files(OLD)?;
        Ok(Model {
            files: once(0).chain(files.iter().map(|file| file.start as usize)).collect(),
            hint: 0,
            wrong: false,
            bytes: vec![[Bit::NEW; 256]; 2 * 4 * 256],
            numbers: vec![([Bit::NEW; 32], [[Bit::NEW; 32]; 32]); 3],
        })
    }

    /// Passes the numbers of a part on.
    fn part(&mut self, coder: &mut impl Coder, part: Part) -> Part {
        let mut number = |kind: usize, value: u32| {
            let (length, low) = &mut self.numbers[kind];
            code_number(length, low, coder, value + 1) - 1
        };
        let fresh = number(0, part.fresh as u32) as usize;
        let copy = number(1, part.copy as u32) as usize;
        // Most copies go on behind the last one. So the distance from there is sent, with its sign
        // in the lowest bit.
        let next = (self.hint + fresh) as u32;
        let jump = (part.from as u32).wrapping_sub(next) as i32;
        let jump = number(2, (jump << 1 ^ jump >> 31) as u32);
        let from = next.wrapping_add(jump >> 1 ^ (jump & 1).wrapping_neg()) as usize;
        Part { fresh, from, copy }
    }

    /// Passes a fresh byte on.
    fn byte(&mut self, coder: &mut impl Coder, all: &[u8], byte: u8) -> u8 {
        let hint = all.get(self.hint).copied().unwrap_or(0);
        // Numbers and instructions have two or four bytes, counted from the start of their file.
        let file = self.files.partition_point(|&start| start <= self.hint) - 1;
        let lane = (self.hint - self.files[file]) % 4;
        let bits = &mut self.bytes[(usize::from(self.wrong) << 2 | lane) << 8 | usize::from(hint)];
        let byte = code_tree(bits, coder, 8, byte.into()) as u8;
        self.wrong = byte != hint;
        self.hint += 1;
        byte
    }
}
