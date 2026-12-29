"""Additional inputs for the independent checker. Only the exporter needs the answers."""

import random
from unittest.mock import Mock

from nomon import fetch
from research.money.payout import split_mechanisms
from spec import entries, formats, records, rewards, steering, weights
from spec.codes import CODES, Refused
from spec.params import PPM, RULES_DIR, domains
from vectors import make
from vectors.make import BASE, BLOCK, HASH, HOTKEY, OWNER, SECOND, P

BOUNDARIES = (("pass", -1), ("limit", 0), ("fail", 1))


def history(seed, count):
    """A seed is for reproducing a failure here. Readers get the actual draws."""
    rng = random.Random(seed)
    steps = []
    miners = [HOTKEY, SECOND]
    for n in range(count):
        bundles, outcomes = [], {}
        for cutoff in range(0, n + 1, P["season_rounds"]):
            key = miners[cutoff // P["season_rounds"] % len(miners)]
            opened = n >= cutoff + P["sealed_rounds"]
            row = make._bundle(key, cutoff + 1, cutoff, "admitted" if opened else "committed")
            bundles.append(row)
            outcomes[row["entry"]] = rng.choice([55_000, 75_000, 82_000, 98_000, 130_000])
            if opened and rng.randrange(12) == 0:
                outcomes[f"{row['entry']}@{n}:0"] = "X_HASH"
        steps.append(
            {
                "round": n,
                "tasks": rng.choice([P["screen_tasks"], P["tasks_per_round"], 1, 0]) if n else P["tasks_per_round"],
                "registered": [OWNER, *rng.sample(miners, rng.choice([1, 2, 2, 2]))],
                "bundles": bundles,
                "void": int(n > 0 and rng.randrange(18) == 0),
                "outcomes": outcomes,
                "stakes": {"a": rng.randrange(100), "b": rng.randrange(100)},
                "preferences": {"a": {rng.choice(list(BASE)): rng.randrange(PPM + 1)}},
            }
        )
    return {"seed": seed, "steps": steps}


def payment(state, rows, claims, registered, team, owner, n, block, version, p, base=BASE):
    shares = {d: rewards.shares(dom["line"], n, p) for d, dom in state["domains"].items()}
    pair = weights.weights({d: s[0] for d, s in shares.items()}, base, claims, registered, owner, p)
    return {
        "records": rows,
        "state": formats.digest("state", formats.encode({k: v for k, v in state.items() if k != "evidence"})),
        "evidence": formats.digest("evidence", formats.encode(state["evidence"])),
        "shares": {d: list(s) for d, s in shares.items()},
        "claims": claims,
        "weights": weights.plans(pair, owner, team, n, block, version),
    }


def play(i):
    claims, out = {}, []
    for step, (state, rows) in zip(i["steps"], make.contests(i), strict=True):
        n = step["round"]
        if step["void"]:
            out.append(out[-1] | {"records": []})
            continue
        if n // P["season_rounds"] != state_season(out):
            claims = steering.steer(steering.support(step["stakes"], step["preferences"], list(BASE)), claims, P)
        block = entries.cutoff_block(n, 0, P) + P["plan_block"]
        out.append(payment(state, rows, claims, step["registered"], [], OWNER, n, block, 1, P))
    return out


def state_season(out):
    return entries.season(out[-1]["weights"][0]["round"], P) if out else -1


# {hash of a version of the rules: its domain weights}. The input of a round names the version only.
WEIGHTS = {formats.rules_hash(path): domains(path) for path in RULES_DIR.glob("*.toml")}


def replay(i):
    facts = i["facts"]
    state, rows = records.step(i["before"], facts, i["rules"])
    return payment(
        state,
        rows,
        i["claims"],
        facts["registered"],
        facts["team"],
        i["owner"],
        facts["round"],
        i["block"],
        i["version_key"],
        i["rules"][facts["rules"]],
        WEIGHTS.get(facts["rules"], BASE),
    )


def preference(i):
    from nomon.preferences import Log

    log = Log(i["network"], P, i["prior"], i["known"])
    chain = Mock()
    account = i.get("coldkey", HOTKEY)
    chain.owners.return_value = {account: i["owner"]}
    chain.amounts.return_value = {account: i["stake"]}
    return log.take(chain, Mock(number=i["block"]), account, i["text"], i["signature"])


def delivered(i):
    fetch._place(i["url"])
    fetch._check_head(Mock(status=i["status"], getheader=Mock(return_value=None)), None)
    fetch._compare(i["bytes"], i["found"], i["size"], i["sha256"])


def admit(i):
    data = formats.encode(i["manifest"])
    manifest = fetch._manifest(data, i["manifest"]["domains"], formats.digest("manifest", data), HOTKEY, P)
    for other in i["earlier"]:
        if other["hotkey"] != HOTKEY and all(
            other["files"][k]["sha256"] == manifest["files"][k]["sha256"] for k in ("pack.wasm", "unpack.wasm")
        ):
            raise Refused("B_KNOWN")
    return formats.digest("manifest", data)


def readback(i):
    if i["version_key"] < i["required"]:
        raise Refused("W_KEY")
    expected = weights.chain_upscale_u16(i["planned"])
    if expected != i["returned"]:
        raise Refused("W_UNCONFIRMED")
    return expected


def file_digest(i):
    data = i["text"].encode()
    formats.load(i["name"], data, i["limit"])
    return formats.digest(i["name"], data)


def bet(i):
    ev = records.Evidence.new(P)
    start = records.StartEvidence.new(P)
    need = records.goal(P, i["test"])
    for base, rival, own in i["costs"]:
        value = records.saving(own, rival, P["cap_ppm"])
        gain = records.log_gain(base, own, P["cap_ppm"], P["start_cap_ppm"])
        if value is not None:
            ev.add(value)
        if gain is not None:
            start.add(gain)
    return {
        "proven": ev.proven_ppm(need),
        "start": start.proven_ppm(need),
        "present": str(ev.present(P["margin_ppm"])),
        "goal": str(need),
    }


MODULE = {
    "max_functions": "B_MODULE",
    "max_locals": "B_MODULE",
    "max_table_entries": "B_MODULE",
    "max_items": "B_MODULE",
    "max_function_weight": "B_COMPILE",
    "max_module_weight": "B_COMPILE",
}


def module(i):
    if i["value"] > P[i["measure"]]:
        raise Refused(MODULE[i["measure"]])


OPERATIONS = make.FUNCTIONS | {
    "split_mechanisms": lambda i: split_mechanisms(i["amount"], i["split"], 2),
    "domain_shares": lambda i: list(
        rewards.domain_shares(i["line"], i["book"], i["domain"], i["round"], bool(i["ran"]), P)
    ),
    "module": module,
    "history": play,
    "round": replay,
    "preference": preference,
    "delivery": delivered,
    "admit": admit,
    "readback": readback,
    "file": file_digest,
    "bet": bet,
    "reveal": lambda i: int(entries.is_reveal(i["fields"], i["hash"])),
    "clock": lambda i: [entries.round_of(i["block"], i["first"], P), entries.drand_round_at(i["time"])],
    "saving": lambda i: [
        records.saving(i["own"], i["rival"], P["cap_ppm"]),
        records.log_gain(i["rival"], i["own"], P["cap_ppm"], P["start_cap_ppm"]),
    ],
}


def vector(fn, label, given):
    return {"fn": fn, "id": f"{fn}-{label}", "in": given, "v": 1, **make.evaluate(OPERATIONS[fn], given)}


def example(kind):
    """One member of a format. Each field in turn will be omitted or given a wrong type."""
    if isinstance(kind, list):
        return [example(k) for k in kind]
    if isinstance(kind, dict):
        key = next(iter(kind))
        if key == "?":
            return example(kind[key])
        if key.startswith("<"):
            return {example(key[1:-1]): example(kind[key])}
        return {k: example(v) for k, v in kind.items()}
    kind = kind.removesuffix("?")
    if kind in formats.RANGES:
        return formats.RANGES[kind][0]
    return {
        "hash": HASH,
        "commit": HASH,
        "signature": HASH * 2,
        "image": "build@sha256:" + HASH,
        "account": HOTKEY,
        "entry": "start:native",
        "big": "0",
        "text": "x",
        "signed text": "x",
        "link": "https://a",
        "domain": "native",
        "letters": "n",
        "code": "ok",
        "file": "x",
        "operator": "x",
        "state": "testing",
        "round state": "published",
        "role": "start",
        "event": "start",
        "job": "unpack",
        "receiver": "outside",
        "origin": "log",
        "source of hash": "computed",
    }[kind]


def specimens():
    for name, schema in formats.FILES.items():
        value = example(schema)
        if name == "weights":
            value[1]["mechanism"] = 1
        if name == "job":
            value["inputs"] *= 2
        yield name, value


def files():
    for name, value in specimens():
        text = make.raw(value)
        size = len(text.encode())
        for label, limit in (("pass", size + 1), ("limit", size), ("fail", size - 1)):
            yield "file", f"{name}-{label}", {"name": name, "text": text, "limit": limit}
        row = value[0] if isinstance(value, list) else value
        for key in row:
            for label, replacement in (("omit", {}), ("type", {key: {"!": 0}})):
                changed = {k: v for k, v in row.items() if k != key} | replacement
                wrong = [changed, *value[1:]] if isinstance(value, list) else changed
                yield "file", f"{name}-{key}-{label}", {"name": name, "text": make.raw(wrong), "limit": size + 32}


def observations():
    message = {
        "text": make.PREFERENCE,
        "block": 8_800_000,
        "network": {"genesis": "0x" + HASH, "netuid": 7, "first_cutoff": 8_800_000},
        "owner": HOTKEY,
        "stake": 0,
        "signature": None,
        "known": None,
        "prior": [],
    }
    prior = preference(message)
    # A fixed sr25519 signature by the development account Alice over PREFERENCE.
    alice = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
    signature = (
        "f230d46d6add7436d91a34354f47376a3f19e8a8aedfd82b19272788238f642c"
        "51b1c86a3eb5326c1eb810856eb11c25c9edc773f0399c3682348d8d39d73a87"
    )
    for label, change in {
        "limit": {},
        "pass": {"owner": OWNER, "stake": 1},
        "fail": {"owner": OWNER},
        "signature": {"signature": "00" * 64},
        "signed": {"owner": alice, "coldkey": alice, "signature": signature},
        "wrong-key": {"signature": signature},
        "log": {"known": BLOCK},
        "replay": {"prior": [prior]},
        "expired": {"block": message["block"] + 1},
        "season": {"block": message["block"] - 1},
        "foreign": {"text": make.PREFERENCE.replace(HASH, BLOCK)},
    }.items():
        yield "preference", label, message | change
    response = {"url": "https://example.org/a", "bytes": 10, "size": 10, "status": 200, "found": HASH, "sha256": HASH}
    for label, change in {
        "pass": {"size": 11},
        "limit": {},
        "fail": {"size": 9},
        "address": {"url": "http://example.org"},
        "hash": {"found": BLOCK},
        "status": {"status": 404},
    }.items():
        yield "delivery", label, response | change
    for part in ("pack", "unpack"):
        name = part + ".wasm"
        for label, delta in BOUNDARIES:
            files = example(formats.FILES["manifest"])["files"] | {
                name: {"size": P[f"max_{part}er_bytes"] + delta, "sha256": HASH}
            }
            files["LICENSE"]["size"] = 1
            yield "admit", f"{part}-{label}", {"manifest": make.MANIFEST | {"files": files}, "earlier": []}
    for key in (HOTKEY, SECOND):
        yield "admit", key, {"manifest": make.MANIFEST, "earlier": [make.MANIFEST | {"hotkey": key}]}
    for label, key, got in (("pass", 2, 65535), ("limit", 1, 65535), ("fail", 0, 65535), ("miss", 1, 65534)):
        yield "readback", label, {"required": 1, "version_key": key, "planned": [1], "returned": [got]}
    for code in sorted(CODES):
        if code.startswith(("I_", "X_")):
            yield "result_row", code, make.RESULT_ROW_CASES[0] | {"pack": make._report(code), "unpack": None}


def full_draw(delta):
    rows, outcomes = [], []
    for domain, sources in make.sources().items():
        for n in range(P["tasks_per_round"]):
            row = make.candidate(str(n), sources[n % len(sources)], domain)
            rows.append({k: row[k] for k in make.USED})
            size = P["max_task_bytes"] if domain == "native" and not n else P["large_task_bytes"]
            outcomes.append([domain, n, "ok", size + delta])
    return {"candidates": rows, "block_hash": BLOCK, "cutoff_time": make.CUTOFF, "outcomes": outcomes}


def full_round(tasks):
    facts = {
        "round": 0,
        "rules": HASH,
        "void": 0,
        "start": {"native": BLOCK},
        "team": [],
        "registered": [OWNER],
        "bundles": [],
        "cutoff_hashes": {"0": HASH},
        "tasks": [{"domain": "native", "old_tree_bytes": 1, "new_tree_bytes": 2}] * tasks,
        "results": [],
    }
    for job in records.needed(records.new(), facts, {HASH: P}):
        facts["results"].append(make.answer("result_row", make.RESULT_ROW_CASES[0] | {"job": job})["out"])
    return {
        "facts": facts,
        "before": records.new(),
        "claims": {},
        "owner": OWNER,
        "block": P["plan_block"],
        "rules": {HASH: P},
        "version_key": 1,
    }


def android_round():
    """A sealed Android entry opens alongside a native start line."""
    given = full_round(0)
    facts = given["facts"]
    facts["start"]["android"] = BLOCK
    facts["registered"].append(HOTKEY)
    bundle = make._bundle(HOTKEY, 1, 0, "committed") | {"domains": "a"}
    facts["bundles"] = [bundle]
    for n in range(P["sealed_rounds"]):
        facts["round"] = n
        given["before"], _ = records.step(given["before"], facts, given["rules"])
    bundle["state"] = "admitted"
    facts["round"] = P["sealed_rounds"]
    given["block"] += facts["round"] * P["round_blocks"]
    facts["tasks"] = [{"domain": "android", "old_tree_bytes": 500, "new_tree_bytes": 500}] * P["tasks_per_round"]
    while jobs := records.needed(given["before"], facts, given["rules"]):
        for job in jobs:
            size = 70_000 if job["role"] == "challenger" else 100_000
            case = make.RESULT_ROW_CASES[0] | {"job": job, "pack": make._report(size=size), "rival_cost": 100_000}
            facts["results"].append(make.answer("result_row", case)["out"])
    return given


def edges():
    yield "round", "android", android_round()
    yield "split_mechanisms", "large", {"amount": 2**63, "split": [65535, 0]}
    for label, delta in BOUNDARIES:
        yield "split_mechanisms", label, {"amount": 65535 + delta, "split": [32768, 32767]}
    yield "clock", "before", {"block": 1, "first": 1, "time": entries.DRAND_START - entries.DRAND_SECONDS}
    yield "read_text", "dots", {"text": f"n1r|n|{HASH}|{HOTKEY}|https://a..b"}
    yield "file", "memory", {"text": make.raw(make._report("I_HOST")), "limit": 1000, "name": "result"}
    for label, delta in BOUNDARIES:
        yield "fix", label, full_draw(delta)
        yield (
            "starts",
            label,
            {
                "queue": [["new", "native", P["max_run_bytes"] - 3 + delta]],
                "running": [["old", "native"]],
                "round_bytes": {"native": 1},
                "codecs": {"native": 1},
            },
        )
        yield "clock", label, {"block": 100 + delta, "first": 100, "time": entries.DRAND_START + delta}
        yield "reveal", label, {"fields": [make.raw_field(make.CLAIM)] * (1 + delta), "hash": make.CLAIM_SHA}
        standing = P["standing_ppm"] * P["full_gain_ppm"] // PPM
        gain = P["full_gain_ppm"] - standing + delta
        yield "shares", label, {"round": 0, "line": [{"hotkey": HOTKEY, "gains": [[0, gain, P["decay_ppb"]]]}]}
        record = {"domain": "native", "kind": "record", "round": 0, "credit_ppm": 46_043}
        yield (
            "domain_shares",
            label,
            {
                "line": [{"hotkey": HOTKEY, "gains": [[0, record["credit_ppm"], P["decay_ppb"]]]}],
                "book": [record],
                "domain": "native",
                "round": P["dry_rounds"] - 1 + delta,
                "ran": 1,
            },
        )
        yield (
            "round",
            label,
            full_round(1 - delta) if delta != 1 else full_round(1) | {"before": records.new() | {"round": 0}},
        )
        for key in MODULE:
            yield "module", f"{key}-{label}", {"measure": key, "value": P[key] + delta}
    yield "reveal", "match", {"fields": [make.raw_field(make.CLAIM)], "hash": BLOCK}
    yield "tagged", "empty", {"kind": "tie", "parts": []}
    yield "tagged", "other", {"kind": "seen", "parts": [BLOCK, HOTKEY]}
    yield "order_entries", "empty", {"rows": [], "cutoff_hashes": [], "team": []}
    yield "order_entries", "team", make.CASES["order_entries"][0] | {"team": []}
    yield "step", "repeat", {"steps": [make._histories()[0]["steps"][0]] * 2}
    yield from evidence_cases()
    for seed in (5, 23, 79):
        yield "history", seed, history(seed, 64)
    invalid = history(5, 2)
    invalid["steps"][1]["round"] = 0
    yield "history", "repeat", invalid


def evidence_cases():
    for s in range(-P["cap_ppm"], P["cap_ppm"] + 1, P["ladder_step_ppm"]):
        for d in (-1, 0, 1):
            yield "saving", str(s + d), {"own": PPM - s - d, "rival": PPM}
    yield "saving", "zero", {"own": 0, "rival": PPM}
    for n, costs in enumerate([(None, 1), (1, None), (100, 1), (1, 100)]):
        yield "saving", f"missing-{n}", {"own": costs[0], "rival": costs[1]}
    for test in (1, 2, 5):
        ev = records.Evidence.new(P)
        n = 0
        while not ev.proven_ppm(records.goal(P, test)):
            ev.add(P["cap_ppm"])
            n += 1
        for label, length in (("fail", n - 1), ("limit", n), ("pass", n + 1)):
            yield "bet", f"{test}-{label}", {"test": test, "costs": [[PPM, PPM, PPM - P["cap_ppm"]]] * length}


def transitions():
    """Stop just before, at and after the last counted round of each test."""
    seal = P["sealed_rounds"]
    clocks = {
        "term": (P["term_rounds"], 100_000, 1),
        "growth": (seal + 1 + P["growth_rounds"], 90_000, P["tasks_per_round"]),
        "wait": (2 * (seal + 1) + P["wait_rounds"], 98_500, P["tasks_per_round"]),
    }
    for kind, (stop, cost, tasks) in clocks.items():
        steps = []
        for n in range(stop + 1):
            bundles = [make._bundle(HOTKEY, 1, 0, "committed" if n < seal else "admitted")]
            if kind == "wait" and n > seal:
                state = "committed" if n <= 2 * seal else "admitted"
                bundles.append(make._bundle(SECOND, 2, seal + 1, state))
            steps.append(
                {
                    "round": n,
                    "registered": [HOTKEY, SECOND],
                    "bundles": bundles,
                    "tasks": tasks,
                    "outcomes": {f"{HOTKEY}:1": cost, f"{SECOND}:2": 90_000},
                }
            )
        for label, delta in BOUNDARIES:
            yield "step", f"{kind}-{label}", {"steps": steps[: stop + delta]}
    for label, delta in BOUNDARIES:
        # Silent commitments consume places without starting a run.
        bundles = [
            make._bundle(f"5{n:047x}".replace("0", "z"), n, 0, "refused", "C_LATE")
            for n in range(P["max_entries"] + delta)
        ]
        yield (
            "step",
            f"charge-{label}",
            {"steps": [{"round": seal, "registered": [], "bundles": bundles, "tasks": 0, "outcomes": {}}]},
        )


def cases():
    for fn, inputs in make.CASES.items():
        for n, given in enumerate(inputs):
            yield vector(fn, n, given)
    for group in (files, observations, edges, transitions):
        for fn, label, given in group():
            yield vector(fn, label, given)


# Positive, negative and exact boundary. For total functions the negative case exercises the opposite
# branch (e.g. a different prefix must not give the same digest). See the guide for those boundaries.
WITNESSES = {
    "split_mechanisms": ("pass", "fail", "limit"),
    "decode": (0, 3, 1),
    "digest": (0, 1, 18),
    "tagged": (1, "other", "empty"),
    "read_text": (0, 17, 16),
    "manifest": (0, 4, 3),
    "read_preference": (1, 2, 0),
    "season_at": (2, 0, 3),
    "snapshot_blocks": (2, 0, 1),
    "tree": (1, 6, 5),
    "project": (0, 8, 6),
    "eligible": (0, 6, 5),
    "order": (0, 5, 4),
    "is_entry": (3, 0, 7),
    "enter": (10, 1, 0),
    "licensed": (0, 10, 8),
    "open_claim": (10, 13, 11),
    "order_entries": (0, "team", "empty"),
    "sample_offset": (2, 0, 1),
    "job_limits": (1, 5, 4),
    "cost": (1, 6, 4),
    "result_row": (0, 10, 2),
    "credit": (1, 7, 5),
    "steer": (0, 4, 1),
    "weights": (1, 8, 3),
    "to_u16": (0, 4, 6),
    "step": (0, "repeat", 1),
    "history": (23, "repeat", 5),
    "saving": (0, "zero", P["cap_ppm"]),
    "reveal": ("limit", "match", "fail"),
}
for fn in ("fix", "starts", "shares", "domain_shares", "preference", "delivery", "readback", "round", "clock"):
    WITNESSES[fn] = ("pass", "fail", "limit")


def witnesses():
    for fn, labels in WITNESSES.items():
        yield fn, [f"{fn}-{label}" for label in labels]
    for fn, names in (
        ("file", formats.FILES),
        ("module", MODULE),
        ("admit", ["pack", "unpack"]),
        ("bet", [1, 2, 5]),
        ("step", ["term", "growth", "wait", "charge"]),
    ):
        for name in names:
            key = f"{fn}-{name}"
            yield key, [f"{key}-{label}" for label in ("pass", "fail", "limit")]


def findings(row):
    if "error" in row:
        return {row["error"]}
    out = row["out"]
    if row["fn"] == "fix":
        found = {code for values in out["passed"].values() for _, code in values}
        return found | ({"T_FEW"} if out["few"] else set())
    if row["fn"] == "step":
        return {e[3] for e in out["events"] if e[1] == "end"}
    if row["fn"] == "result_row":
        return {out["code"]}
    return set()


def code_index(rows):
    codes = {code: [] for code in CODES}
    for row in rows:
        for code in findings(row) & codes.keys():
            codes[code].append(row["id"])
    if missing := [code for code, found in codes.items() if not found]:
        raise ValueError(f"missing codes: {missing}")
    return codes


def coverage(rows):
    codes = code_index(rows)
    ids, rules = {row["id"] for row in rows}, {}
    if len(ids) != len(rows):
        raise ValueError("duplicate vector id")
    for key, names in witnesses():
        if absent := set(names) - ids:
            raise ValueError(f"missing {key} cases: {sorted(absent)}")
        rules[key] = dict(zip(("pass", "fail", "limit"), names, strict=True))
    if unknown := OPERATIONS.keys() - {key.split("-")[0] for key in rules}:
        raise ValueError(f"no boundary cases: {unknown}")
    if len(ids) < 1000:
        raise ValueError("fewer than 1000 vectors")
    return {"codes": codes, "rules": rules}
