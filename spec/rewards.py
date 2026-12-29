"""Reward rule: a proven gain earns a share that halves at a fixed rate.

A domain pays `gain / full_gain` of its pool while the sum of live gains is below `full_gain`, and
splits the whole pool in proportion once it is above. The holder of the record counts for a little more
than its live gains, by a standing part that does not fade. What nobody earned is vacant.
"""

from collections import Counter

from .params import PPM

UNIT = 1_000_000_000


def credit(saving_ppm: int) -> int:
    """-ln(1 - saving) in ppm, rounded down. Two savings in a row credit the same as their product."""
    if not 0 <= saving_ppm <= PPM // 2:
        raise ValueError("saving out of range")
    total, power = 0, PPM * PPM
    for k in range(1, 60):
        power = power * saving_ppm // PPM
        total += power // k
    return total // PPM


def live(ppm: int, age_rounds: int, decay_ppb: int) -> int:
    """What is left of a credit after `age_rounds`, in units of 1e-15 (ppm times 1e9)."""
    x = ppm * UNIT
    for _ in range(age_rounds):
        x = x * decay_ppb // UNIT
    return x


def faded(ppm: int, age_rounds: int, decay_ppb: int) -> int:
    """The part of a credit that has been paid by then, in ppm, rounded up."""
    return ppm - live(ppm, age_rounds, decay_ppb) // UNIT


def shares(line: list[dict], round_: int, p: dict[str, int]) -> tuple[dict[str, int], int]:
    """({hotkey: share in ppm of the domain's pool}, vacant ppm) in a round, for a line that spec/records.py keeps."""
    mass: Counter[str] = Counter()
    for codec in line:
        for since, ppm, decay in codec["gains"]:
            mass[codec["hotkey"]] += live(ppm, round_ - since, decay)
    if line and line[-1]["gains"]:  # the holder, unless it is the start line or has left
        mass[line[-1]["hotkey"]] += p["full_gain_ppm"] * p["standing_ppm"] // PPM * UNIT
    full = max(p["full_gain_ppm"] * UNIT, mass.total())
    out = {k: v * PPM // full for k, v in mass.items() if v * PPM // full}
    return out, PPM - sum(out.values())


def domain_shares(
    line: list[dict], book: list[dict], domain: str, round_: int, ran: bool, p: dict[str, int]
) -> tuple[dict[str, int], int]:
    """D140. Apply the dry cut after ordinary pay, before either mechanism allocates its budget.

    The line is for the requested round. The chronological book may extend beyond it.
    Whether the domain ran affects evidence only. The clock counts every calendar round.
    """
    last = next(
        (
            r["round"]
            for r in reversed(book)
            if r["round"] <= round_ and r["domain"] == domain and r["kind"] == "record" and r["credit_ppm"] > 0
        ),
        -1,
    )
    paid, vacant = shares(line, round_, p)
    if round_ - last < p["dry_rounds"]:
        return paid, vacant
    cut = {key: amount * p["dry_share_ppm"] // PPM for key, amount in paid.items()}
    return {key: amount for key, amount in cut.items() if amount}, PPM - sum(cut.values())
