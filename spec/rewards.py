"""Reward rule: a proven gain earns a share that halves at a fixed rate.

A domain pays `gain / full_gain` of its pool while the sum of live gains is below `full_gain`, and
splits the whole pool in proportion once it is above. What nobody earned is vacant.
"""

from dataclasses import dataclass

from .params import PPM


def credit(saving_ppm: int) -> int:
    """-ln(1 - saving) in ppm, rounded down. Two savings in a row credit the same as their product."""
    if not 0 <= saving_ppm <= PPM // 2:
        raise ValueError("saving out of range")
    total, power = 0, PPM * PPM
    for k in range(1, 60):
        power = power * saving_ppm // PPM
        total += power // k
    return total // PPM


@dataclass(frozen=True)
class Gain:
    """One proven improvement as a credit, bound to a hotkey. Several gains may share a hotkey."""

    hotkey: str
    ppm: int
    age_rounds: int


def live(gain_ppm: int, age_rounds: int, decay_ppb: int) -> int:
    """Gain after `age_rounds`, in units of 1e-15 (ppm times 1e9)."""
    x = gain_ppm * 1_000_000_000
    for _ in range(age_rounds):
        x = x * decay_ppb // 1_000_000_000
    return x


def shares(gains: list[Gain], p: dict[str, int]) -> tuple[dict[str, int], int]:
    """Return ({hotkey: share in ppm of the domain pool}, vacant ppm)."""
    mass: dict[str, int] = {}
    for g in gains:
        mass[g.hotkey] = mass.get(g.hotkey, 0) + live(g.ppm, g.age_rounds, p["decay_ppb"])
    full = max(p["full_gain_ppm"] * 1_000_000_000, sum(mass.values()))
    out = {k: v * PPM // full for k, v in mass.items() if v * PPM // full}
    return out, PPM - sum(out.values())
