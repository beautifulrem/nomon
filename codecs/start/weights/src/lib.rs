//! Nomon's own codec for AI weights: the line that a record has to beat.
//!
//! A task is one file of numbers whose old and new version have the same size; its path says of
//! which type they are. The packer tries two methods and keeps the smaller patch: [`steps`] codes
//! what training did to each number, [`fresh`] the new numbers alone, for tensors that have nothing
//! to do with their old version. If neither helps, or the trees are something else, the patch is
//! the new tree itself. The two cannot be confused: a code begins with a zero byte, a tree never.
#![no_std]

extern crate alloc;

use alloc::vec;

use nomon_guest::range::{Bit, Coder, Decoder, Encoder, code_number, code_tree};
use nomon_guest::{Error, NEW, OLD, PATCH, Result, tree, write};

pub fn pack() -> Result<()> {
    let (old, mut new) = (OLD.read_all(), NEW.read_all());
    let mut best = new.clone();
    if let Some((start, width)) = numbers()
        && old.len() == new.len()
        && old[..start] == new[..start]
    {
        for alone in [false, true] {
            let mut encoder = Encoder::default();
            code(&mut encoder, alone, width, &old[start..], &mut new[start..])?;
            let patch = encoder.finish();
            if patch.len() < best.len() {
                best = patch;
            }
        }
    }
    write(&best);
    Ok(())
}

pub fn unpack() -> Result<()> {
    let patch = PATCH.read_all();
    if patch.first() != Some(&0) {
        // A raw patch is written out verbatim; the host caps the output size and checks the hash.
        write(&patch);
        return Ok(());
    }
    let (start, width) = numbers().ok_or(Error::Patch)?;
    // A coded patch replaces the numbers in a copy of the old tree, which bounds size and work.
    let old = OLD.read_all();
    let mut new = old.clone();
    let mut decoder = Decoder::new(&patch[1..]);
    code(&mut decoder, false, width, &old[start..], &mut new[start..])?;
    decoder.finish()?;
    write(&new);
    Ok(())
}

/// Where the numbers of the old tree begin and how many bytes each has, if it is one file of
/// numbers.
fn numbers() -> Option<(usize, usize)> {
    let files = tree::files(OLD).ok()?;
    let [file] = &files[..] else { return None };
    let width = match file.path.as_str() {
        "bf16" | "f16" => 2,
        "f32" => 4,
        _ => return None,
    };
    (file.size % width == 0).then_some((file.start as usize, width as usize))
}

/// Passes all numbers on, after one bit that says how. The packer has the new ones in `new`. The
/// unpacker has the old ones there and leaves the new ones.
///
/// The width is a value and not a type, so that a module holds each method once. Every task pays
/// for a part of the unpacker's size, and a task without changes pays for little else.
fn code<C: Coder>(
    coder: &mut C,
    alone: bool,
    width: usize,
    old: &[u8],
    new: &mut [u8],
) -> Result<()> {
    if coder.code(1 << 15, alone) {
        fresh(coder, width, new);
        return Ok(());
    }
    steps(coder, width, old, new)
}

/// The highest 9 bits after the sign of an old number. They tell how large it is, and small numbers
/// change more often.
const KINDS: usize = 512;

/// After so many numbers in a row without a change, the length of the calm stretch is sent and not
/// each number. A tensor that was not trained costs a few bytes then, whatever its size.
const CALM: usize = 256;

/// What training did to each number: whether it changed, whether it crossed zero, and how far its
/// size moved.
///
/// The size is the number without its sign, read as an integer. That integer has the order of the
/// sizes it stands for, so a small training step is a small difference. A step across zero is one
/// too: as integers, the smallest numbers of both signs lie far from each other, but their sizes
/// do not.
fn steps<C: Coder>(coder: &mut C, width: usize, old: &[u8], new: &mut [u8]) -> Result<()> {
    // Whether a number changes depends on its kind, on how many of the last 16 changed, and on the
    // last two.
    let mut changes = vec![[[Bit::NEW; 4]; 17]; KINDS];
    let mut crosses = vec![Bit::NEW; KINDS];
    // How far, for those that cross and those that do not.
    let mut length = vec![[[Bit::NEW; 32]; 2]; KINDS];
    let mut low = [[[Bit::NEW; 32]; 32]; 2];
    // Whether the size shrinks: the kind, what the last one did, whether it crosses.
    let mut shrinks = vec![[[Bit::NEW; 2]; 3]; KINDS];
    let mut stretch = ([Bit::NEW; 32], [[Bit::NEW; 32]; 32]);
    let sign = 1u32 << (8 * width - 1);
    let size = |number: u32| i64::from(number & (sign - 1));
    // A tree begins calm, so that one without any change is a single stretch.
    let (mut past, mut last, mut calm, mut at) = (0u16, 0, CALM, 0);

    while at < old.len() {
        // The number behind a calm stretch has changed, or the stretch would be longer.
        let sure = calm >= CALM;
        if sure {
            let (olds, news) = (old[at..].chunks_exact(width), new[at..].chunks_exact(width));
            // Only the packer looks ahead. The unpacker would do it in vain, each time to the end.
            // Today's compiler drops a search whose result nobody reads, so the modules are the
            // same bytes without this test. It stays, so that the fuel does not hang on that.
            let same =
                if C::WRITES { olds.zip(news).take_while(|(a, b)| a == b).count() } else { 0 };
            let same = code_number(&mut stretch.0, &mut stretch.1, coder, same as u32 + 1) - 1;
            let end = (same as usize).checked_mul(width).and_then(|bytes| at.checked_add(bytes));
            (at, calm) = (end.filter(|&end| end <= old.len()).ok_or(Error::Patch)?, 0);
            if at == old.len() {
                break;
            }
        }
        let place = at..at + width;
        at += width;
        let (from, to) = (number(&old[place.clone()]), number(&new[place.clone()]));
        let kind = (size(from) >> (8 * width - 10)) as usize;

        let near = past.count_ones() as usize;
        let changed = sure || changes[kind][near][past as usize % 4].code(coder, from != to);
        past = past << 1 | u16::from(changed);
        if !changed {
            calm += 1;
            continue;
        }
        calm = 0;
        let cross = crosses[kind].code(coder, (from ^ to) & sign != 0);
        let lane = usize::from(cross);
        // A number that crosses zero may keep its size. Any other that changed has a new one.
        let step = size(to) - size(from);
        let far = step.unsigned_abs() as u32 + u32::from(cross);
        let far = code_number(&mut length[kind][lane], &mut low[lane], coder, far);
        let far = i64::from(far - u32::from(cross));
        if far > 0 {
            last = 1 + usize::from(shrinks[kind][last][lane].code(coder, step < 0));
        }
        let moved = size(from) + if last == 2 { -far } else { far };
        // A damaged patch may move a size out of its range. Then the tree is wrong, and no more.
        let to = (moved as u32 & (sign - 1)) | ((from ^ if cross { sign } else { 0 }) & sign);
        for (byte, to) in new[place].iter_mut().zip(to.to_le_bytes()) {
            *byte = to;
        }
    }
    Ok(())
}

/// The new numbers alone: byte by byte from the highest one, each depending on the byte above it.
fn fresh(coder: &mut impl Coder, width: usize, new: &mut [u8]) {
    let mut bytes = vec![[Bit::NEW; 256]; width << 8];
    for number in new.chunks_exact_mut(width) {
        let mut above = 0;
        for i in (0..width).rev() {
            number[i] = code_tree(&mut bytes[i << 8 | above], coder, 8, number[i].into()) as u8;
            above = number[i].into();
        }
    }
}

/// A number of two or four bytes, the lowest first.
fn number(bytes: &[u8]) -> u32 {
    match bytes.first_chunk() {
        Some(&four) => u32::from_le_bytes(four),
        None => u16::from_le_bytes([bytes[0], bytes[1]]).into(),
    }
}
