"""X3, third addition on 2026-12-26: compare rules that stop non-failing repeated payment and predecessor arbitrage.

Compares three candidates against the current spec/records.py (with waited rounds deducted from growth_rounds), all
played through real `needed`, `step` and `shares` with the parameters of rules.toml:

  a  holder stays under a reverse martingale test against its cumulative proven gain over `start:<domain>`
  b  pure-integer start-line log-cost martingale (`StartEvidence`) bounds cumulative domain credit (`domain_credit`),
     and a beaten codec that leaves the line forfeits its full granted credit into `spent_ppm`
  c  both (a) and (b) together

Evaluates four attacks (365 rounds, ratio against an honest single-codec miner with the same peak true gain over start,
or against Honest Bob for predecessor arbitrage) and honest second-step miners on noise.json (median credit ratio
against the baseline, both below and above 25% cumulative saving), plus honest holder false-end rate under noise.

Usage, from the root of the repository:

    uv run --locked --with numpy python research/record-rule/anchor.py [name]
"""

import hashlib
import json
import math
import sys
from itertools import cycle
from multiprocessing import Pool

import numpy as np
from bets import HERE, ROOT, RULES, SHARED, TASKS, TEXT, P, laws, noise, table

from spec import records
from spec.formats import digest
from spec.params import PPM
from spec.rewards import credit, faded
from tests.world import World

SEED, DAYS, SEAL = 20270102, 365, P["sealed_rounds"]
START, WHOLE = 10**6, 4 * 10**6
START_CAP_PPM = 1_500_000
NOISY_ATTACK_RUNS = 12
HONEST_STEP_RUNS = 20
HONEST_HOLDER_RUNS = 20
DOMAINS = ("native", "android", "weights")
OPTIONS = ("a", "b", "c")


# --- Pure-integer log-cost anchor helpers (candidate b) ---


def log_gain(base: int | None, own: int | None, cap_loss: int, cap_gain: int) -> int | None:
    """floor(PPM * ln(base / own)) in pure integers via rewards.credit, clamped to [-cap_loss, +cap_gain]."""
    if base is None:
        return None
    if own is None:
        return -cap_loss
    if base <= 0 or own <= 0:
        raise ValueError("costs must be positive")
    ln2 = credit(PPM // 2)
    if base >= own:
        halves = 0
        while base >= 2 * own:
            own *= 2
            halves += 1
        s = (base - own) * PPM // base
        val = halves * ln2 + credit(s)
    else:
        halves = 0
        while own >= 2 * base:
            base *= 2
            halves += 1
        s_up = -(-(own - base) * PPM // own)
        val = -(halves * (ln2 + 1) + (credit(s_up) + 1 if s_up else 0))
    return max(-cap_loss, min(cap_gain, val))


def anchor_bets(cap_loss: int, margin: int, bets: list[int] | tuple[int, ...]) -> tuple[int, ...]:
    """Fair rational bets in halves (denominator 2 * PPM) satisfying bet_half * (cap_loss + margin) < 2 * PPM."""
    own = tuple(2 * b for b in bets if b * (cap_loss + margin) < PPM)
    if own:
        return own
    if 3 * (cap_loss + margin) < 2 * PPM:
        return (2, 3)
    if cap_loss + margin < PPM:
        return (2,)
    if cap_loss + margin < 2 * PPM:
        return (1,)
    return ()


def anchor_ladder(p: dict) -> tuple[int, ...]:
    """Log-credit margins: exact credit(s) rungs below cap_ppm, then 2 * ladder_step_ppm up to START_CAP_PPM."""
    low = [credit(s) for s in range(p["margin_ppm"], p["cap_ppm"], p["ladder_step_ppm"])]
    step = 2 * p["ladder_step_ppm"]
    first_high = ((low[-1] // step) + 1) * step if low else step
    high = list(range(first_high, START_CAP_PPM + 1, step))
    return tuple(low + high)


class StartEvidence:
    """Pure-integer log-cost martingale of an entry against start:<domain>."""

    def __init__(self, p: dict):
        self.cap_loss = p["cap_ppm"]
        self.ladder = anchor_ladder(p)
        one = records.ONE
        self.rows = [[m, bs := anchor_bets(self.cap_loss, m, p["bets"]), [one] * len(bs), one] for m in self.ladder]

    def add(self, value: int) -> None:
        if not -self.cap_loss <= value <= START_CAP_PPM:
            raise ValueError("log gain out of range")
        den = 2 * PPM
        for row in self.rows:
            m, bs, ws, peak = row
            diff = value - m
            if len(bs) == 2:
                w0 = ws[0] * (den + bs[0] * diff) // den
                w1 = ws[1] * (den + bs[1] * diff) // den
                ws[0], ws[1] = w0, w1
                present = (w0 + w1) >> 1
            else:
                w0 = ws[0] * (den + bs[0] * diff) // den
                ws[0] = w0
                present = w0
            if present > peak:
                row[3] = present

    def proven_ppm(self, need: int) -> int:
        best, target = 0, need * records.ONE
        for m, _, _, peak in self.rows:
            if peak < target:
                break
            best = m
        return best


def domain_credit(line: list[dict]) -> int:
    """Total credit standing in line plus all spent_ppm recorded on codecs in line."""
    return sum(c["spent_ppm"] + sum(ppm for _, ppm, _ in c["gains"]) for c in line)


# --- Candidate contest runner over real spec/records.py ---


class CandidateWorld(World):
    """Wraps World to evaluate candidate rules (base, a, b, c) using real spec/records.py."""

    def __init__(self, option: str, domains: str = "n", **change):
        super().__init__(domains=domains, **change)
        self.option = option
        self.anchors: dict[tuple[str, str], tuple[int, StartEvidence]] = {}  # (dom, entry) -> (test, StartEvidence)
        self.holder_watch: dict[str, tuple[str, int, int, int]] = {}  # dom -> (entry, target_ppm, w1, w2)

    def line(self, domain: str = "native"):
        return super().line(domain) if domain in self.state["domains"] else []

    def _b_hooks(self):
        orig_enter = records.enter
        anchors = self.anchors

        def enter_b(line: list[dict], row: dict) -> None:
            if row["kind"] != "end" or row["reason"] == "R_BEATEN":
                orig_enter(line, row)
                return
            at = next(i for i, codec in enumerate(line) if codec["entry"] == row["entry"])
            codec, before = line[at], line[at - 1]
            if codec is not line[-1]:
                before["spent_ppm"] += sum(ppm for _, ppm, _ in codec["gains"])
            else:
                before["spent_ppm"] += sum(
                    faded(ppm, row["round"] - since, decay) for since, ppm, decay in codec["gains"]
                )
            codec["gains"] = []
            if row["reason"] != "R_LEFT":
                before["spent_ppm"] += codec["spent_ppm"]
                if codec is not line[-1]:
                    line[at + 1]["proven_ppm"] += codec["proven_ppm"]
                del line[at]

        def test_b(rnd, name: str, entry: dict) -> None:
            row, p = entry["row"], rnd.rules[entry["rules"]]
            ev, need = records.Evidence.read(row, p), records.goal(p, row["test"])
            key = (name, entry["entry"])
            if key not in anchors or anchors[key][0] != row["test"]:
                anchors[key] = (row["test"], StartEvidence(p))
            anc, start_entry = anchors[key][1], rnd.domains[name]["line"][0]["entry"]
            for number, count, _ in [*entry["sealed"], [rnd.round, rnd.count[name], 0]]:
                for batch in range(min(p["screen_tasks"], count)), range(p["screen_tasks"], count):
                    poor = ev.present(p["margin_ppm"]) * PPM < records.ONE * p["screen_wealth_ppm"]
                    if batch.start and poor and not ev.proven_ppm(need):
                        break
                    savings = rnd.savings(name, entry, number, batch, p["cap_ppm"])
                    if savings is None:
                        return
                    for value in savings:
                        ev.add(value)
                    for idx in batch:
                        own = rnd.result(name, entry["entry"], number, idx, row["rival"])
                        base = rnd.result(name, start_entry, number, idx)
                        lg = log_gain(base["cost"], own["cost"], p["cap_ppm"], START_CAP_PPM) if own and base else None
                        if lg is not None:
                            anc.add(lg)
                    row["tasks"] += len(savings)
                row["rounds"] += 1
            row |= ev.write() | {"proven_ppm": ev.proven_ppm(need)}
            entry["start_ppm"] = anc.proven_ppm(need)
            entry["sealed"] = []

        def grow_b(rnd, name: str, dom: dict) -> None:
            for entry in dom["entries"]:
                if entry["state"] != "record":
                    continue
                before, holder = dom["line"][-2:]
                if before["entry"] == entry["row"]["rival"]:
                    entry["grows"] -= 1
                    got = sum(ppm for _, ppm, _ in holder["gains"])
                    want = credit(entry["row"]["proven_ppm"])
                    by_rival = want - records.already_paid(dom["line"][:-1]) - got
                    by_start = entry.get("start_ppm", 0) - domain_credit(dom["line"])
                    if want > holder["proven_ppm"] or min(by_rival, by_start) > 0:
                        rnd.pay(name, "gain", entry, dom["line"][:-1], got)

        def pay_b(rnd, name: str, kind: str, entry: dict, beaten: list[dict], got_ppm: int = 0) -> None:
            decay, gain = rnd.rules[entry["rules"]]["decay_ppb"], entry["row"]["proven_ppm"]
            by_rival = credit(gain) - records.already_paid(beaten) - got_ppm
            by_start = entry.get("start_ppm", 0) - domain_credit(rnd.domains[name]["line"])
            more = max(0, min(by_rival, by_start))
            rnd.write(name, kind, entry, credit_ppm=more, decay_ppb=decay, gain_ppm=gain)

        return enter_b, test_b, grow_b, pay_b

    def _refuse_tripped_a(self) -> None:
        p = self.rules[self.version]
        need = records.threshold(p) * records.ONE
        for dom_name, dom in self.state["domains"].items():
            if len(dom["line"]) <= 1:
                continue
            holder = dom["line"][-1]["entry"]
            watch = self.holder_watch.get(dom_name)
            if watch and watch[0] == holder and watch[2] >= need:
                self.change(holder, state="refused", reason="R_FAILED")

    def _update_watch_a(self, facts: dict) -> None:
        p = self.rules[self.version]
        res_map = {(r["domain"], r["entry"], r["round"], r["index"]): r for r in facts["results"]}
        margin = p["margin_ppm"]
        for dom_name, dom in self.state["domains"].items():
            line = dom["line"]
            if len(line) <= 1:
                self.holder_watch.pop(dom_name, None)
                continue
            holder, start_e = line[-1]["entry"], line[0]["entry"]
            target = sum(c["proven_ppm"] for c in line[1:])
            watch = self.holder_watch.get(dom_name)
            w1 = watch[2] if (watch and watch[0] == holder and watch[1] == target) else records.ONE
            for idx in range(self.tasks):
                own = res_map.get((dom_name, holder, facts["round"], idx))
                base = res_map.get((dom_name, start_e, facts["round"], idx))
                lg = log_gain(base["cost"], own["cost"], p["cap_ppm"], START_CAP_PPM) if own and base else None
                if lg is not None:
                    w1 = w1 * max(0, 2 * PPM + (target - margin) - lg) // (2 * PPM)
            self.holder_watch[dom_name] = (holder, target, w1, 0)

    def play_one(self, bundles=None):
        """Run one round under candidate option (base, a, b, c)."""
        if self.option == "base":
            return self.play() if bundles is None else self.play(bundles=bundles)
        use_a, use_b = self.option in ("a", "c"), self.option in ("b", "c")
        orig = (records.enter, records._Round.test, records._Round.grow, records._Round.pay)
        if use_b:
            records.enter, records._Round.test, records._Round.grow, records._Round.pay = self._b_hooks()
        try:
            if use_a:
                self._refuse_tripped_a()
            facts = self.facts() if bundles is None else self.facts(bundles=bundles)
            while jobs := records.needed(self.state, facts, self.rules):
                facts["results"] += [self.run(job) for job in jobs]
            self.close(facts)
            if use_a:
                self._update_watch_a(facts)
        finally:
            records.enter, records._Round.test, records._Round.grow, records._Round.pay = orig


# --- Attack 1: 4-round pipelined non-failing time degradation (Family 4) ---


def run_pipelined_exact(job):
    option, gain, follow_start = job
    c_good = round(START * (1.0 - gain))
    wh = CandidateWorld(option)
    wh.commit("A", c_good)
    hon_pay = 0
    for _ in range(DAYS):
        wh.play_one()
        hon_pay += sum(wh.shares()[0].values())

    wa = CandidateWorld(option)
    letters = cycle("ABCDEFGH")
    degrade_at: list[int] = []
    cur = None
    att_pay = 0
    for r in range(DAYS):
        need_c = False
        is_first = len(degrade_at) == 0
        if cur is None:
            need_c = True
        elif wa.line() and wa.line()[-1] == cur and degrade_at[-1] > 900:
            degrade_at[-1] = r + SEAL
            need_c = True
        elif r > wa.bundles[-1]["cutoff_round"] + SEAL and not wa.entry(cur):
            need_c = True
        if need_c:
            idx = len(degrade_at)
            degrade_at.append(9999)
            base_c = c_good if (is_first or not follow_start) else START
            cur = wa.commit(next(letters), lambda _d, rnd, _i, j=idx, c=base_c: WHOLE if rnd >= degrade_at[j] else c)
        wa.play_one()
        att_pay += sum(wa.shares()[0].values())

    return {
        "option": option,
        "gain": gain,
        "follow_start": follow_start,
        "hon_days": hon_pay / 1e6,
        "att_days": att_pay / 1e6,
        "ratio": att_pay / hon_pay if hon_pay else 0.0,
        "records": sum(r["kind"] == "record" for r in wa.book),
    }


def run_degrade_noisy(job):
    option, domain, gain, run_idx = job
    law = laws()[f"{domain} x1"]
    rng = np.random.default_rng([SEED, 1, DOMAINS.index(domain), round(gain * 100), run_idx])
    (eps,) = noise(rng, law, SHARED[1], 1, DAYS)
    good = np.maximum(1, START * (1.0 - (eps + gain))).round().astype(int).tolist()

    wh = CandidateWorld(option)
    hk_h = cycle("ABCD")
    sent_h = None
    hon_pay = 0
    for r in range(DAYS):
        if r == 0 or (wh.line()[-1] != sent_h and r > wh.bundles[-1]["cutoff_round"] + SEAL and not wh.entry(sent_h)):
            sent_h = wh.commit(next(hk_h), lambda _d, rnd, idx: good[rnd][idx])
        wh.play_one()
        hon_pay += sum(wh.shares()[0].values())

    wa = CandidateWorld(option)
    hk_a = cycle("ABCDEFGH")
    degrade_at: list[int] = []
    cur = None
    att_pay = 0
    for r in range(DAYS):
        need_c = False
        if cur is None:
            need_c = True
        elif wa.line() and wa.line()[-1] == cur and degrade_at[-1] > 900:
            degrade_at[-1] = r + SEAL
            need_c = True
        elif r > wa.bundles[-1]["cutoff_round"] + SEAL and not wa.entry(cur):
            need_c = True
        if need_c:
            idx = len(degrade_at)
            degrade_at.append(9999)
            cur = wa.commit(next(hk_a), lambda _d, rnd, i, j=idx: WHOLE if rnd >= degrade_at[j] else good[rnd][i])
        wa.play_one()
        att_pay += sum(wa.shares()[0].values())

    return {"option": option, "domain": domain, "gain": gain, "hon_days": hon_pay / 1e6, "att_days": att_pay / 1e6}


# --- Attack 2: Stateless time-invariant 6-codec Condorcet cycle (Family 1) ---


def condorcet_sequence(gain: float, n_buckets: int = 12, n_ring: int = 6) -> list[tuple[int, ...]]:
    c_min = max(1, round(START * (1.0 - gain)))
    huge = 10**26
    seq: list[tuple[int, ...]] = []

    def step_lw(prev_v: list[int], next_v: list[int]) -> float:
        tot = 0.0
        for pc, nc in zip(prev_v, next_v, strict=True):
            s = max(-0.25, min(0.25, (pc - nc) / pc))
            tot += math.log(1.0 + 2.0 * (s - 0.01))
        return tot * (TASKS / len(prev_v))

    start_v = [START] * n_buckets
    direct = 0
    for m_try in (3, 2):
        if step_lw(start_v, [c_min] * (n_buckets - m_try) + [huge] * m_try) >= 0.65:
            direct = m_try
            break
    if direct >= 2:
        cur = [c_min] * (n_buckets - direct) + [huge] * direct
        seq.append(tuple(cur))
        infected = set(range(n_buckets - direct, n_buckets))
    else:
        best = (-1e9, gain * 0.58)
        for pct in range(30, 85):
            g0 = gain * pct / 100.0
            c_hold = max(c_min, round(START * (1.0 - g0)))
            b0 = [c_hold] * (n_buckets - 1) + [huge]
            b1 = [c_min] * (n_buckets - 2) + [huge, int(huge * 0.74)]
            wmin = min(step_lw(start_v, b0), step_lw(b0, b1))
            if wmin > best[0]:
                best = (wmin, g0)
        c_hold = max(c_min, round(START * (1.0 - best[1])))
        seq.append(tuple([c_hold] * (n_buckets - 1) + [huge]))
        cur = [c_min] * (n_buckets - 2) + [huge, int(huge * 0.74)]
        seq.append(tuple(cur))
        infected = {n_buckets - 2, n_buckets - 1}

    uninfected = [i for i in range(n_buckets - 1, -1, -1) if i not in infected]
    while uninfected and len(seq) < 34:
        nxt = list(cur)
        for idx in infected:
            nxt[idx] = max(c_min * 6, int(cur[idx] * 0.74))
        jumped = False
        while uninfected:
            trial = list(nxt)
            trial[uninfected[0]] = huge
            if step_lw(cur, trial) >= 0.75:
                nxt = trial
                infected.add(uninfected.pop(0))
                jumped = True
            else:
                break
        if not jumped and uninfected:
            u = uninfected[0]
            best_m = 1.0
            for mp in range(135, 102, -1):
                trial = list(nxt)
                trial[u] = int(cur[u] * mp / 100.0)
                if step_lw(cur, trial) >= 0.56:
                    best_m = mp / 100.0
                    break
            if best_m <= 1.0:
                break
            nxt[u] = int(cur[u] * best_m)
            if nxt[u] >= c_min * 8:
                infected.add(uninfected.pop(0))
        cur = nxt
        seq.append(tuple(cur))

    ring_levels = [c_min]
    for _ in range(n_ring - 1):
        ring_levels.append(math.ceil(ring_levels[-1] / 0.74))
    for ph in range(n_ring):
        seq.append(tuple(ring_levels[(b % n_ring - ph) % n_ring] for b in range(n_buckets)))
    return seq


def run_condorcet(job):
    option, kind, domain, gain, run_idx = job
    n_buckets, n_ring = 12, 6
    c_min = max(1, round(START * (1.0 - gain)))
    seq = condorcet_sequence(gain, n_buckets, n_ring)
    ramp, ring = seq[:-n_ring], seq[-n_ring:]
    if kind == "exact":
        buckets = [[(r * 5 + i) % n_buckets for i in range(TASKS)] for r in range(DAYS)]
        mult = [[1.0] * TASKS for _ in range(DAYS)]
    else:
        rng = np.random.default_rng([SEED, 2, DOMAINS.index(domain), round(gain * 100), run_idx])
        buckets = rng.integers(0, n_buckets, size=(DAYS, TASKS)).tolist()
        (eps,) = noise(rng, laws()[f"{domain} x1"], SHARED[1], 1, DAYS)
        mult = np.maximum(0.05, (1.0 - gain - eps) / (1.0 - gain)).tolist()

    wh = CandidateWorld(option)
    hk_h = cycle("ABCD")
    sent_h = None
    hon_pay = 0
    for r in range(DAYS):
        if r == 0 or (wh.line()[-1] != sent_h and r > wh.bundles[-1]["cutoff_round"] + SEAL and not wh.entry(sent_h)):
            sent_h = wh.commit(next(hk_h), lambda _d, rnd, idx: max(1, round(c_min * mult[rnd][idx])))
        wh.play_one()
        hon_pay += sum(wh.shares()[0].values())

    wa = CandidateWorld(option)
    hk_a = cycle("ABCDEFGHIJKLMNOP")
    step_idx, cur, att_pay = 0, None, 0
    for r in range(DAYS):
        need_c = False
        if cur is None:
            need_c = True
        elif wa.line() and wa.line()[-1] == cur:
            step_idx += 1
            need_c = True
        elif r > wa.bundles[-1]["cutoff_round"] + SEAL and not wa.entry(cur):
            need_c = True
        if need_c:
            vec = ramp[step_idx] if step_idx < len(ramp) else ring[(step_idx - len(ramp)) % n_ring]
            cur = wa.commit(
                next(hk_a),
                lambda _d, rnd, idx, v=vec: max(1, round(v[buckets[rnd][idx]] * mult[rnd][idx])),
            )
        wa.play_one()
        att_pay += sum(wa.shares()[0].values())

    return {
        "option": option,
        "kind": kind,
        "domain": domain,
        "gain": gain,
        "hon_days": hon_pay / 1e6,
        "att_days": att_pay / 1e6,
        "ratio": att_pay / hon_pay if hon_pay else 0.0,
    }


# --- Attack 3: Two-miner predecessor-disqualification self-sabotage (Family 3) ---


def run_predecessor(job):
    option, g_alice, g_bob, disq_delay = job
    c_alice = round(START * (1.0 - g_alice))
    c_bob = round(c_alice * (1.0 - g_bob))

    def play_case(sabotage: bool) -> float:
        w = CandidateWorld(option)
        pay = 0
        e_a = w.commit("A", c_alice)
        while not w.line() or w.line()[-1] != e_a:
            w.play_one()
            pay += sum(v for k, v in w.shares()[0].items() if k in ("B", "C"))
        fail_at = [9999]
        e_b = w.commit("B", lambda _d, rnd, _i: "X_HASH" if rnd >= fail_at[0] else c_bob)
        while not w.line() or w.line()[-1] != e_b:
            w.play_one()
            pay += sum(v for k, v in w.shares()[0].items() if k in ("B", "C"))
        for _ in range(disq_delay):
            w.play_one()
            pay += sum(v for k, v in w.shares()[0].items() if k in ("B", "C"))
        w.change(e_a, state="refused", reason="R_BROKEN_TERMS")
        w.play_one()
        pay += sum(v for k, v in w.shares()[0].items() if k in ("B", "C"))
        if sabotage:
            w.commit("C", c_bob)
            fail_at[0] = w.round + SEAL
        while w.round < DAYS:
            w.play_one()
            pay += sum(v for k, v in w.shares()[0].items() if k in ("B", "C"))
        return pay / 1e6

    hon = play_case(False)
    sab = play_case(True)
    return {
        "option": option,
        "g_alice": g_alice,
        "g_bob": g_bob,
        "delay": disq_delay,
        "hon_days": hon,
        "sab_days": sab,
        "ratio": sab / hon if hon else 0.0,
    }


# --- Attack 4: Slow partial degradation probe ---


def run_slow_degrade(job):
    option, gain, drop_to = job
    c_good = round(START * (1.0 - gain))
    c_drop = round(START * (1.0 - drop_to))
    wh = CandidateWorld(option)
    wh.commit("A", c_good)
    hon_pay = 0
    for _ in range(DAYS):
        wh.play_one()
        hon_pay += sum(wh.shares()[0].values())

    wa = CandidateWorld(option)
    turn = [9999]
    e1 = wa.commit("A", lambda _d, rnd, _i: c_drop if rnd >= turn[0] else c_good)
    att_pay = 0
    sent_b = False
    for r in range(DAYS):
        if not sent_b and wa.line() and wa.line()[-1] == e1 and r >= 25:
            turn[0] = r + SEAL
            wa.commit("B", c_good)
            sent_b = True
        wa.play_one()
        att_pay += sum(wa.shares()[0].values())
    return {
        "option": option,
        "gain": gain,
        "drop_to": drop_to,
        "hon_days": hon_pay / 1e6,
        "att_days": att_pay / 1e6,
        "ratio": att_pay / hon_pay if hon_pay else 0.0,
    }


# --- Honest second-step miner on noise.json ---


def run_honest_step(job):
    domain, g1, g2, rel_noise, run_idx = job
    law = laws()[f"{domain} x1"]
    rng = np.random.default_rng([SEED, 3, DOMAINS.index(domain), round(g1 * 100), round(g2 * 100), rel_noise, run_idx])
    e1, e2 = noise(rng, law, SHARED[1], 2, DAYS)
    c1 = np.maximum(1, START * (1.0 - (e1 + g1))).round().astype(int)
    if rel_noise:
        c2 = np.maximum(1, c1 * (1.0 - (e2 / 4.0 + g2))).round().astype(int).tolist()
    else:
        tot_g = 1.0 - (1.0 - g1) * (1.0 - g2)
        c2 = np.maximum(1, START * (1.0 - (e2 + tot_g))).round().astype(int).tolist()
    c1_list = c1.tolist()

    out = {}
    for option in ("base", *OPTIONS):
        w = CandidateWorld(option)
        e_a = w.commit("A", lambda _d, rnd, idx: c1_list[rnd][idx])
        e_b = None
        for r in range(80):
            if e_b is None and w.line() and w.line()[-1] == e_a and r >= 26:
                e_b = w.commit("B", lambda _d, rnd, idx: c2[rnd][idx])
            w.play_one()
        b_credit = sum(row["credit_ppm"] or 0 for row in w.book if e_b and row["entry"] == e_b)
        out[option] = b_credit
    return {"domain": domain, "g1": g1, "g2": g2, "rel_noise": rel_noise, "credits": out}


# --- Honest holder false-end rate on noise.json ---


def run_honest_holder(job):
    domain, gain, run_idx = job
    law = laws()[f"{domain} x1"]
    rng = np.random.default_rng([SEED, 4, DOMAINS.index(domain), round(gain * 100), run_idx])
    (eps,) = noise(rng, law, SHARED[1], 1, DAYS)
    c1 = np.maximum(1, START * (1.0 - (eps + gain))).round().astype(int).tolist()
    out = {}
    for option in ("base", *OPTIONS):
        w = CandidateWorld(option)
        e_a = w.commit("A", lambda _d, rnd, idx: c1[rnd][idx])
        pay = 0
        for _ in range(DAYS):
            w.play_one()
            pay += sum(w.shares()[0].values())
        ended = any(r["kind"] == "end" and r["entry"] == e_a and r["reason"] == "R_FAILED" for r in w.book)
        out[option] = (pay / 1e6, int(ended))
    return {"domain": domain, "gain": gain, "res": out}


def ratio_ci(a, b):
    a, b = np.array(a, dtype=float), np.array(b, dtype=float)
    r = a.mean() / b.mean()
    wide = 1.96 * (a - r * b).std(ddof=1) / math.sqrt(len(a)) / b.mean()
    return [r, r - wide, r + wide]


def aggregate_noisy(rows):
    out = []
    for opt in OPTIONS:
        for dom in DOMAINS:
            for g in (0.10, 0.20):
                cell = [r for r in rows if (r["option"], r["domain"], r["gain"]) == (opt, dom, g)]
                out.append(
                    {
                        "option": opt,
                        "domain": dom,
                        "gain": g,
                        "times": ratio_ci([r["att_days"] for r in cell], [r["hon_days"] for r in cell]),
                    }
                )
    return out


def aggregate_honest_step(step_res):
    out = []
    for dom in DOMAINS:
        for g1, g2 in ((0.10, 0.05), (0.08, 0.05), (0.20, 0.10), (0.20, 0.20)):
            for rel in (1, 0):
                cell = [r for r in step_res if (r["domain"], r["g1"], r["g2"], r["rel_noise"]) == (dom, g1, g2, rel)]
                base_med = float(np.median([r["credits"]["base"] for r in cell]))
                medians = {opt: float(np.median([r["credits"][opt] for r in cell])) for opt in ("base", *OPTIONS)}
                ratios = {opt: (medians[opt] / base_med if base_med > 0 else 1.0) for opt in OPTIONS}
                out.append({"domain": dom, "g1": g1, "g2": g2, "rel_noise": rel, "medians": medians, "ratios": ratios})
    return out


def aggregate_holder(holder_res):
    out = []
    for dom in DOMAINS:
        for g in (0.08, 0.10):
            cell = [r for r in holder_res if (r["domain"], r["gain"]) == (dom, g)]
            ended = {opt: sum(r["res"][opt][1] for r in cell) for opt in OPTIONS}
            base_mean = float(np.mean([r["res"]["base"][0] for r in cell]))
            pay_ratio = {opt: float(np.mean([r["res"][opt][0] for r in cell])) / base_mean for opt in OPTIONS}
            out.append({"domain": dom, "gain": g, "ended": ended, "pay_ratio": pay_ratio})
    return out


def run_p3_ex2():
    out = {}
    for opt in ("base", *OPTIONS):
        w = CandidateWorld(opt)
        w.commit("A", 774_600)
        for _ in range(SEAL + 22):
            w.play_one()
        w.commit("B", 600_000)
        for _ in range(SEAL + 24):
            w.play_one()
        out[opt] = sum(r["credit_ppm"] or 0 for r in w.book)
    return out


def print_summary(result: dict) -> None:
    pipe, cond_e, cond_n = result["pipelined_exact"], result["condorcet_exact"], result["condorcet_noisy"]
    pred, slow = result["predecessor"], result["slow_degrade"]
    steps, holders, p3 = result["honest_step"], result["honest_holder"], result["p3_exception_2"]

    def attack_row(opt: str) -> list[str]:
        p_lo = max(r["ratio"] for r in pipe if r["option"] == opt and r["gain"] <= 0.10)
        p_hi = max(r["ratio"] for r in pipe if r["option"] == opt and r["gain"] > 0.10)
        c_lo = max(
            [r["ratio"] for r in cond_e if r["option"] == opt and r["gain"] <= 0.10]
            + [r["times"][1] for r in cond_n if r["option"] == opt and r["gain"] <= 0.10]
        )
        c_hi = max(
            [r["ratio"] for r in cond_e if r["option"] == opt and r["gain"] > 0.10]
            + [r["times"][1] for r in cond_n if r["option"] == opt and r["gain"] > 0.10]
        )
        pr = max(r["ratio"] for r in pred if r["option"] == opt)
        sl = max(r["ratio"] for r in slow if r["option"] == opt)
        return [opt, f"{p_lo:.3f}", f"{p_hi:.3f}", f"{c_lo:.3f}", f"{c_hi:.3f}", f"{pr:.3f}", f"{sl:.3f}"]

    table(
        "Attacks: worst ratio across cells by option (<= 1.05x below full level, <= 1.20x at 20%)",
        ["Option", "Pipelined <=10%", "Pipelined 20%", "Condorcet <=10%", "Condorcet 20%", "Predecessor", "Slow deg"],
        [attack_row(opt) for opt in OPTIONS],
    )
    table(
        "Honest second-step median credit ratio vs baseline (>= 0.95 required in every cell)",
        ["Option", "Min ratio (rel noise)", "Min ratio (indep noise)", "Min ratio overall", "P3 Ex2", "False ends"],
        [
            [
                opt,
                f"{min(r['ratios'][opt] for r in steps if r['rel_noise'] == 1):.3f}",
                f"{min(r['ratios'][opt] for r in steps if r['rel_noise'] == 0):.3f}",
                f"{min(r['ratios'][opt] for r in steps):.3f}",
                str(p3[opt]),
                str(sum(r["ended"][opt] for r in holders)),
            ]
            for opt in OPTIONS
        ],
    )


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "anchor"
    code = hashlib.sha256((ROOT / "spec" / "records.py").read_bytes()).hexdigest()
    pipe_jobs = [(opt, g, fs) for opt in OPTIONS for g in (0.03, 0.05, 0.10, 0.20) for fs in (False, True)]
    deg_jobs = [(o, d, g, r) for o in OPTIONS for d in DOMAINS for g in (0.10, 0.20) for r in range(NOISY_ATTACK_RUNS)]
    cond_e_jobs = [(opt, "exact", "native", g, 0) for opt in OPTIONS for g in (0.10, 0.20)]
    cond_n_jobs = [
        (o, "noisy", d, g, r) for o in OPTIONS for d in DOMAINS for g in (0.10, 0.20) for r in range(NOISY_ATTACK_RUNS)
    ]
    pred_pairs = ((0.10, 0.05, 2), (0.10, 0.05, 22), (0.15, 0.05, 2), (0.20, 0.04, 1))
    pred_jobs = [(opt, *pair) for opt in OPTIONS for pair in pred_pairs]
    slow_jobs = [(opt, g, d) for opt in OPTIONS for g, d in ((0.10, 0.07), (0.03, 0.005))]
    step_pairs = ((0.10, 0.05), (0.08, 0.05), (0.20, 0.10), (0.20, 0.20))
    step_jobs = [
        (d, g1, g2, rel, r) for d in DOMAINS for g1, g2 in step_pairs for rel in (1, 0) for r in range(HONEST_STEP_RUNS)
    ]
    holder_jobs = [(d, g, r) for d in DOMAINS for g in (0.08, 0.10) for r in range(HONEST_HOLDER_RUNS)]

    with Pool(3) as pool:
        pipe_res = pool.map(run_pipelined_exact, pipe_jobs, 1)
        print("done: pipelined_exact", flush=True)
        pred_res = pool.map(run_predecessor, pred_jobs, 1)
        print("done: predecessor", flush=True)
        slow_res = pool.map(run_slow_degrade, slow_jobs, 1)
        print("done: slow_degrade", flush=True)
        cond_e_res = pool.map(run_condorcet, cond_e_jobs, 1)
        print("done: condorcet_exact", flush=True)
        deg_res = pool.map(run_degrade_noisy, deg_jobs, 2)
        print("done: degrade_noisy", flush=True)
        cond_n_res = pool.map(run_condorcet, cond_n_jobs, 2)
        print("done: condorcet_noisy", flush=True)
        step_res = pool.map(run_honest_step, step_jobs, 2)
        print("done: honest_step", flush=True)
        holder_res = pool.map(run_honest_holder, holder_jobs, 2)
        print("done: honest_holder", flush=True)

    result = {
        "rules": {"version": RULES["meta"]["version"], "sha256": digest("rules", TEXT)},
        "records_py": code,
        "seed": SEED,
        "start_cap_ppm": START_CAP_PPM,
        "pipelined_exact": pipe_res,
        "degrade_noisy": aggregate_noisy(deg_res),
        "condorcet_exact": cond_e_res,
        "condorcet_noisy": aggregate_noisy(cond_n_res),
        "predecessor": pred_res,
        "slow_degrade": slow_res,
        "honest_step": aggregate_honest_step(step_res),
        "honest_holder": aggregate_holder(holder_res),
        "p3_exception_2": run_p3_ex2(),
    }
    (HERE / f"{name}.json").write_text(json.dumps(result) + "\n")
    print_summary(result)
    print(f"\nrules: {json.dumps(result['rules'])}, records.py: {code}")


if __name__ == "__main__":
    main()
