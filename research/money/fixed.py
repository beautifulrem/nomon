"""Fixed-point numbers as the runtime computes them, held as the integers of their bits.

Subtensor rounds every reward through `substrate-fixed` 0.6 (`src/arith.rs`): a product is the exact product shifted
right, which rounds down; a quotient is the dividend shifted left and divided as integers, which truncates toward zero;
a conversion to fewer fractional bits drops the extra bits, which rounds down. `saturating_*` stops at the bounds of the
type, `checked_*` gives nothing on overflow or a zero divisor, and `safe_div` (`primitives/safe-math`) turns that
nothing into zero. Nothing else rounds, so nothing else is here.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Fixed:
    frac: int  # fractional bits
    width: int  # all bits
    signed: bool

    @property
    def one(self) -> int:
        return 1 << self.frac

    def sat(self, bits: int) -> int:
        low = -(1 << (self.width - 1)) if self.signed else 0
        high = (1 << (self.width - 1 if self.signed else self.width)) - 1
        return min(max(bits, low), high)

    def num(self, value: int, source: Fixed | None = None) -> int:
        """`saturating_from_num`: an integer, or the bits of another fixed type."""
        if source is None:
            return self.sat(value << self.frac)
        shift = source.frac - self.frac
        return self.sat(value >> shift if shift >= 0 else value << -shift)

    def to_u64(self, bits: int) -> int:
        """`saturating_to_num::<u64>`: rounds down and stops at 0 and 2^64 - 1."""
        return min(max(bits >> self.frac, 0), (1 << 64) - 1)

    def mul(self, a: int, b: int) -> int:
        """`saturating_mul`."""
        return self.sat((a * b) >> self.frac)

    def checked_mul(self, a: int, b: int) -> int | None:
        product = (a * b) >> self.frac
        return None if product != self.sat(product) else product

    def checked_div(self, a: int, b: int) -> int | None:
        if b == 0:
            return None
        quotient = abs(a << self.frac) // abs(b) * (1 if (a < 0) == (b < 0) else -1)
        return None if quotient != self.sat(quotient) else quotient

    def div(self, a: int, b: int) -> int:
        """`safe_div`."""
        quotient = self.checked_div(a, b)
        return 0 if quotient is None else quotient

    def add(self, a: int, b: int) -> int:
        return self.sat(a + b)

    def sub(self, a: int, b: int) -> int:
        return self.sat(a - b)


I32F32 = Fixed(32, 64, True)
I64F64 = Fixed(64, 128, True)
I96F32 = Fixed(32, 128, True)
U96F32 = Fixed(32, 128, False)
U64F64 = Fixed(64, 128, False)
U64_MAX = (1 << 64) - 1
U16_MAX = (1 << 16) - 1


def largest_remainder(shares: list[int], budget: int) -> list[int]:
    """`apportion_largest_remainder` of `run_coinbase.rs`: floors first, then one unit each to the largest remainders,
    ties to the larger share and then to the earlier place. The parts add up to the budget whenever a share is not 0."""
    total = sum(shares)
    if total == 0 or budget == 0:
        return [0] * len(shares)
    parts = [share * budget // total for share in shares]
    rest = sorted(
        (-(share * budget % total), -share, at) for at, share in enumerate(shares) if share and share * budget % total
    )
    for _, _, at in rest[: budget - sum(parts)]:
        parts[at] += 1
    return parts


def cumulative(shares: list[int], budget: int) -> list[int]:
    """`apportion_units` of `run_epoch.rs`: each place gets what its running total adds, so the rounding goes to the
    places in their order and the parts add up to the budget."""
    total = sum(shares)
    if total == 0:
        return [0] * len(shares)
    parts, before, through = [], 0, 0
    for share in shares:
        through += share
        now = through * budget // total
        parts.append(now - before)
        before = now
    return parts
