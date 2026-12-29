"""Data carried by each scored prefix of a control state."""

from collections import Counter
from copy import copy, deepcopy

from spec import formats, records, rewards, weights
from spec.params import PPM, domains
from tests.world import P, World, key

OWNER = key("D")
EVENTS = ("good", "void", "few", "fail", "remove", "leave")
BASE = domains()


def initial():
    """A sealed pipeline. All three commitments exist before the first decision."""
    w = World(tasks=P["tasks_per_round"])
    for letter, price in zip("ABC", (740_000, 510_000, 340_000), strict=True):
        w.commit(letter, price)
        w.play()
    assert w.round == P["sealed_rounds"]
    return w


def inputs(w, event):
    facts = w.facts(void=int(event == "void"))
    line = w.line()[1:]
    oldest, holder = (line[0], line[-1]) if line else (w.bundles[0]["entry"],) * 2
    if event == "few":
        facts["tasks"] = []
    if event == "remove":
        facts["bundles"] = [
            b | {"state": "refused", "reason": "R_BROKEN_TERMS"} if b["entry"] == oldest else b
            for b in facts["bundles"]
        ]
    if event == "leave":
        facts["registered"].remove(holder.split(":")[0])
    if event == "fail":
        w.cost = w.cost | {holder: lambda *_: "X_UNSTABLE"}
    while jobs := records.needed(w.state, facts, w.rules):
        facts["results"].extend(w.run(job) for job in jobs)
    return facts


def uncovered(line):
    """An unpaid debt is the largest positive excess on any suffix of the predecessor line."""
    debts = [
        sum(c["spent_ppm"] for c in line[i:]) - sum(c["proven_ppm"] for c in line[i + 1 :]) for i in range(len(line))
    ]
    return max([0, *debts])


def check_credit(line, row, ev):
    """Assign a new segment only above both high-water marks, including grants still fading."""
    gain = rewards.credit(row["gain_ppm"])
    growing = row["kind"] == "gain"
    before = line[:-1] if growing else line
    previous = sum(v for _, v, _ in line[-1]["gains"]) if growing else 0
    ceiling = gain if len(before) == 1 else ev["start_ppm"]
    standing = sum(c["spent_ppm"] + sum(g[1] for g in c["gains"]) for c in line)
    low = max(uncovered(before) + previous, gain - ceiling + standing)
    assert row["gain_ppm"] == ev["proven_ppm"]
    assert row["credit_ppm"] == max(0, gain - low), (row, low, gain)


def check_book(before, after, book, evidence):
    line = deepcopy(before["domains"]["native"]["line"])
    seq, previous = before["sequence"], before["previous"]
    for row in book:
        assert (row["sequence"], row["previous"]) == (seq, previous)
        previous = formats.digest("record", formats.encode(row))
        seq += 1
        if row["kind"] in ("record", "gain"):
            check_credit(line, row, evidence[row["entry"]])
        old = records.domain_credit(line)
        if row["kind"] == "end" and row["entry"] == line[-1]["entry"] and row["reason"] != "R_BEATEN":
            old -= sum(rewards.live(v, row["round"] - r, d) // rewards.UNIT for r, v, d in line[-1]["gains"])
        records.enter(line, row)
        assert records.domain_credit(line) == old + (row["credit_ppm"] or 0)
    assert (seq, previous) == (after["sequence"], after["previous"])
    assert line == after["domains"]["native"]["line"]


def plans(state, facts):
    line = state["domains"]["native"]["line"]
    paid, vacant = rewards.shares(line, facts["round"], P)
    assert sum(paid.values()) + vacant == PPM and vacant >= 0
    registered = [OWNER, *facts["registered"]]
    claims = {"native": P["season_step_ppm"]}
    pair = weights.weights({"native": paid}, BASE, claims, registered, OWNER, P)
    for vector in pair:
        assert sum(vector.values()) == PPM and min(vector.values()) > 0
        assert set(vector) <= set(registered)
        assert max(weights.to_u16(vector, registered, OWNER).values()) == weights.U16_MAX
    block = facts["round"] * P["round_blocks"] + P["plan_block"]
    rows = weights.plans(pair, OWNER, [], facts["round"], block, 1)
    assert [r["mechanism"] for r in rows] == [0, 1]
    return formats.dump("weights", rows)


def score(parent, event):
    w = copy(parent)
    facts = inputs(w, event)
    # Observe the ladder just before decide removes beaten holders from the active evidence.
    play = records._Round(w.state, facts, w.rules)
    if facts["void"]:
        assert records.step(w.state, facts, w.rules) == (parent.state, [])
        w.round += 1
        return w
    play.run()
    evidence = {e["entry"]: e["row"] for e in play.domains["native"]["entries"]}
    state, book = records.step(w.state, facts, w.rules)
    check_book(w.state, state, book, evidence)
    plan = plans(state, facts)
    formats.dump("records", book)
    formats.dump("evidence", state["evidence"])
    formats.dump("state", {k: v for k, v in state.items() if k != "evidence"})
    # Same committed facts, different delivery order and a cold restart from the journal.
    results = facts["results"]
    for rows in (results[::-1], sorted(results, key=lambda row: row["entry"])):
        cold = formats.encode(w.state)
        other, journal = records.step(formats.decode(cold, len(cold)), facts | {"results": rows}, w.rules)
        assert (other, journal, plans(other, facts)) == (state, book, plan)
    w.state, w.book, w.round = state, w.book + book, w.round + 1
    return w


def histories():
    words = Counter()
    root = initial()
    grant = 0

    def visit(w, mask):
        nonlocal grant
        if len(mask) == 3:
            words[mask] += 1
            return
        for event in EVENTS:
            after = score(w, event)
            if not mask and event == "good":
                grant = after.book[-1]["credit_ppm"]
            visit(after, (*mask, event == "void"))

    visit(root, ())
    assert grant > 0 and sum(words.values()) == len(EVENTS) ** 3
    return words, grant
