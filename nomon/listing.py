"""`bundles.json` against the chain: the rules of the engine, without anything that a validator stored.

A fault in those rules would be in both. The independent validator and the checker in Go are the second view.
"""

from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from spec.codes import Refused
from spec.entries import cutoff_block, season

from .chain import Block, Unavailable
from .round import RoundConfig, RoundEngine
from .versions import Version


@contextmanager
def _asked() -> Generator[None]:
    """The engine says I_CHAIN where a block is not final yet. That is no fault of the validator that is checked."""
    try:
        yield
    except Refused as error:
        if error.code == "I_CHAIN":
            raise Unavailable(error.code, str(error).removeprefix("I_CHAIN: ")) from error
        raise


class Listing(RoundEngine):
    """An engine that never runs a round. It keeps the commitments of all cutoffs so far as the chain shows them."""

    def __init__(self, name: str, network: dict, known: tuple[Version, ...], chain: Any):
        nowhere = Path("nowhere")
        config = RoundConfig(
            network_name=name,
            network=network,
            versions=known,
            start_bundles={},
            validator_hotkey="",
            rounds_dir=nowhere,
            results_dir=nowhere,
            private_bundles=nowhere,
            public_mirror=nowhere,
        )
        self.found: list[dict] = []
        self.cutoffs, self.state = 0, {}
        store: Any = SimpleNamespace(
            all_commitments=lambda: self.found, get_round=lambda _: None, rounds_all=lambda: ()
        )
        super().__init__(config, store, chain, None, None)

    def _block(self, number: int) -> Block:
        return self.chain.block(number)

    def _row_at(self, hotkey: str, at: int) -> dict | None:
        with _asked():
            return super()._row_at(hotkey, at)

    def _previous_contest_state(self, round_: int) -> dict:
        return self.state

    def _collect(self, number: int) -> None:
        network, p = self.cfg.network, self._rules(number).p
        cutoff = self.chain.block(cutoff_block(number, network["first_cutoff"], p))
        rows = self._judge_cutoff_entries(
            self.chain.entries(cutoff, p),
            number,
            cutoff,
            set(self.chain.hotkeys(self.chain.block(cutoff.number - 1))),
            self._season_entered_hotkeys(season(number, p)),
            set(self.cfg.team_hotkeys),
        )
        self.found += [row | {"domains": None, "manifest": None} for row in rows]

    def check(self, number: int, rows: list[dict], state: dict) -> dict[str, str]:
        """Compare the list of a scored round. `state` is the replayed one of the scored round before. Returns {entry:
        code} of the refusals that rest on the word of the list maker."""
        self.state = state
        for past in range(self.cutoffs, number + 1):
            self._collect(past)
        self.cutoffs = number + 1
        with _asked():
            unseen = self._verify_bundles_cover_chain(number, rows, judge=False)
        commitments = self._listed_entries(number)
        for row in rows:
            c = commitments[row["entry"]]
            if c["state"] == "committed" and self._opens(c) <= number:
                # The chain has opened this claim. The lists of later rounds are held against what it gave.
                denied = row["reason"] if (row["reason"] or "").startswith("C_") else None
                c.update({key: row[key] for key in ("domains", "manifest")})
                c.update(state="refused" if denied else "readable", reason=denied)
        return unseen
