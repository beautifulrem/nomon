import pytest

from vectors.make import CASES, HERE, lines


@pytest.mark.parametrize("fn", CASES)
def test_the_rules_still_give_the_published_answers(fn):
    assert (HERE / f"{fn}.jsonl").read_bytes().splitlines() == lines(fn), "run vectors/make.py and explain the change"


def test_no_file_is_left_over():
    assert {p.stem for p in HERE.glob("*.jsonl")} == set(CASES)


def test_every_code_that_these_rules_give_has_a_vector():
    text = "".join(p.read_text() for p in HERE.glob("*.jsonl"))
    codes = [
        "C_FORMAT",
        "C_VERSION",
        "C_LATE",
        "C_EARLY",
        "C_MISMATCH",
        "C_SECOND",
        "C_UNREGISTERED",
        "B_MANIFEST",
        "B_LICENCE",
        "X_HASH",
        "T_EARLY",
        "T_PROJECT",
        "T_TERMS",
        "T_SIZE",
        "T_GONE",
        "T_FORMAT",
        "T_SAME",
        "P_FORMAT",
        "P_DOMAIN",
        "P_SHARES",
        "R_BEATEN",
        "R_FAILED",
        "R_LEFT",
        "R_BROKEN_TERMS",
        "R_NOT_REBUILT",
        "W_CHECK",
    ]
    assert [code for code in codes if f'"{code}"' not in text] == []


def test_extended_cases_are_answers_not_mentions():
    from spec.codes import CODES
    from vectors.cases import cases, coverage
    from vectors.make import HOTKEY

    rows = list(cases())
    index = coverage(rows)
    assert len({row["id"] for row in rows}) == len(rows) >= 1000
    by_id = {row["id"]: row for row in rows}
    assert all("error" in row for row in rows if row["id"].endswith(("-omit", "-type")))
    assert by_id["starts-limit"]["out"] and not by_id["starts-fail"]["out"]
    assert not by_id["fix-limit"]["out"]["few"] and by_id["fix-fail"]["out"]["few"]
    assert by_id["domain_shares-limit"]["out"][0][HOTKEY] > 2 * by_id["domain_shares-fail"]["out"][0][HOTKEY]
    for test in (1, 2, 5):
        assert by_id[f"bet-{test}-limit"]["out"]["proven"]
        assert not by_id[f"bet-{test}-fail"]["out"]["proven"]
    assert set(index["codes"]) == set(CODES)
    for code in CODES:
        with pytest.raises(ValueError, match=code):
            coverage([row for row in rows if row["id"] not in index["codes"][code]])
    for group in index["rules"].values():
        assert set(group) == {"pass", "fail", "limit"}
        assert "out" in by_id[group["pass"]]
        assert "out" in by_id[group["limit"]]
        with pytest.raises(ValueError):
            coverage([row for row in rows if row["id"] != group["limit"]])


def test_long_histories_exercise_the_whole_payment_path():
    from vectors.cases import history, play

    given = history(5, 64)
    assert history(5, 64) == given != history(6, 64)
    rounds = play(given)
    assert len(rounds) == 64
    assert len({r["evidence"] for r in rounds}) > 5
    assert len({r["claims"]["native"] for r in rounds}) > 2
    assert any(r["shares"]["native"][0] for r in rounds)
    assert any(len(plan["rows"]) > 1 for r in rounds for plan in r["weights"])
    assert {"record", "end"} <= {row["kind"] for r in rounds for row in r["records"]}


def test_export_is_reproducible_and_contains_only_data(tmp_path):
    import hashlib
    import json

    from spec.params import meta
    from vectors.compare import verify_package
    from vectors.export import export

    package = tmp_path / "first"
    export(package)
    manifest = json.loads((package / "manifest.json").read_bytes())
    assert manifest["rules_version"] == meta()["version"]
    assert manifest["vectors"] >= 1000
    assert {p.name for p in package.iterdir()} == {*manifest["files"], "manifest.json"}
    for name, digest in manifest["files"].items():
        assert (package / name).suffix in {".md", ".toml", ".json", ".jsonl"}
        assert hashlib.sha256((package / name).read_bytes()).hexdigest() == digest
    assert (package / "formats.md").read_bytes() == (HERE.parent / "docs/formats.md").read_bytes()
    with pytest.raises(FileExistsError):
        export(package)
    export(tmp_path / "second")
    assert (package / "manifest.json").read_bytes() == (tmp_path / "second/manifest.json").read_bytes()
    assert len(verify_package(package)) == manifest["vectors"]
    (package / "vectors.jsonl").write_bytes(b"")
    with pytest.raises(ValueError, match="bad hash"):
        verify_package(package)


def test_changed_numbers_stop_export():
    from spec.params import RULES
    from vectors.export import check_numbers, prose
    from vectors.make import P

    pages = prose()
    for page, old in (("engine.md", "7,200"), ("formats.md", "1,800"), ("README.md", "65535")):
        assert old in pages[page]
        with pytest.raises(ValueError):
            check_numbers(pages | {page: pages[page].replace(old, "123456")}, P)
    with pytest.raises(ValueError):
        check_numbers(pages, P | {"round_blocks": P["round_blocks"] + 1})
    rules = RULES.read_bytes()
    for old, new in [
        (b"localnet = 720", b"localnet = 721"),
        (b"400_000", b"400_001"),
        (b"value = 30\n", b"value = 31\n"),
    ]:
        with pytest.raises(ValueError, match="rules.toml"):
            check_numbers(pages, P, rules.replace(old, new))


def test_comparison_reports_each_bad_reply_and_withholds_answers(tmp_path, capsys):
    import sys

    from vectors.cases import vector
    from vectors.compare import batch, check_reply

    rows = [vector("credit", n, {"saving_ppm": n}) for n in range(4)]
    stub = tmp_path / "reply.py"
    stub.write_text(
        "import sys, json\n"
        "for n, line in enumerate(sys.stdin):\n"
        "    assert set(json.loads(line)) == {'fn','id','in','v'}\n"
        '    if n == 0: print(\'{"out":0,"id":"credit-0"}\')\n'
        '    if n == 1: print(\'{"id":"credit-1","out":true}\')\n'
        "    if n == 2: print('bad')\n"
    )
    assert batch([sys.executable, str(stub)], rows) == 3
    out = capsys.readouterr().out
    assert "credit-0" not in out
    for n in (1, 2, 3):
        assert f"credit-{n}" in out
    assert check_reply(None, b"{}") == 1
    assert check_reply(rows[0], b'{"id":"credit-0","out":1,"out":0}') == 1
    assert check_reply(rows[0], b'{"id":"credit-0","out":42}') == 1


def test_stored_round_replays_real_files_and_reports_gaps(tmp_path):
    from spec import formats, params, records
    from vectors.cases import example, full_round, replay
    from vectors.compare import stored
    from vectors.make import OWNER, P

    folder = tmp_path / "testnet/0"
    folder.mkdir(parents=True)
    given = full_round(0)
    state, book = records.step(given["before"], given["facts"], given["rules"])
    data = {
        "evidence": state.pop("evidence"),
        "records": book,
        "state": state,
        "bundles": [],
        "results": [],
        "tasks": {"v": 1, "tasks": [], "passed": []},
        "weights": replay(given)["weights"],
        "stakes": example(formats.FILES["stakes"]) | {"claims": {}},
    }
    hashes = {}
    for name, value in data.items():
        payload = formats.dump(name, value)
        (folder / f"{name}.json").write_bytes(payload)
        hashes[name] = formats.digest(name, payload)
    head = example(formats.FILES["round"]) | {
        "network": "testnet",
        "round": 0,
        "previous": None,
        "rules": formats.rules_hash(params.RULES),
        "files": hashes,
        "plan_block": P["plan_block"],
    }
    (folder / "round.json").write_bytes(formats.dump("round", head))
    assert "problem" in next(stored(tmp_path))
    (tmp_path / "inputs.json").write_bytes(
        formats.encode(
            {"testnet/0": {"owner": OWNER, "registered": [OWNER], "team": [], "start": given["facts"]["start"]}}
        )
    )
    (row,) = stored(tmp_path)
    assert row["out"] == replay(given)
    broken = data["weights"]
    broken[0]["rows"][0][1] -= 1
    changed = formats.dump("weights", broken)
    (folder / "weights.json").write_bytes(changed)
    hashes["weights"] = formats.digest("weights", changed)
    (folder / "round.json").write_bytes(formats.dump("round", head))
    problem, row = stored(tmp_path)
    assert problem["problem"] == "stored weights differs"
    assert row["out"] == replay(given)
    (folder / "results.json").write_bytes(b"[]\n")
    assert "problem" in next(stored(tmp_path))
    (folder / "round.json").unlink()
    assert "problem" in next(stored(tmp_path))


def test_vectors_reach_every_public_scoring_rule():
    """A new rule needs a real call, even before somebody adds it to the coverage index."""
    import importlib
    import inspect
    from sys import monitoring

    from spec import formats
    from vectors.cases import cases

    missing = {}
    for path in HERE.parent.joinpath("spec").glob("*.py"):
        if path.stem in {"params", "codes", "__init__"}:
            continue  # configuration and the reason table have separate checks
        module = importlib.import_module(f"spec.{path.stem}")
        for name, fn in inspect.getmembers(module, inspect.isfunction):
            if (
                fn.__module__ == module.__name__
                and not name.startswith("_")
                and name not in {"spec_hash", "rules_hash"}
            ):
                missing[fn.__code__] = f"{module.__name__}.{name}"

    def called(code, offset):
        missing.pop(code, None)
        return monitoring.DISABLE

    tool = next(i for i in range(6) if monitoring.get_tool(i) is None)
    monitoring.use_tool_id(tool, "vector coverage")
    try:
        monitoring.register_callback(tool, monitoring.events.PY_START, called)
        for code in list(missing):
            monitoring.set_local_events(tool, code, monitoring.events.PY_START)
        for row in cases():
            if "out" not in row:
                continue
            if row["fn"] == "read_preference":
                assert formats.write_preference(**row["out"]) == row["in"]["text"]
            if row["fn"] == "read_text":
                assert formats.write_text(*row["out"]) == row["in"]["text"]
            if row["fn"] == "file":
                given = row["in"]
                data = given["text"].encode()
                assert formats.dump(given["name"], formats.load(given["name"], data, given["limit"])) == data
    finally:
        monitoring.free_tool_id(tool)
    assert sorted(missing.values()) == []


def test_contest_limits_are_crossed_in_the_examples():
    from vectors.cases import transitions
    from vectors.make import P, contests

    rows = {name: list(contests(given))[-1] for _, name, given in transitions()}

    def domain(name):
        return rows[name][0]["domains"]["native"]

    assert domain("term-pass")["entries"][0]["state"] == "testing"
    assert domain("term-limit")["entries"][0]["state"] == "expired"
    assert not domain("term-fail")["entries"]
    assert not rows["wait-pass"][1]
    assert rows["wait-limit"][1][-1]["kind"] == "record"
    assert domain("growth-pass")["entries"][0]["grows"] == 1
    assert not domain("growth-limit")["entries"]
    assert sorted(domain("charge-limit")["charged"].values()) == [P["max_entries"]]
    assert sorted(domain("charge-fail")["charged"].values()) == [1, P["max_entries"]]
