"""Record rule and record book: who has really beaten the record holder, and what is it worth?

Both codecs run on the same tasks, all published after the challenger was committed. Each task gives one capped
relative saving. The evidence is the wealth of a gambler who bets, at fair odds, that the mean saving exceeds a
margin. If it does not, the wealth has expected value at most one at every step, so by Ville's inequality it ever
reaches 1/a with probability at most a. Looking after every round is therefore free. An entry has one stake for all
its tests and puts half of what is left into each. So a season of `max_entries` entries has a false-record
probability of at most `season_error`, however they are correlated and however often the holder changes.

`step` is the contest: one pure function per round. docs/engine.md, section 5, says why it is as it is.
"""

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, ClassVar

from .entries import place, season, starts
from .formats import DOMAINS, digest, encode
from .params import PPM
from .rewards import credit, faded

ONE = 1 << 64
LIVE = ("waiting", "testing", "record")  # every other state of an entry is its end
ENDS = ("R_BROKEN_TERMS", "R_NOT_REBUILT", "R_FAILED")  # what bundles.json can end a record with
NO_ENTRY = ("C_SECOND", "C_UNREGISTERED")  # commitments with these reasons never were entries
SEASON = ("max_entries", "season_error_ppm", "season_rounds")  # the count and the threshold that a season has


def capped_saving(record_cost: int, challenger_cost: int, cap_ppm: int) -> int:
    """Relative saving in ppm, rounded down and limited to +/- cap so no single task decides."""
    if record_cost <= 0 or challenger_cost <= 0:
        raise ValueError("costs must be positive")
    saving = (record_cost - challenger_cost) * PPM // record_cost
    return max(-cap_ppm, min(cap_ppm, saving))


def saving(own: int | None, rival: int | None, cap_ppm: int) -> int | None:
    """`saving_ppm` of a line of results.json, from two costs. A task that the rival failed counts for nobody."""
    if rival is None:
        return None
    return -cap_ppm if own is None else capped_saving(rival, own, cap_ppm)


def log_gain(base: int | None, own: int | None, cap_loss: int, cap_gain: int) -> int | None:
    """Natural-log gain ln(base / own) in ppm, rounded down in pure integers and clamped to [-cap_loss, cap_gain]."""
    if base is None:
        return None
    if own is None:
        return -cap_loss
    if base <= 0 or own <= 0:
        raise ValueError("costs must be positive")
    halves = 0
    if base >= own:
        while base >= 2 * own:
            own *= 2
            halves += 1
        val = (halves * credit(PPM // 2) if halves else 0) + credit((base - own) * PPM // base)
    else:
        while own >= 2 * base:
            base *= 2
            halves += 1
        s_up = -(-(own - base) * PPM // own)
        val = -((halves * (credit(PPM // 2) + 1) if halves else 0) + (credit(s_up) + 1 if s_up else 0))
    return max(-cap_loss, min(cap_gain, val))


def threshold(p: dict[str, int]) -> int:
    """Wealth needed for a pass: max_entries / season_error."""
    return -(-p["max_entries"] * PPM // p["season_error_ppm"])


def goal(p: dict[str, int], test: int) -> int:
    """Wealth needed in one test of an entry. Its first test has the number 1, each new start one more.

    An entry has one stake for all its tests and puts half of what is left into each. To need twice as much with a
    whole stake is the same, and the numbers stay whole. All tests of an entry together then give a false record no
    more often than one test with `threshold` would.
    """
    return threshold(p) << test


@dataclass
class Evidence:
    """Evidence of one challenger against one record holder, for a ladder of margins."""

    cap_ppm: int
    ladder_ppm: tuple[int, ...]
    bets: tuple[int, ...]
    wealth: dict[tuple[int, int], int] = field(default_factory=dict)
    peak: dict[int, int] = field(default_factory=dict)

    @classmethod
    def new(cls, p: dict[str, Any]) -> Evidence:
        ladder = tuple(range(p["margin_ppm"], p["cap_ppm"], p["ladder_step_ppm"]))
        wealth = {(m, b): ONE for m in ladder for b in p["bets"]}
        return cls(p["cap_ppm"], ladder, tuple(p["bets"]), wealth, dict.fromkeys(ladder, ONE))

    @classmethod
    def read(cls, row: dict, p: dict[str, Any]) -> Evidence:
        """From a line of evidence.json."""
        ev = cls.new(p)
        ev.wealth = {(m, b): int(row["wealth"][str(m)][str(b)]) for m, b in ev.wealth}
        ev.peak = {m: int(row["wealth_peak"][str(m)]) for m in ev.peak}
        return ev

    def write(self) -> dict:
        return {
            "wealth": {str(m): {str(b): str(self.wealth[m, b]) for b in self.bets} for m in self.ladder_ppm},
            "wealth_peak": {str(m): str(peak) for m, peak in self.peak.items()},
        }

    def add(self, saving_ppm: int) -> None:
        """Bet on one task. Rounding down only ever loses evidence."""
        if abs(saving_ppm) > self.cap_ppm:
            raise ValueError("saving must be capped first")
        n = len(self.bets)
        for m in self.ladder_ppm:
            total, diff = 0, saving_ppm - m
            for b in self.bets:
                w = self.wealth[m, b] * (PPM + b * diff) // PPM
                self.wealth[m, b] = w
                total += w
            self.peak[m] = max(self.peak[m], total // n)

    def present(self, margin_ppm: int) -> int:
        return sum(self.wealth[margin_ppm, b] for b in self.bets) // len(self.bets)

    def proven_ppm(self, need: int) -> int:
        """Largest margin proven so far, or 0. This is the gain that gets paid."""
        best = 0
        for m in self.ladder_ppm:
            if self.peak[m] < need * ONE:
                break
            best = m
        return best


@dataclass
class StartEvidence:
    """Log-cost martingale of one entry against start:<domain>, in pure integers.

    Bets are stored in quarters (denominator 4 * PPM) so each margin uses only fair bets satisfying
    bet_q * (cap_loss + margin) < 4 * PPM. Rounding down on every task preserves Ville's inequality.
    """

    cap_loss: int
    cap_gain: int
    rows: list[list]  # each [margin, margin_str, bets_in_quarters, bet_strs, wealths, peak]

    _plans: ClassVar[dict[tuple, tuple]] = {}

    @classmethod
    def bets_for(cls, cap_loss: int, margin: int, bets: list[int] | tuple[int, ...]) -> tuple[int, ...]:
        high = max(bets) * 4
        own = [4 * b for b in bets if b * (cap_loss + margin) < PPM]
        if len(own) < len(bets):
            for q in (6, 4, 3, 2):
                if q < high and q not in own and q * (cap_loss + margin) < 4 * PPM:
                    own.append(q)
                    break
        return tuple(sorted(own))

    @classmethod
    def _plan(cls, p: dict[str, Any]) -> tuple:
        key = (p["cap_ppm"], p["start_cap_ppm"], p["margin_ppm"], p["ladder_step_ppm"], tuple(p["bets"]))
        if key not in cls._plans:
            cap_loss, cap_gain, margin, ladder_step, bets = key
            low = [credit(s) for s in range(margin, min(cap_loss, PPM // 2 + 1), ladder_step)]
            step = 2 * ladder_step
            first_high = ((low[-1] // step) + 1) * step if low else step
            ladder = low + list(range(first_high, cap_gain + 1, step))
            cls._plans[key] = tuple(
                (m, str(m), bs, tuple(str(b) for b in bs)) for m in ladder if (bs := cls.bets_for(cap_loss, m, bets))
            )
        return cls._plans[key]

    @classmethod
    def new(cls, p: dict[str, Any]) -> StartEvidence:
        rows = [[m, sm, bs, sbs, [ONE] * len(bs), ONE] for m, sm, bs, sbs in cls._plan(p)]
        return cls(p["cap_ppm"], p["start_cap_ppm"], rows)

    @classmethod
    def read(cls, row: dict, p: dict[str, Any]) -> StartEvidence:
        sw, sp = row["start_wealth"], row["start_wealth_peak"]
        rows = [[m, sm, bs, sbs, [int(sw[sm][sb]) for sb in sbs], int(sp[sm])] for m, sm, bs, sbs in cls._plan(p)]
        return cls(p["cap_ppm"], p["start_cap_ppm"], rows)

    def write(self) -> dict:
        return {
            "start_wealth": {
                sm: {sb: str(w) for sb, w in zip(sbs, ws, strict=True)} for _, sm, _, sbs, ws, _ in self.rows
            },
            "start_wealth_peak": {sm: str(peak) for _, sm, _, _, _, peak in self.rows},
        }

    def add(self, value: int) -> None:
        if not -self.cap_loss <= value <= self.cap_gain:
            raise ValueError("log gain out of range")
        den = 4 * PPM
        for item in self.rows:
            m, _, bs, _, ws, peak = item
            diff = value - m
            total = 0
            for i, b in enumerate(bs):
                w = ws[i] * (den + b * diff) // den
                ws[i] = w
                total += w
            present = total // len(bs)
            if present > peak:
                item[5] = present

    def proven_ppm(self, need: int) -> int:
        best, target = 0, need * ONE
        for m, _, _, _, _, peak in self.rows:
            if peak < target:
                break
            best = m
        return best


# --- Record book ---


def enter(line: list[dict], row: dict) -> None:
    """Do what a row of the record book says to the line of its domain.

    The line holds the codecs from the start line to the holder, who is the last one and the one to beat. Each has the
    gains that are still paid, and two sums of credit. `proven_ppm` is what it has proven over the codec before it, also
    where less was credited. `spent_ppm` is what was paid for gains over it to codecs that are no longer there.
    """
    if row["kind"] in ("start", "record"):
        codec = {key: row[key] for key in ("bundle", "entry", "hotkey")}
        line.append(codec | {"gains": [], "proven_ppm": 0, "spent_ppm": 0})
    if row["kind"] in ("record", "gain"):
        line[-1]["gains"].append([row["round"], row["credit_ppm"], row["decay_ppb"]])
        line[-1]["proven_ppm"] = credit(row["gain_ppm"])
    if row["kind"] == "end" and row["reason"] != "R_BEATEN":
        at = next(i for i, codec in enumerate(line) if codec["entry"] == row["entry"])
        codec, before = line[at], line[at - 1]
        if codec is not line[-1]:  # a beaten predecessor forfeits its whole granted credit
            before["spent_ppm"] += sum(ppm for _, ppm, _ in codec["gains"])
        else:
            before["spent_ppm"] += sum(faded(ppm, row["round"] - since, decay) for since, ppm, decay in codec["gains"])
        codec["gains"] = []
        if row["reason"] != "R_LEFT":
            before["spent_ppm"] += codec["spent_ppm"]
            if codec is not line[-1]:  # the next one has beaten it, and with it all that this one had beaten
                line[at + 1]["proven_ppm"] += codec["proven_ppm"]
            del line[at]


def already_paid(line: list[dict]) -> int:
    """What must not be credited again to a gain over the last codec of a line: all that codecs were paid which are no
    longer there, as far as the gains that were proven since do not cover it. Without this, a weaker codec that takes
    the record after a failure would let the same gain be paid once more."""
    paid = 0
    for codec in line:
        paid = max(0, paid - codec["proven_ppm"]) + codec["spent_ppm"]
    return paid


def domain_credit(line: list[dict]) -> int:
    """Total credit standing in a domain's line plus all spent_ppm recorded on codecs in the line."""
    return sum(codec["spent_ppm"] + sum(ppm for _, ppm, _ in codec["gains"]) for codec in line)


# --- Contest ---


def new() -> dict:
    """The state before the first round, as plain JSON. `evidence` is what evidence.json holds."""
    return {"domains": {}, "evidence": [], "previous": None, "round": None, "sequence": 0, "v": 1}


def step(state: dict, facts: dict, rules: dict[str, dict]) -> tuple[dict, list[dict]]:
    """One round: (the state after it, the new rows of the record book).

    `rules` holds the parameters of every version still in use, by the hash of its rules.toml. The facts are `round`,
    `void` (0 or 1), `rules` (the version of this round), the rows of `tasks`, `bundles` and `results` as their files
    have them, `cutoff_hashes` (round to hash), `team` (our hotkeys, as networks.toml lists them), `registered` (hotkeys
    at `plan_block`) and `start` (domain to the bundle of its start line).
    """
    if facts["void"]:
        return state, []
    play = _Round(state, facts, rules)
    play.run()
    if play.asked.keys() != play.results.keys() or len(play.results) != len(facts["results"]):
        raise ValueError("results are missing, twice there, or not asked for")
    play.decide()
    return play.close(), play.book


def needed(state: dict, facts: dict, rules: dict[str, dict]) -> list[dict]:
    """The runs whose results are not in the facts yet. Add them and ask again, until nothing is missing.

    `saving` compares a challenger with its `rival`; other codecs have none. A codec gives the same result whenever it
    runs, so one from an earlier round may be used.
    """
    if facts["void"]:
        return []
    play = _Round(state, facts, rules)
    play.run()
    keys = ("domain", "entry", "round", "index")
    return [dict(zip(keys, key, strict=True)) | job for key, job in play.asked.items() if key not in play.results]


class _Round:
    """The state while one round is worked out. An entry carries its line of evidence.json as `row`."""

    def __init__(self, state: dict, facts: dict, rules: dict[str, dict]):
        if state["round"] is not None and facts["round"] <= state["round"]:
            raise ValueError("this round is over")
        self.state = json.loads(json.dumps(state))
        self.facts, self.rules, self.now, self.round = facts, rules, rules[facts["rules"]], facts["round"]
        self.domains, self.before = self.state["domains"], -1 if state["round"] is None else state["round"]
        self._roles: dict[str, dict[str, str]] = {}
        rows = {(row["domain"], row["entry"]): row for row in self.state["evidence"]}
        for name, dom in self.domains.items():
            dom["entries"] = [e | {"row": rows.get((name, e["entry"]))} for e in dom["entries"] if e["state"] in LIVE]
        self.results = {(r["domain"], r["entry"], r["round"], r["index"]): r for r in facts["results"]}
        self.asked: dict[tuple, dict] = {}
        self.book: list[dict] = []
        self.count, self.bytes = Counter(), dict.fromkeys(DOMAINS, 0)
        for task in facts["tasks"]:
            self.count[task["domain"]] += 1
            self.bytes[task["domain"]] += task["old_tree_bytes"] + task["new_tree_bytes"]

    def close(self) -> dict:
        rows = [e.pop("row") for dom in self.domains.values() for e in dom["entries"]]
        rows = sorted(filter(None, rows), key=lambda row: (row["domain"], row["entry"]))
        return self.state | {"evidence": rows, "round": self.round}

    def write(self, name: str, kind: str, codec: dict, **more) -> None:
        """Add a row to the record book, and do what it says."""
        row = {key: codec[key] for key in ("bundle", "entry", "hotkey")} | {"domain": name, "kind": kind, "v": 1}
        row |= dict.fromkeys(("credit_ppm", "decay_ppb", "gain_ppm", "reason")) | more
        row |= {key: self.state[key] for key in ("previous", "sequence")} | {"round": self.round}
        self.state["previous"] = digest("record", encode(row))
        self.state["sequence"] += 1
        self.book.append(row)
        enter(self.domains[name]["line"], row)

    def end(self, entry: dict, state: str, reason: str | None = None) -> None:
        """An entry that is over stays in the state until the next round, so that everybody can read why."""
        entry |= {"reason": reason, "state": state}
        if entry["row"]:
            entry["row"]["state"] = state

    def remove(self, reasons: dict[str, str], as_holder: str | None = None) -> None:
        """End codecs in all their domains, as entries and as records. The one before a holder is to beat again. A record
        ends for a listed reason only: that a host is unreachable is none."""
        for name, dom in self.domains.items():
            for entry in dom["entries"]:
                if entry["entry"] in reasons:
                    self.end(entry, "refused", reasons[entry["entry"]])
            for codec in dom["line"][1:]:
                if codec["entry"] in reasons:
                    reason = as_holder or reasons[codec["entry"]]
                    if reason not in ENDS:
                        raise ValueError(f"bundles: {reason} does not end the record of {codec['entry']}")
                    self.write(name, "end", codec, reason=reason)

    # --- until the results are there

    def run(self) -> None:
        for dom in self.domains.values():
            for entry in dom["entries"]:
                self.same_season(entry)
        for name, bundle in sorted(self.facts["start"].items()):
            if name not in self.domains:
                self.domains[name] = {"charged": {}, "entries": [], "line": [], "recent": [], "waited": None}
                self.write(name, "start", {"bundle": bundle, "entry": f"start:{name}", "hotkey": None})
        for row in sorted(self.facts["bundles"], key=lambda row: (row["block"], row["hotkey"])):
            opens = self.opens(row)
            for name, dom in self.domains.items():
                if self.before < opens <= self.round and (row["domains"] is None or name[0] in row["domains"]):
                    self.arrive(dom, row, opens)
        self.remove({row["entry"]: row["reason"] for row in self.facts["bundles"] if row["state"] == "refused"})
        for name, dom in self.domains.items():
            self.align(name, dom)
        self.start()
        for name, dom in self.domains.items():
            self._roles[name] = self.always(name)
            for codec in self._roles[name] if self.count[name] else ():
                for index in range(self.count[name]):
                    self.result(name, codec, self.round, index)
            for entry in dom["entries"]:
                if entry["state"] in ("testing", "record") and self.count[name]:
                    self.test(name, entry)

    def opens(self, row: dict) -> int:
        """The round with which a commitment or an entry opens. The time lock opens by the clock, also if that round
        is void."""
        return row["cutoff_round"] + self.rules[row["rules"]]["sealed_rounds"]

    def arrive(self, dom: dict, row: dict, opens: int) -> None:
        """A commitment is read once: in the first round that counts from the one in which it opens. No later list can
        bring it back or charge it again, so the state does not have to remember what is over.

        It uses up one of the `max_entries` entries of the season in which it opens, or of the next that has any left,
        also if it was not delivered: otherwise a miner could commit many and deliver the lucky one.
        """
        if row["state"] not in ("fetched", "admitted", "refused"):
            raise ValueError(f"bundles: {row['entry']} is neither open nor refused in its opening round")
        if row["reason"] in NO_ENTRY:
            return
        self.same_season(row)
        charged, used = season(opens, self.now), dom["charged"]
        while used.get(str(charged), 0) >= self.now["max_entries"]:
            charged += 1
        used[str(charged)] = used.get(str(charged), 0) + 1
        if row["state"] == "refused":
            return
        for older in dom["entries"]:
            if older["hotkey"] == row["hotkey"] and not (older["row"] and older["row"]["proven_ppm"]):
                self.end(older, "expired")
        entry = {key: row[key] for key in ("cutoff_round", "entry", "hotkey", "rules")} | {"bundle": row["manifest"]}
        entry |= {"grows": 0, "reason": None, "row": None, "season": charged, "state": "waiting", "waited": 0}
        entry["place"] = place(row, self.facts["cutoff_hashes"][str(row["cutoff_round"])], self.facts["team"])
        entry["sealed"] = [past for past in dom["recent"] if past[0] >= row["cutoff_round"]]
        dom["entries"] = sorted([*dom["entries"], entry], key=lambda e: e["place"])

    def same_season(self, entry: dict) -> None:
        """A season promises one bound for all its entries: each is counted with one `max_entries` and tested with one
        threshold. A round cannot keep that for an entry whose rules count or test a season otherwise."""
        if any(self.rules[entry["rules"]][key] != self.now[key] for key in SEASON):
            raise ValueError(f"rules: {entry['entry']} counts a season otherwise than this round")

    def align(self, name: str, dom: dict) -> None:
        """Whoever was tested against a codec that is no longer the one to beat starts again, with half of the stake
        that is left. The pay of a holder stops growing when its time is over or one of the two codecs is gone."""
        line = dom["line"]
        for entry in list(dom["entries"]):
            if entry["state"] == "testing" and entry["row"]["rival"] != line[-1]["entry"]:
                self.fresh(name, entry, entry["row"]["test"] + 1)
                dom["waited"] = None
            if entry["state"] == "record":
                in_place = [codec["entry"] for codec in line[-2:]] == [entry["row"]["rival"], entry["entry"]]
                if not (in_place and entry["grows"] and line[-1]["gains"]):
                    dom["entries"].remove(entry)

    def fresh(self, name: str, entry: dict, test: int) -> None:
        p = self.rules[entry["rules"]]
        row = {"domain": name, "entry": entry["entry"], "rival": self.domains[name]["line"][-1]["entry"], "test": test}
        row |= {"proven_ppm": 0, "rounds": 0, "start_ppm": 0, "state": "testing", "tasks": 0, "v": 1}
        entry |= {"row": row | Evidence.new(p).write() | StartEvidence.new(p).write(), "state": "testing", "waited": 0}

    def start(self) -> None:
        """Let waiting entries begin, as far as the run has room for them."""
        unread = {row["entry"] for row in self.facts["bundles"] if row["state"] == "fetched"}
        queue, running, sealed = [], [], {}
        for name, dom in self.domains.items():
            for e in dom["entries"]:
                if e["state"] == "testing" and self.count[name]:
                    running.append((e["entry"], name))
                if e["state"] == "waiting" and e["entry"] not in unread and e["season"] <= season(self.round, self.now):
                    queue.append((e["place"], name, e))
                    sealed[e["entry"], name] = sum(size for *_, size in e["sealed"])
        queue.sort(key=lambda item: item[:2])
        codecs = {name: len(self.always(name)) for name in self.bytes}
        chosen = starts([(e["entry"], name) for _, name, e in queue], running, codecs, self.bytes, sealed, self.now)
        for _, name, entry in queue:
            if (entry["entry"], name) in chosen:
                self.fresh(name, entry, 1)

    def always(self, name: str) -> dict[str, str]:
        """{codec: role} of those that run on every task: the start line, the holder, and the one before the holder as
        long as the holder's pay can grow."""
        if name not in self.domains:
            return {}
        line = [codec["entry"] for codec in self.domains[name]["line"]]
        growing = any(entry["state"] == "record" for entry in self.domains[name]["entries"])
        return ({line[-2]: "previous"} if growing else {}) | {line[-1]: "holder"} | {line[0]: "start"}

    def result(self, name: str, codec: str, number: int, index: int, rival: str | None = None) -> dict | None:
        role = self._roles[name].get(codec, "challenger")
        self.asked[name, codec, number, index] = {"rival": rival if role == "challenger" else None, "role": role}
        row = self.results.get((name, codec, number, index))
        if row and row["role"] != role:
            raise ValueError(f"results: {codec} is {role}")
        if row and role != "challenger" and row["saving_ppm"] is not None:
            raise ValueError(f"results: {codec} is {role} and has no saving")
        return row

    def test(self, name: str, entry: dict) -> None:
        """Bet on the tasks of the sealed rounds, when the entry starts, and on those of this round."""
        row, p = entry["row"], self.rules[entry["rules"]]
        ev, anc, need = Evidence.read(row, p), None, goal(p, row["test"])
        for number, count, _ in [*entry["sealed"], [self.round, self.count[name], 0]]:
            for batch in range(min(p["screen_tasks"], count)), range(p["screen_tasks"], count):
                poor = ev.present(p["margin_ppm"]) * PPM < ONE * p["screen_wealth_ppm"]
                if batch.start and poor and not ev.proven_ppm(need):
                    break
                pair = self.savings(name, entry, number, batch, p)
                if pair is None:
                    return
                savings, start_gains = pair
                if anc is None:
                    anc = StartEvidence.read(row, p)
                for value in savings:
                    ev.add(value)
                for value in start_gains:
                    anc.add(value)
                row["tasks"] += len(savings)
            row["rounds"] += 1
        row |= ev.write() | {"proven_ppm": ev.proven_ppm(need)}
        if anc is not None:
            row |= anc.write() | {"start_ppm": anc.proven_ppm(need)}
        entry["sealed"] = []

    def savings(self, name: str, entry: dict, number: int, batch: range, p: dict) -> tuple[list[int], list[int]] | None:
        """None if a result is missing, or if the entry failed a task and is out anyway."""
        cap_ppm, start_cap = p["cap_ppm"], p["start_cap_ppm"]
        start_entry = self.domains[name]["line"][0]["entry"]
        out, start_out, going = [], [], True
        for index in batch:
            own = self.result(name, entry["entry"], number, index, entry["row"]["rival"])
            other = self.result(name, entry["row"]["rival"], number, index)
            base = other if entry["row"]["rival"] == start_entry else self.result(name, start_entry, number, index)
            if not own or not other or not base:
                going = False
                continue
            value = saving(own["cost"], other["cost"], cap_ppm)
            if own["role"] == "challenger" and own["saving_ppm"] != value:
                raise ValueError(f"results: the saving of {entry['entry']} is {value}")
            if value is None and other["role"] == "previous":
                value = -cap_ppm  # leaving the task out would let the author of both codecs choose the tasks
            going &= own["cost"] is not None
            out += [] if value is None else [value]
            lg = log_gain(base["cost"], own["cost"], cap_ppm, start_cap)
            start_out += [] if lg is None else [lg]
        return (out, start_out) if going else None

    # --- what the results mean

    def decide(self) -> None:
        failed: dict[str, str] = {}
        for key in sorted(self.asked):
            # The codec that a holder beat is no record any more: where it fails, only the holder's evidence changes.
            if self.results[key]["code"] != "ok" and self.asked[key]["role"] != "previous":
                failed.setdefault(key[1], self.results[key]["code"])
        holders = {name: dom["line"][-1]["entry"] for name, dom in self.domains.items()}
        self.remove(failed, "R_FAILED")
        sealed = [row["cutoff_round"] for row in self.facts["bundles"] if row["state"] in ("committed", "readable")]
        for name, dom in self.domains.items():
            if self.count[name] and dom["line"][-1]["entry"] == holders[name]:
                self.grow(name, dom)
                self.crown(name, dom)
            for codec in dom["line"][1:]:
                if codec["gains"] and codec["hotkey"] not in self.facts["registered"]:
                    self.write(name, "end", codec, reason="R_LEFT")
            self.align(name, dom)
            if self.count[name]:
                dom["recent"].append([self.round, self.count[name], self.bytes[name]])
            dom["recent"] = [past for past in dom["recent"] if past[0] >= min(sealed, default=self.round + 1)]

    def grow(self, name: str, dom: dict) -> None:
        """The pay of a new holder follows its proven gain, as long as it runs side by side with the one it beat. If
        that one went in this round, nothing of the round is credited: `align` ends the growth."""
        start_entry = dom["line"][0]["entry"]
        for entry in dom["entries"]:
            if entry["state"] != "record":
                continue
            before, holder = dom["line"][-2:]
            if before["entry"] == entry["row"]["rival"]:
                entry["grows"] -= 1
                got = sum(ppm for _, ppm, _ in holder["gains"])
                want = credit(entry["row"]["proven_ppm"])
                by_rival = want - already_paid(dom["line"][:-1]) - got
                cap = want if entry["row"]["rival"] == start_entry else entry["row"]["start_ppm"]
                by_start = cap - domain_credit(dom["line"])
                if want > holder["proven_ppm"] or min(by_rival, by_start) > 0:
                    self.pay(name, "gain", entry, dom["line"][:-1], got)

    def pay(self, name: str, kind: str, entry: dict, beaten: list[dict], got_ppm: int = 0) -> None:
        """Credit what an entry has proven over the last codec of a line, bounded both by uncovered prior payments along
        the line and by what the entry has proven over the start line. The row is written also if nothing is left,
        because the next gain is credited by what this one has proven."""
        decay, gain = self.rules[entry["rules"]]["decay_ppb"], entry["row"]["proven_ppm"]
        want = credit(gain)
        by_rival = want - already_paid(beaten) - got_ppm
        line = self.domains[name]["line"]
        cap = want if entry["row"]["rival"] == line[0]["entry"] else entry["row"]["start_ppm"]
        by_start = cap - domain_credit(line)
        more = max(0, min(by_rival, by_start))
        self.write(name, kind, entry, credit_ppm=more, decay_ppb=decay, gain_ppm=gain)

    def crown(self, name: str, dom: dict) -> None:
        """The record goes to the earliest commitment among those that have beaten the holder and, when no failed
        record left uncovered spent credit, also prove more over the start line than the domain has already credited.
        It waits, but not for long, if a still earlier entry is in the race whose code the author could have read."""
        tested = [entry for entry in dom["entries"] if entry["state"] == "testing"]
        uncovered, credited, start_entry = (
            already_paid(dom["line"]),
            domain_credit(dom["line"]),
            dom["line"][0]["entry"],
        )
        eligible = [
            e
            for e in tested
            if e["row"]["proven_ppm"]
            and (uncovered > 0 or e["row"]["rival"] == start_entry or e["row"]["start_ppm"] > credited)
        ]
        winner = eligible[0] if eligible else None
        dom["waited"] = None if winner is None else 0 if dom["waited"] is None else dom["waited"] + 1
        if winner and not (self.ahead(tested, winner) and dom["waited"] < self.rules[winner["rules"]]["wait_rounds"]):
            holder = dom["line"][-1]
            if len(dom["line"]) > 1:
                self.write(name, "end", holder, reason="R_BEATEN")
            self.pay(name, "record", winner, dom["line"])
            grows = max(0, self.rules[winner["rules"]]["growth_rounds"] - winner["waited"])
            winner |= {"grows": grows, "state": "record"}
            winner["row"]["state"] = "record"
            dom["waited"] = None
            return
        for entry in tested:
            if entry in eligible:
                entry["waited"] += 1
            elif entry["row"]["rounds"] >= self.rules[entry["rules"]]["term_rounds"]:
                self.end(entry, "expired")

    def ahead(self, tested: list[dict], winner: dict) -> list[dict]:
        """The entries before the winner that are in the race and were open when the winner was committed."""
        earlier = tested[: tested.index(winner)]
        return [e for e in earlier if self.opens(e) < winner["cutoff_round"] and self.racing(e)]

    def racing(self, entry: dict) -> bool:
        """Is the present evidence not below what the test started with?"""
        p = self.rules[entry["rules"]]
        return Evidence.read(entry["row"], p).present(p["margin_ppm"]) >= ONE
