"""A harness for the contest: it commits codecs, plays rounds through `needed` and `step`, and keeps the record book."""

from math import log

from spec.params import PPM, load
from spec.records import needed, new, saving, step
from spec.rewards import shares

P = load("mainnet")
RULES = "aa" * 32
LETTERS = {"n": "native", "a": "android", "w": "weights"}


def key(letter):
    return "5" + letter * 47


class World:
    """Plays rounds. A codec is a function of (domain, round, index) that gives its cost or a reason code."""

    def __init__(self, domains="n", start=1_000_000, tasks=24, **change):
        self.rules, self.version, self.tasks = {RULES: P | change}, RULES, tasks
        self.state, self.book, self.round = new(), [], 0
        self.start = {LETTERS[d]: "55" * 32 for d in domains}
        self.cost = {f"start:{d}": start if callable(start) else lambda *_: start for d in self.start}
        self.bundles, self.team, self.quiet, self.gone, self.asked, self.cap = [], [], set(), set(), [], {}

    def commit(self, letter, cost, domains="n", block=None, **more):
        """Commit a codec for the cutoff of the round that is played next."""
        block = block or 1000 * (self.round + 1) + len(self.bundles)
        entry = f"{key(letter)}:{block}"
        self.cost[entry] = cost if callable(cost) else lambda *_: cost
        self.cap[entry] = self.rules[self.version]["cap_ppm"]
        row = {"block": block, "cutoff_round": self.round, "domains": domains, "entry": entry, "hotkey": key(letter)}
        self.bundles.append(
            row | {"manifest": "bb" * 32, "reason": None, "rules": self.version, "state": "admitted"} | more
        )
        return entry

    def change(self, entry, **more):
        next(row for row in self.bundles if row["entry"] == entry).update(more)

    def list_bundles(self):
        """bundles.json. It lists every commitment in every round, long after it is over: more than a list has to, so
        that the tests also show that nothing arrives or is charged twice."""
        for row in self.bundles:
            opens = row["cutoff_round"] + self.rules[row["rules"]]["sealed_rounds"]
            sealed = self.round < opens and row["reason"] not in ("C_SECOND", "C_UNREGISTERED")
            yield row | ({"reason": None, "state": "committed"} if sealed else {})

    def facts(self, **more):
        sizes = [(d, self.tasks) for d in self.start if d not in self.quiet]
        return {
            "bundles": list(self.list_bundles()),
            "cutoff_hashes": {str(r): f"{r:064x}" for r in range(self.round + 1)},
            "registered": [row["hotkey"] for row in self.bundles if row["hotkey"] not in self.gone],
            "results": [],
            "round": self.round,
            "rules": self.version,
            "start": self.start,
            "tasks": [{"domain": d, "new_tree_bytes": 500, "old_tree_bytes": 500} for d, n in sizes for _ in range(n)],
            "team": self.team,
            "void": 0,
        } | more

    def run(self, job):
        own, other = (
            e and self.cost[e](job["domain"], job["round"], job["index"]) for e in (job["entry"], job["rival"])
        )
        costs = [None if isinstance(c, str) else c for c in (own, other)]
        row = {k: job[k] for k in ("domain", "entry", "index", "role", "round")}
        row |= {"code": own if isinstance(own, str) else "ok", "cost": costs[0]}
        return row | {"saving_ppm": saving(*costs, self.cap[job["entry"]]) if other else None}

    def play(self, rounds=1, **more):
        """Rows of the record book from these rounds, without what is the same everywhere."""
        first = len(self.book)
        for _ in range(rounds):
            facts = self.facts(**more)
            while jobs := needed(self.state, facts, self.rules):
                facts["results"] += [self.run(job) for job in jobs]
            self.close(facts)
        return [(r["round"], r["kind"], r["entry"], r["reason"] or r["gain_ppm"]) for r in self.book[first:]]

    def look(self):
        """A round in which nothing is sealed or screened, so that one look tells every run that it needs. `step` would
        refuse the round if one were missing."""
        facts = self.facts()
        facts["results"] = [self.run(job) for job in needed(self.state, facts, self.rules)]
        self.close(facts)

    def close(self, facts):
        """End a round with the results that are in the facts."""
        self.asked = facts["results"]
        self.state, rows = step(self.state, facts, self.rules)
        self.book += rows
        self.round += 1

    def line(self, domain="native"):
        return [codec["entry"] for codec in self.state["domains"][domain]["line"]]

    def row(self, entry, domain="native"):
        """Line of evidence.json."""
        return next((r for r in self.state["evidence"] if (r["domain"], r["entry"]) == (domain, entry)), None)

    def entry(self, entry, domain="native"):
        return next((e for e in self.state["domains"][domain]["entries"] if e["entry"] == entry), None)

    def shares(self, domain="native"):
        """(share in ppm for each letter, vacant) after the last round."""
        got, vacant = shares(self.state["domains"][domain]["line"], self.round - 1, self.rules[self.version])
        return {hotkey[1]: ppm for hotkey, ppm in got.items()}, vacant


class Ledger:
    """A second book beside the contest, for one domain. It reads the rows of the record book in order, counts in
    fractions of one ppm and shares no code with spec/records.py."""

    def __init__(self, decay_ppb):
        self.decay = decay_ppb / 1e9  # what is left of a credit after one round
        self.rows, self.line, self.gain, self.value, self.credits = 0, [], {}, {}, {}
        self.spent, self.best = 0.0, 0.0  # paid to codecs that are gone; the most that any codec was worth until now

    def read(self, row):
        """Returns what is wrong with the credit after this row. `value` is what a codec is worth: the credit of all
        that was proven between the start line and it, also by codecs that are gone."""
        entry, before = row["entry"], self.best
        self.rows += 1
        if row["kind"] in ("start", "record"):
            self.line.append(entry)
            self.value[entry], self.credits[entry] = 0.0, []
        if row["kind"] in ("record", "gain"):
            self.gain[entry] = row["gain_ppm"]
            self.value[entry] = self.value[self.line[-2]] - log(1 - row["gain_ppm"] / PPM) * PPM
            self.credits[entry].append((row["round"], row["credit_ppm"]))
            self.best = max(before, self.value[entry])
        if row["kind"] == "end" and row["reason"] != "R_BEATEN":
            self.spent += sum(c * (1 - self.decay ** (row["round"] - since)) for since, c in self.credits[entry])
            self.credits[entry] = []
            if row["reason"] != "R_LEFT":
                self.line.remove(entry)
        stands = self.spent + sum(c for credits in self.credits.values() for _, c in credits)  # was paid or will be
        slack = 2 * self.rows  # the contest rounds in every row
        if stands > self.best + slack:
            return {"more credit stands than the best gain is worth"}
        if (row["credit_ppm"] or 0) < self.best - before - slack:
            return {"a gain above all before it is not credited in full"}
        return set()


def beaten_and_holder():
    """A with 10%, B with 10% more, and C that is being tested against B."""
    w = World()
    a = w.commit("A", 900_000)
    w.play(4)
    b = w.commit("B", 810_000)
    w.play(2)
    c = w.commit("C", 800_000)
    w.play(P["sealed_rounds"] + 1)
    assert w.line() == ["start:native", a, b]
    assert w.row(c)["rival"] == b
    return w, a, b, c
