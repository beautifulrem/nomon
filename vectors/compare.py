"""uv run -m vectors.compare PACKAGE ROUNDS CHECKER [MORE_ROUNDS ...] > differences.jsonl

The trial has no independent patch hash, so this comparison cannot show patch exactness as nomon verify --fetch can.
"""

import hashlib
import json
import sqlite3
import subprocess
import sys
from itertools import batched, zip_longest
from pathlib import Path

from spec import formats, params, records, tasks
from vectors.cases import OPERATIONS, coverage, history, vector
from vectors.export import vector_bytes
from vectors.make import P, evaluate, raw


def report(label, problem, **details):
    print(raw({"id": label, "problem": problem, **details}))
    return 1


def distinct(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate key")
    return obj


def answer(row):
    return {k: row[k] for k in ("id", "out", "error") if k in row}


def check_reply(row, line):
    if row is None:
        return report(None, "extra reply", line=line.decode(errors="replace"))
    expected = answer(row)
    try:
        got = json.loads(line or b"", object_pairs_hook=distinct)
        if row.get("ignore_patch_hash") and isinstance(got, dict) and isinstance(got.get("out"), dict):
            got["out"].pop("patch_sha256", None)
        fn = row.get("fn")
        if vector_bytes(fn, got) != vector_bytes(fn, expected):
            return report(row["id"], "checker differs", expected=expected, actual=got)
    except ValueError, RecursionError:
        return report(row["id"], "invalid or missing reply", line=(line or b"").decode(errors="replace"))
    return 0


def batch(command, rows):
    payload = b"".join(vector_bytes(row["fn"], {k: row[k] for k in ("fn", "id", "in", "v")}) + b"\n" for row in rows)
    try:
        process = subprocess.run(command, input=payload, stdout=subprocess.PIPE, timeout=180, check=True)
    except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as error:
        return sum(report(row["id"], str(error)) for row in rows)
    return sum(check_reply(row, line) for row, line in zip_longest(rows, process.stdout.splitlines()))


def verify_package(folder):
    manifest = json.loads((folder / "manifest.json").read_bytes())
    if (
        manifest["rules_version"] != params.meta()["version"]
        or (folder / "rules.toml").read_bytes() != params.RULES.read_bytes()
    ):
        raise ValueError("wrong rules")
    if set(manifest["files"]) != {file.name for file in folder.iterdir()} - {"manifest.json"}:
        raise ValueError("wrong package contents")
    for name, expected in manifest["files"].items():
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"bad hash for {name}")
    rows = [json.loads(line) for line in (folder / "vectors.jsonl").read_bytes().splitlines()]
    if len(rows) != manifest["vectors"] or coverage(rows) != json.loads((folder / "coverage.json").read_bytes()):
        raise ValueError("incomplete vectors")
    return rows


def published(folder):
    for row in verify_package(folder):
        result = evaluate(OPERATIONS[row["fn"]], row["in"])
        if vector_bytes(row["fn"], {"id": row["id"], **result}) != vector_bytes(row["fn"], answer(row)):
            yield {"id": row["id"], "problem": "published answer differs", "expected": answer(row), "actual": result}
        yield {k: row[k] for k in ("fn", "id", "in", "v")} | result


def random_histories():
    for seed in range(10000, 20000):
        case = vector("history", seed, history(seed, P["sealed_rounds"] + 1 + seed % 4))
        if "error" in case:
            yield {"id": case["id"], "problem": "invalid random history"}
        yield case


def read(folder, name, hashes=None):
    data = (folder / f"{name}.json").read_bytes()
    if hashes is not None and formats.digest(name, data) != hashes.get(name, hashes.get(f"{name}.json")):
        raise ValueError(f"wrong or missing digest of {name}")
    return formats.load(name, data, P["max_round_file_bytes"])


def round_case(label, folder, head, before, cutoffs, claims, context, rules):
    def get(name):
        return read(folder, name, head["files"])

    n = head["round"]
    facts = {
        "round": n,
        "rules": head["rules"],
        "void": int(head["state"] == "void"),
        "registered": context["registered"],
        "team": context["team"],
        "start": context["start"],
        "cutoff_hashes": cutoffs,
        "tasks": [],
        "bundles": [],
        "results": [],
    }
    book, state, plans = [], before, None
    if not facts["void"]:
        facts.update(tasks=get("tasks")["tasks"], bundles=get("bundles"), results=get("results"))
        book, plans = get("records"), get("weights")
        state = get("state") | {"evidence": get("evidence")}
        if {"stakes", "stakes.json"} & head["files"].keys():
            claims = get("stakes")["claims"]
        elif (
            claims is None
            or before["round"] // rules[head["rules"]]["season_rounds"] != n // rules[head["rules"]]["season_rounds"]
        ):
            raise ValueError("no season claims")
    given = {
        "before": before,
        "facts": facts,
        "claims": claims or {},
        "owner": context["owner"],
        "rules": rules,
        "block": head["plan_block"],
        "version_key": plans[0]["version_key"] if plans else 0,
    }
    row = vector("round", label, given)
    expected = {
        "state": formats.digest("state", formats.encode({k: v for k, v in state.items() if k != "evidence"})),
        "evidence": formats.digest("evidence", formats.encode(state["evidence"])),
        "records": book,
    }
    if plans:
        expected["weights"] = plans
    return row, state, claims, expected


def thin_files(folder):
    head = read(folder, "round")
    if head["rules"] != formats.rules_hash() or head["round"] != 1:
        raise ValueError("wrong thin-line rules or round")
    names = {"book", "bundles", "candidates", "receipt", "records", "results", "tasks", "weights"}
    if set(head["files"]) != {f"{kind}.json" for kind in names}:
        raise ValueError("wrong thin-line files")
    data = {}
    for kind in sorted(names):
        name = f"{kind}.json"
        raw_file = (folder / name).read_bytes()
        if formats.digest(kind, raw_file) != head["files"][name]:
            raise ValueError(f"wrong digest of {name}")
        data[kind] = json.loads(raw_file)
    return head, data


def check_trial_draw(head, data, task):
    drawn = tasks.order(data["candidates"], head["selection_hash"])[task["domain"]]
    keys = (*formats.ORDER["candidates"], "version_old")
    if task["position"] >= len(drawn) or any(drawn[task["position"]][k] != task[k] for k in keys):
        raise ValueError("missing or different candidate at the trial task position")


def thin_line(folder):
    """The one-task trial predates daily state. Check the decisions its files contain."""
    head, data = thin_files(folder)
    book, receipt = data["book"], data["receipt"]
    (result,) = data["results"]
    (task,) = data["tasks"]["tasks"]
    check_trial_draw(head, data, task)
    if (
        book["records"]
        or data["records"]
        or receipt["task"] != task
        or receipt["result"] != {k: v for k, v in result.items() if k != "v"}
    ):
        raise ValueError("inconsistent thin-line book, task or result")
    manifest = read(folder, "manifest")
    if formats.digest("manifest", formats.encode(manifest)) != receipt["bundle"]:
        raise ValueError("wrong thin-line bundle")
    (measured,) = read(folder, "measured")
    # The first probe used the manifest's raw 247851 bytes and got 46608 instead
    # of 45118. X11 records the compressed size by module hash (engine §6).
    study = folder.parents[1] / "wasm-cost/native/mac.jsonl"
    with study.open("rb") as stream:
        sample = json.loads(stream.readline())
    if sample["modules"]["unpack"] != manifest["files"]["unpack.wasm"]["sha256"]:
        raise ValueError("wrong study unpacker")
    cost = {
        "patch_bytes": result["patch_bytes"],
        "unpacker_bytes": sample["module_sizes"]["unpack"]["zstd19"],
        "framing_bytes": 0,
    }
    report_input = {
        "job": result,
        "expected_sha256": task["new_tree_sha256"],
        "rival_cost": None,
        "charged_bytes": receipt["charged_bytes"],
        "framing_bytes": 0,
        "pack": {
            "code": "ok",
            "fuel": measured["fuel_pack"],
            "output": {"size": result["patch_bytes"], "sha256": result["patch_sha256"]},
        },
        "unpack": {"code": "ok", "fuel": measured["fuel_unpack"], "output": {"sha256": result["output_sha256"]}},
    }
    weights_input = {k: book[k] for k in ("owner", "registered", "team", "round", "version_key")}
    weights_input.update(block=head["plan_block"], claims={}, domain_shares={})
    checks = [
        ("cost", cost, {"cost": result["cost"], "charged_bytes": receipt["charged_bytes"]}),
        ("result_row", report_input, result),
        ("weights", weights_input, data["weights"]),
    ]
    checks.extend(thin_weights(folder, book, data["weights"]))
    for i, (fn, given, expected) in enumerate(checks):
        row = vector(fn, f"thin-line/round-1/{i}", given)
        if fn == "result_row":
            row["ignore_patch_hash"] = True
            row["out"].pop("patch_sha256")
            expected = {k: v for k, v in expected.items() if k != "patch_sha256"}
        if row.get("out") != expected:
            yield {"id": row["id"], "problem": "stored answer differs", "expected": expected, "actual": answer(row)}
        yield row


def thin_weights(folder, book, plans):
    run = json.loads((folder / "run.json").read_bytes())
    chain = read(folder, "chain", {"chain": run["chain"]})
    if [r["mechanism"] for r in chain] != [0, 1]:
        raise ValueError("missing thin-line mechanism")
    for plan, row in zip(plans, chain, strict=True):
        if book["registered"][row["uid"]] != row["hotkey"]:
            raise ValueError("wrong thin-line UID")
        yield (
            "to_u16",
            {"hotkeys": book["registered"], "owner": book["owner"], "vector": {k: v for k, v, _ in plan["rows"]}},
            [[row["uid"], row["planned"]]],
        )
        yield (
            "readback",
            {
                "planned": [row["planned"]],
                "returned": [row["returned"]],
                "version_key": plan["version_key"],
                "required": book["version_key"],
            },
            [row["returned"]],
        )


def peer_folders(root, ctx):
    peer = root / "peer"
    validators = ctx.get("validators", [None, None])[1:]
    if len(validators) <= 1:
        return [peer]
    folders = {p.name: p for p in peer.iterdir() if p.is_dir()}
    return [folders[who] for who in validators]


def shared(head):
    """What two validators sign alike: all but the values of the machine itself, as nomon/round.py compares them."""
    return {k: v for k, v in head.items() if k not in {"own", "previous", "previous_chain", "runner", "wasmtime"}}


def local_recording(root):
    """The peer stores only its header, signature and measurements. Replay shared files once."""
    ctx = json.loads((root / "context.json").read_bytes())
    heads, inputs, previous = [], {}, None
    folders = {str(n) for n in range(len(ctx["rounds"]))}
    peers = peer_folders(root, ctx)
    for base in (root, *peers):
        if {p.name for p in base.iterdir() if p.name.isdecimal()} != folders:
            raise ValueError("missing or extra local round")
    for n, snapshot in enumerate(ctx["rounds"]):
        folder = root / str(n)
        head = read(folder, "round")
        if head["network"] != "localnet" or head["round"] != n or head["previous"] != previous:
            raise ValueError(f"local chain broken at {n}")
        for base in peers:
            if shared(read(base / str(n), "round")) != shared(head):
                raise ValueError(f"local headers differ at {n}")
        previous = formats.digest("round", formats.encode(head))
        label = f"localnet/{n}"
        heads.append((n, label, folder, head))
        inputs[label] = snapshot | {"team": ctx["team"], "start": ctx["start"]}
    yield from transitions(heads, inputs, recorded=True)


def stored(root):
    if not root.is_dir():
        yield {"id": str(root), "problem": "missing archive folder"}
        return
    for name, reader in (("context.json", local_recording), ("book.json", thin_line)):
        if (root / name).is_file():
            try:
                yield from reader(root)
            except (OSError, KeyError, ValueError, TypeError, IndexError, RecursionError) as error:
                yield {"id": str(root), "problem": f"cannot replay: {error}"}
            return
    contexts = root / "inputs.json"
    try:
        inputs = json.loads(contexts.read_bytes()) if contexts.exists() else {}
    except (OSError, ValueError, RecursionError) as error:
        yield {"id": str(contexts), "problem": f"cannot replay: {error}"}
        return
    # A correction has its own directory and predecessor. Never use directory order as its ancestry.
    heads = []
    for folder in sorted(p for p in root.glob("*/*") if p.is_dir()):
        label = folder.relative_to(root).as_posix()
        try:
            head = read(folder, "round")
            heads.append((head["round"], label, folder, head))
        except (ValueError, OSError) as error:
            yield {"id": label, "problem": str(error)}
    yield from transitions(heads, inputs)


def _local_misses(previous, current, inputs, p):
    """The two contexts name the validator that both publications have to be from."""
    from nomon.receipts import missed_rounds

    (prior, earlier, _), (label, later, _) = previous, current
    key = inputs[label].get("validator")
    if not key or inputs[prior].get("validator") != key:
        raise ValueError("missing local validator for publication gap")
    return missed_rounds(earlier, later, key, p)


def transitions(heads, inputs, recorded=False):
    previous = {}
    for n, label, folder, head in sorted(heads):
        try:
            network = head["network"]
            if not recorded and network != folder.parent.name:
                raise ValueError("archive network differs from the round")
            rules = {formats.rules_hash(p): params.load(network, p) for p in params.RULES_DIR.glob("*.toml")}
            current = label, folder, head
            if n == 0 and head["previous"] is None:
                before, cutoffs, claims = records.new(), {}, None
            else:
                prior, before, cutoffs, claims = previous[network, head["netuid"], head["previous"]]
                if prior[2]["round"] != n - 1:
                    cutoffs = cutoffs | _local_misses(prior, current, inputs, rules[head["rules"]])
            cutoffs = cutoffs | {str(n): head["cutoff_hash"]}
            row, state, claims, expected = round_case(
                label, folder, head, before, cutoffs, claims, inputs[label], rules
            )
            previous[network, head["netuid"], formats.digest("round", formats.encode(head))] = (
                current,
                state,
                cutoffs,
                claims,
            )
            for key, value in expected.items():
                if row.get("out", {}).get(key) != value:
                    yield {
                        "id": label,
                        "problem": f"stored {key} differs",
                        "expected": value,
                        "actual": row.get("out", {}).get(key),
                    }
            yield row
        except (OSError, KeyError, ValueError, TypeError, IndexError, sqlite3.Error) as error:
            yield {"id": label, "problem": f"cannot replay: {error}"}


def compare(package, rounds, checker, *more):
    command = [checker.resolve(strict=True), (package / "rules.toml").resolve()]
    differences, empty = 0, False
    groups = [("vectors", published(package)), ("histories", random_histories())]
    groups.extend(
        ("thin-line checks" if (path / "book.json").is_file() else "rounds", stored(path)) for path in (rounds, *more)
    )
    for name, rows in groups:
        count = 0
        for group in batched(rows, 64):
            ready = []
            for row in group:
                if "problem" in row:
                    print(raw(row))
                    differences += 1
                else:
                    ready.append(row)
            if ready:
                differences += batch(command, ready)
                count += len(ready)
        print(name, count, "differences so far", differences, file=sys.stderr)
        empty |= not count
    if differences:
        return 1
    if empty:
        print("empty comparison group", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(compare(*(Path(arg) for arg in sys.argv[1:])))
