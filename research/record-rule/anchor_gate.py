"""X3, follow-up to anchor.py on 2026-12-26: test the crown gate (`already_paid > 0 or start_ppm > domain_credit`).

Compares `b-gate` (option b + crown gate) and `c-gate` (option c + crown gate) against `base` on the same noisy
pipelined degradation, Condorcet, exact pipelined, slow degradation, and honest second-step cells as `anchor.py`, with
fresh seed 20270103.

Usage, from the root of the repository:

    uv run --locked --with numpy python research/record-rule/anchor_gate.py [name]
"""

import hashlib
import json
import sys
from itertools import cycle
from multiprocessing import Pool

import anchor as A
import numpy as np
from bets import HERE, ROOT, RULES, SHARED, TEXT, laws, noise, table

from spec import records
from spec.formats import digest

SEED = 20270103
OPTIONS = ("b-gate", "c-gate")


class GatedWorld(A.CandidateWorld):
    """CandidateWorld with the crown gate: when already_paid(line) == 0, winner crowns only if start_ppm > domain_credit."""

    def play_one(self, bundles=None):
        if self.option == "base":
            return self.play() if bundles is None else self.play(bundles=bundles)
        use_a = self.option == "c-gate"
        orig = (records.enter, records._Round.test, records._Round.grow, records._Round.pay, records._Round.crown)
        enter_b, test_b, grow_b, pay_b = self._b_hooks()

        def crown_gate(rnd, name: str, dom: dict) -> None:
            tested = [entry for entry in dom["entries"] if entry["state"] == "testing"]
            uncovered = records.already_paid(dom["line"])
            credited = A.domain_credit(dom["line"])

            def eligible(entry: dict) -> bool:
                return bool(entry["row"]["proven_ppm"]) and (uncovered > 0 or entry.get("start_ppm", 0) > credited)

            winner = next((entry for entry in tested if eligible(entry)), None)
            dom["waited"] = None if winner is None else 0 if dom["waited"] is None else dom["waited"] + 1
            if winner and not (rnd.ahead(tested, winner) and dom["waited"] < rnd.rules[winner["rules"]]["wait_rounds"]):
                holder = dom["line"][-1]
                if len(dom["line"]) > 1:
                    rnd.write(name, "end", holder, reason="R_BEATEN")
                rnd.pay(name, "record", winner, dom["line"])
                grows = max(0, rnd.rules[winner["rules"]]["growth_rounds"] - winner["waited"])
                winner |= {"grows": grows, "state": "record"}
                winner["row"]["state"] = "record"
                dom["waited"] = None
                return
            for entry in tested:
                if eligible(entry):
                    entry["waited"] += 1
                elif entry["row"]["rounds"] >= rnd.rules[entry["rules"]]["term_rounds"]:
                    rnd.end(entry, "expired")

        records.enter, records._Round.test, records._Round.grow, records._Round.pay, records._Round.crown = (
            enter_b,
            test_b,
            grow_b,
            pay_b,
            crown_gate,
        )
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
            records.enter, records._Round.test, records._Round.grow, records._Round.pay, records._Round.crown = orig


def run_pipelined_exact(job):
    option, gain, follow_start = job
    c_good = round(A.START * (1.0 - gain))
    wh = GatedWorld(option)
    wh.commit("A", c_good)
    hon_pay = 0
    for _ in range(A.DAYS):
        wh.play_one()
        hon_pay += sum(wh.shares()[0].values())

    wa = GatedWorld(option)
    letters = cycle("ABCDEFGH")
    degrade_at: list[int] = []
    cur, att_pay = None, 0
    for r in range(A.DAYS):
        need_c = (
            cur is None
            or (bool(wa.line()) and wa.line()[-1] == cur and degrade_at[-1] > 900)
            or (r > wa.bundles[-1]["cutoff_round"] + A.SEAL and not wa.entry(cur))
        )
        if need_c:
            if cur is not None and wa.line() and wa.line()[-1] == cur and degrade_at[-1] > 900:
                degrade_at[-1] = r + A.SEAL
            is_first = len(degrade_at) == 0
            idx = len(degrade_at)
            degrade_at.append(9999)
            base_c = c_good if (is_first or not follow_start) else A.START
            cur = wa.commit(next(letters), lambda _d, rnd, _i, j=idx, c=base_c: A.WHOLE if rnd >= degrade_at[j] else c)
        wa.play_one()
        att_pay += sum(wa.shares()[0].values())
    return {
        "option": option,
        "gain": gain,
        "follow_start": follow_start,
        "ratio": att_pay / hon_pay if hon_pay else 0.0,
        "records": sum(r["kind"] == "record" for r in wa.book),
    }


def run_degrade_noisy(job):
    option, domain, gain, run_idx = job
    law = laws()[f"{domain} x1"]
    rng = np.random.default_rng([SEED, 1, A.DOMAINS.index(domain), round(gain * 100), run_idx])
    (eps,) = noise(rng, law, SHARED[1], 1, A.DAYS)
    good = np.maximum(1, A.START * (1.0 - (eps + gain))).round().astype(int).tolist()

    wh = GatedWorld(option)
    hk_h, sent_h, hon_pay = cycle("ABCD"), None, 0
    for r in range(A.DAYS):
        if r == 0 or (wh.line()[-1] != sent_h and r > wh.bundles[-1]["cutoff_round"] + A.SEAL and not wh.entry(sent_h)):
            sent_h = wh.commit(next(hk_h), lambda _d, rnd, idx: good[rnd][idx])
        wh.play_one()
        hon_pay += sum(wh.shares()[0].values())

    wa = GatedWorld(option)
    hk_a, degrade_at, cur, att_pay = cycle("ABCDEFGH"), [], None, 0
    for r in range(A.DAYS):
        need_c = (
            cur is None
            or (bool(wa.line()) and wa.line()[-1] == cur and degrade_at[-1] > 900)
            or (r > wa.bundles[-1]["cutoff_round"] + A.SEAL and not wa.entry(cur))
        )
        if need_c:
            if cur is not None and wa.line() and wa.line()[-1] == cur and degrade_at[-1] > 900:
                degrade_at[-1] = r + A.SEAL
            idx = len(degrade_at)
            degrade_at.append(9999)
            cur = wa.commit(next(hk_a), lambda _d, rnd, i, j=idx: A.WHOLE if rnd >= degrade_at[j] else good[rnd][i])
        wa.play_one()
        att_pay += sum(wa.shares()[0].values())
    return {
        "option": option,
        "domain": domain,
        "gain": gain,
        "hon_days": hon_pay / 1e6,
        "att_days": att_pay / 1e6,
        "records": sum(r["kind"] == "record" for r in wa.book),
    }


def run_honest_step(job):
    domain, g1, g2, rel_noise, run_idx = job
    law = laws()[f"{domain} x1"]
    rng = np.random.default_rng(
        [SEED, 3, A.DOMAINS.index(domain), round(g1 * 100), round(g2 * 100), rel_noise, run_idx]
    )
    e1, e2 = noise(rng, law, SHARED[1], 2, A.DAYS)
    c1 = np.maximum(1, A.START * (1.0 - (e1 + g1))).round().astype(int)
    if rel_noise:
        c2 = np.maximum(1, c1 * (1.0 - (e2 / 4.0 + g2))).round().astype(int).tolist()
    else:
        tot_g = 1.0 - (1.0 - g1) * (1.0 - g2)
        c2 = np.maximum(1, A.START * (1.0 - (e2 + tot_g))).round().astype(int).tolist()
    c1_list = c1.tolist()

    out = {}
    for option in ("base", *OPTIONS):
        w = GatedWorld(option)
        e_a = w.commit("A", lambda _d, rnd, idx: c1_list[rnd][idx])
        e_b = None
        for r in range(80):
            if e_b is None and w.line() and w.line()[-1] == e_a and r >= 26:
                e_b = w.commit("B", lambda _d, rnd, idx: c2[rnd][idx])
            w.play_one()
        out[option] = sum(row["credit_ppm"] or 0 for row in w.book if e_b and row["entry"] == e_b)
    return {"domain": domain, "g1": g1, "g2": g2, "rel_noise": rel_noise, "credits": out}


def aggregate_deg(deg_res):
    out = []
    for opt in OPTIONS:
        for dom in A.DOMAINS:
            for g in (0.10, 0.20):
                cell = [r for r in deg_res if (r["option"], r["domain"], r["gain"]) == (opt, dom, g)]
                out.append(
                    {
                        "option": opt,
                        "domain": dom,
                        "gain": g,
                        "mean_records": float(np.mean([r["records"] for r in cell])),
                        "times": A.ratio_ci([r["att_days"] for r in cell], [r["hon_days"] for r in cell]),
                    }
                )
    return out


def aggregate_step(step_res, step_pairs):
    out = []
    for dom in A.DOMAINS:
        for g1, g2 in step_pairs:
            for rel in (1, 0):
                cell = [r for r in step_res if (r["domain"], r["g1"], r["g2"], r["rel_noise"]) == (dom, g1, g2, rel)]
                base_med = float(np.median([r["credits"]["base"] for r in cell]))
                medians = {opt: float(np.median([r["credits"][opt] for r in cell])) for opt in ("base", *OPTIONS)}
                ratios = {opt: (medians[opt] / base_med if base_med > 0 else 1.0) for opt in OPTIONS}
                out.append({"domain": dom, "g1": g1, "g2": g2, "rel_noise": rel, "medians": medians, "ratios": ratios})
    return out


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "anchor_gate"
    code = hashlib.sha256((ROOT / "spec" / "records.py").read_bytes()).hexdigest()
    pipe_jobs = [(opt, g, fs) for opt in OPTIONS for g in (0.03, 0.05, 0.10, 0.20) for fs in (False, True)]
    deg_jobs = [
        (o, d, g, r) for o in OPTIONS for d in A.DOMAINS for g in (0.10, 0.20) for r in range(A.NOISY_ATTACK_RUNS)
    ]
    step_pairs = ((0.10, 0.05), (0.08, 0.05), (0.20, 0.10), (0.20, 0.20))
    step_jobs = [
        (d, g1, g2, rel, r)
        for d in A.DOMAINS
        for g1, g2 in step_pairs
        for rel in (1, 0)
        for r in range(A.HONEST_STEP_RUNS)
    ]

    with Pool(3) as pool:
        pipe_res = pool.map(run_pipelined_exact, pipe_jobs, 1)
        deg_res = pool.map(run_degrade_noisy, deg_jobs, 2)
        step_res = pool.map(run_honest_step, step_jobs, 2)

    deg_agg, step_agg = aggregate_deg(deg_res), aggregate_step(step_res, step_pairs)
    result = {
        "rules": {"version": RULES["meta"]["version"], "sha256": digest("rules", TEXT)},
        "records_py": code,
        "seed": SEED,
        "pipelined_exact": pipe_res,
        "degrade_noisy": deg_agg,
        "honest_step": step_agg,
    }
    (HERE / f"{name}.json").write_text(json.dumps(result) + "\n")

    table(
        "Noisy pipelined degradation with crown gate (times honest pay, 95% CI)",
        ["Option", "Domain", "Gain", "Records", "Times (95% CI)"],
        [
            [
                r["option"],
                r["domain"],
                f"{r['gain']:.0%}",
                f"{r['mean_records']:.1f}",
                "{:.3f} ({:.3f}..{:.3f})".format(*r["times"]),
            ]
            for r in deg_agg
        ],
    )
    table(
        "Honest second-step median credit ratio vs baseline",
        ["Option", "Min rel", "Min indep", "Min overall"],
        [
            [
                opt,
                f"{min(r['ratios'][opt] for r in step_agg if r['rel_noise'] == 1):.3f}",
                f"{min(r['ratios'][opt] for r in step_agg if r['rel_noise'] == 0):.3f}",
                f"{min(r['ratios'][opt] for r in step_agg):.3f}",
            ]
            for opt in OPTIONS
        ],
    )
    print(f"\nrules: {json.dumps(result['rules'])}, records.py: {code}")


if __name__ == "__main__":
    main()
