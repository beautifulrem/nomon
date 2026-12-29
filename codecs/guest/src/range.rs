//! An adaptive binary range coder. It works with integers only, so every machine writes the same
//! bytes.
//!
//! A model is written once, against [`Coder`]: the packer runs it with an [`Encoder`], the unpacker
//! with a [`Decoder`], and both learn the same from the bits that pass.
use alloc::vec::Vec;

use crate::{Error, Result};

/// The range is refilled below this value, so that a probability of 16 bits always leaves a part of
/// it for both bits.
const REFILL: u32 = 1 << 24;

pub trait Coder {
    /// Whether the bits that this coder is given count. A model may have to look ahead for them,
    /// and must not do so in vain.
    const WRITES: bool;

    /// Passes one bit on. `zero` is the probability that it is 0, in 1/65536, from 1 to 65535. The
    /// encoder writes `bit` and returns it; the decoder ignores `bit` and returns the one it reads.
    fn code(&mut self, zero: u32, bit: bool) -> bool;
}

pub struct Encoder {
    low: u64,
    range: u32,
    /// A byte that is not written yet, because a carry can still reach it, and the number of bytes
    /// that wait: this one and those of 255 behind it.
    held: u8,
    count: usize,
    out: Vec<u8>,
}

impl Default for Encoder {
    fn default() -> Self {
        Encoder { low: 0, range: u32::MAX, held: 0, count: 1, out: Vec::new() }
    }
}

impl Encoder {
    /// Moves the highest byte of `low` out.
    fn shift(&mut self) {
        let carry = (self.low >> 32) as u8;
        if carry == 1 || self.low < 0xFF00_0000 {
            self.out.push(self.held.wrapping_add(carry));
            // With a carry, bytes of 255 become 0.
            self.out.resize(self.out.len() + self.count - 1, carry.wrapping_sub(1));
            self.count = 0;
            self.held = (self.low >> 24) as u8;
        }
        self.count += 1;
        self.low = (self.low << 8) & 0xFFFF_FFFF;
    }

    /// Ends the code. Its first byte is always 0 and means nothing: a caller may put a byte of its
    /// own there.
    pub fn finish(mut self) -> Vec<u8> {
        // Any number inside the range will do. This one ends with 24 zero bits, which the decoder
        // adds by itself.
        self.low = (self.low + u64::from(REFILL - 1)) & !u64::from(REFILL - 1);
        self.shift();
        self.shift();
        self.out
    }
}

impl Coder for Encoder {
    const WRITES: bool = true;

    fn code(&mut self, zero: u32, bit: bool) -> bool {
        let part = ((u64::from(self.range) * u64::from(zero)) >> 16) as u32;
        if bit {
            self.low += u64::from(part);
            self.range -= part;
        } else {
            self.range = part;
        }
        while self.range < REFILL {
            self.range <<= 8;
            self.shift();
        }
        bit
    }
}

pub struct Decoder<'a> {
    input: &'a [u8],
    at: usize,
    range: u32,
    /// Distance of the code from the lower end of the range.
    code: u32,
}

impl<'a> Decoder<'a> {
    /// Reads what [`Encoder::finish`] returned, without its first byte.
    pub fn new(input: &'a [u8]) -> Self {
        let mut decoder = Decoder { input, at: 0, range: u32::MAX, code: 0 };
        for _ in 0..4 {
            decoder.shift();
        }
        decoder
    }

    /// Takes the next byte in. Behind the end there are zeros.
    fn shift(&mut self) {
        self.code = self.code << 8 | self.input.get(self.at).copied().map_or(0, u32::from);
        self.at += 1;
    }

    /// Fails if more bits were read than there are. A loop whose length comes from the patch must ask
    /// this again and again, because behind the end the zeros never stop.
    pub fn check(&self) -> Result<()> {
        if self.at <= self.input.len() + 3 { Ok(()) } else { Err(Error::Patch) }
    }

    /// Checks that the code ends where the last bit was read. This finds a patch that was cut, and
    /// most other damage; the host's hash finds the rest.
    pub fn finish(self) -> Result<()> {
        if self.at == self.input.len() + 3 { Ok(()) } else { Err(Error::Patch) }
    }
}

impl Coder for Decoder<'_> {
    const WRITES: bool = false;

    fn code(&mut self, zero: u32, _: bool) -> bool {
        let part = ((u64::from(self.range) * u64::from(zero)) >> 16) as u32;
        let bit = self.code >= part;
        if bit {
            self.code -= part;
            self.range -= part;
        } else {
            self.range = part;
        }
        while self.range < REFILL {
            self.range <<= 8;
            self.shift();
        }
        bit
    }
}

/// The learned probability that one kind of bit is 0, as a number of 24 bits, and below it in 8
/// bits how often it was used.
#[derive(Clone, Copy)]
pub struct Bit(u32);

impl Bit {
    /// Nothing is known yet: 0 and 1 are equally likely.
    pub const NEW: Bit = Bit(1 << 31);

    /// Passes one bit on and learns from it. The first bits count most. From the 255th on all count
    /// the same, so that the probability follows data that change.
    pub fn code(&mut self, coder: &mut impl Coder, bit: bool) -> bool {
        let bit = coder.code((self.0 >> 16).clamp(1, 65535), bit);
        let (zero, used) = (i64::from(self.0 >> 8), self.0 & 255);
        let target = if bit { 0 } else { 0xFF_FFFF };
        let share = 65536 * 2 / (used * 2 + 3); // 1 / (used + 1.5)
        let zero = zero + (((target - zero) * i64::from(share)) >> 16);
        self.0 = (zero as u32) << 8 | (used + 1).min(255);
        bit
    }
}

/// Passes the `width` low bits of `value` on, the highest first. Which of `bits` is used depends on
/// all bits before, so there must be `1 << width` of them.
pub fn code_tree(bits: &mut [Bit], coder: &mut impl Coder, width: u32, value: u32) -> u32 {
    let mut node = 1;
    for i in (0..width).rev() {
        node = node << 1 | usize::from(bits[node].code(coder, value >> i & 1 == 1));
    }
    node as u32 - (1 << width)
}

/// Passes a number from 1 on: how many bits stand below its highest one, then these bits.
pub fn code_number(
    length: &mut [Bit; 32],
    low: &mut [[Bit; 32]; 32],
    coder: &mut impl Coder,
    number: u32,
) -> u32 {
    let mut bits = 0;
    while bits < 31 && length[bits].code(coder, number >> bits > 1) {
        bits += 1;
    }
    (0..bits)
        .rev()
        .fold(1, |above, i| above << 1 | u32::from(low[bits][i].code(coder, number >> i & 1 == 1)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::native::Noise;

    /// Bits with their probabilities: likely and unlikely ones, and runs that end in carries.
    fn bits(noise: &mut Noise) -> Vec<(u32, bool)> {
        let extreme = [1, 2, 32768, 65534, 65535];
        (0..noise.below(4000))
            .map(|_| {
                let zero = if noise.below(2) == 0 {
                    1 + noise.below(65535)
                } else {
                    extreme[noise.below(5)]
                };
                (zero as u32, noise.below(65536) >= zero)
            })
            .collect()
    }

    #[test]
    fn a_code_gives_its_bits_back() {
        let mut noise = Noise(1);
        for _ in 0..500 {
            let bits = bits(&mut noise);
            let mut encoder = Encoder::default();
            bits.iter().for_each(|&(zero, bit)| assert_eq!(encoder.code(zero, bit), bit));
            let code = encoder.finish();
            assert_eq!(code[0], 0);
            let mut decoder = Decoder::new(&code[1..]);
            bits.iter().for_each(|&(zero, bit)| assert_eq!(decoder.code(zero, false), bit));
            assert_eq!(decoder.finish(), Ok(()));
        }
    }

    #[test]
    fn a_code_has_the_length_that_its_probabilities_promise() {
        let mut noise = Noise(2);
        let mut encoder = Encoder::default();
        for _ in 0..80_000 {
            encoder.code(65536 / 8, noise.below(8) != 0);
        }
        // The entropy of one in eight is 0.5436 bits.
        let expected = 80_000 * 5436 / 10_000 / 8;
        let length = encoder.finish().len();
        assert!(length.abs_diff(expected) < expected / 50, "{length} instead of {expected}");
    }

    #[test]
    fn a_cut_or_longer_code_is_noticed() {
        let mut encoder = Encoder::default();
        (0..1000).for_each(|i| assert_eq!(encoder.code(30000, i % 3 == 0), i % 3 == 0));
        let code = encoder.finish();
        for length in (1..code.len()).chain([code.len() + 1]) {
            let mut code = code.clone();
            code.resize(length, 0);
            let mut decoder = Decoder::new(&code[1..]);
            (0..1000).for_each(|_| _ = decoder.code(30000, false));
            assert_eq!(decoder.finish(), Err(Error::Patch), "{length}");
        }
    }

    #[test]
    fn numbers_of_every_length_come_back() {
        let numbers = [1, 2, 3, 255, 256, 1 << 31, u32::MAX];
        let model = || ([Bit::NEW; 32], [[Bit::NEW; 32]; 32]);
        let (mut encoder, (mut length, mut low)) = (Encoder::default(), model());
        for number in numbers {
            code_number(&mut length, &mut low, &mut encoder, number);
        }
        let code = encoder.finish();
        let (mut decoder, (mut length, mut low)) = (Decoder::new(&code[1..]), model());
        assert_eq!(numbers.map(|_| code_number(&mut length, &mut low, &mut decoder, 0)), numbers);
        assert_eq!(decoder.check(), Ok(()));
        while decoder.check().is_ok() {
            code_number(&mut length, &mut low, &mut decoder, 0);
        }
    }

    #[test]
    fn a_bit_that_never_changes_becomes_free() {
        let (mut encoder, mut bit) = (Encoder::default(), Bit::NEW);
        (0..1_000_000).for_each(|_| _ = bit.code(&mut encoder, true));
        assert!(encoder.finish().len() < 12);
    }
}
