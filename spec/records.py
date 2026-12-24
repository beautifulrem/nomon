"""Record rule: has a challenger really beaten the record holder?

Both codecs run on the same tasks, all published after the challenger was committed. Each task
gives one capped relative saving. The evidence is the wealth of a gambler who bets, at fair odds,
that the mean saving exceeds a margin. If it does not, the wealth has expected value at most one
at every step, so by Ville's inequality it ever reaches 1/a with probability at most a. Looking
after every round is therefore free, and a season of `max_entries` submissions has a false-record
probability of at most `season_error`, however the entries are correlated.
"""

from dataclasses import dataclass, field

from .params import PPM

ONE = 1 << 64


def capped_saving(record_cost: int, challenger_cost: int, cap_ppm: int) -> int:
    """Relative saving in ppm, rounded down and limited to +/- cap so no single task decides."""
    if record_cost <= 0 or challenger_cost <= 0:
        raise ValueError("costs must be positive")
    saving = (record_cost - challenger_cost) * PPM // record_cost
    return max(-cap_ppm, min(cap_ppm, saving))


def threshold(p: dict[str, int]) -> int:
    """Wealth needed for a pass: max_entries / season_error."""
    return -(-p["max_entries"] * PPM // p["season_error_ppm"])


@dataclass
class Evidence:
    """Evidence of one challenger against one record holder, for a ladder of margins."""

    cap_ppm: int
    ladder_ppm: tuple[int, ...]
    bets: dict[int, tuple[int, ...]]
    wealth: dict[tuple[int, int], int] = field(default_factory=dict)
    peak: dict[int, int] = field(default_factory=dict)

    @classmethod
    def new(cls, p: dict[str, int]) -> "Evidence":
        ladder = tuple(range(p["margin_ppm"], p["cap_ppm"], p["ladder_step_ppm"]))
        # A bet b is fair only while 1 + b * (saving - margin) stays positive for the worst saving.
        bets = {m: tuple(b for b in (1, 2, 4, 8, 16, 32) if b * (p["cap_ppm"] + m) < PPM) for m in ladder}
        wealth = {(m, b): ONE for m in ladder for b in bets[m]}
        return cls(p["cap_ppm"], ladder, bets, wealth, dict.fromkeys(ladder, ONE))

    def add(self, saving_ppm: int) -> None:
        """Bet on one task. Rounding down only ever loses evidence."""
        if abs(saving_ppm) > self.cap_ppm:
            raise ValueError("saving must be capped first")
        for m in self.ladder_ppm:
            for b in self.bets[m]:
                self.wealth[m, b] = self.wealth[m, b] * (PPM + b * (saving_ppm - m)) // PPM
            total = sum(self.wealth[m, b] for b in self.bets[m]) // len(self.bets[m])
            self.peak[m] = max(self.peak[m], total)

    def proven_ppm(self, need: int) -> int:
        """Largest margin proven so far, or 0. This is the gain that gets paid."""
        best = 0
        for m in self.ladder_ppm:
            if self.peak[m] < need * ONE:
                break
            best = m
        return best
