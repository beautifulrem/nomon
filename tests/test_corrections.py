"""A published mistake of ours is worked out again (INC-08): one history with the mistake, one without it."""

import json
import shutil
from pathlib import Path

import pytest

from deploy import rounds as pages
from deploy import upgrade
from nomon import cli, recompute, season_input, verify
from nomon import correct as corrections
from nomon import engine as process
from nomon.correct import copy_of, correct, take_over
from nomon.fetch import local
from nomon.journal import request
from nomon.outbox import Replies
from nomon.preferences import write
from nomon.public import _folders, publish
from nomon.signer import serve
from nomon.verdict import verdict
from spec.codes import Refused
from spec.entries import cutoff_block
from spec.formats import digest, dump
from spec.weights import to_u16
from tests import old_database as old
from tests import test_round as rounds
from tests.test_pause import closing
from tests.test_round import MINER1_KP, MINER2_KP, VAL1_KP, VAL2_KP
from tests.test_verify_cli import _sign_again, _without_codecs, _write_context

FIRST, NEXT = old.SEALED, old.SEALED + 3  # the entries open in the first; from the other on the new line counts
WORKED_OUT = ("bundles", "evidence", "records", "results", "state", "weights")


def _history(folder, patch, fault=None, until=NEXT, unpaid=(), wrong=FIRST, pauses=()):
    """Rounds up to `until`, each with its weights on chain, but for those in `unpaid`. `fault` spoils the engine while
    round `wrong` is judged."""
    engine, _, chain, ran = old.engine(folder, patch)
    engine.cfg.pauses = lambda: [*pauses]
    chain.keeps = 10**9
    for number in range(until):
        with patch.context() as spoiled:
            if fault and number in (wrong - 1, wrong):  # an entry opens while the round before is still judged
                fault(spoiled, engine)
            old.play(engine, chain, [number])
        if number not in unpaid:
            _weigh(engine, chain, number)
    return engine, chain, ran


def _weigh(engine, chain, number):
    """The weights of a round are sent and read back."""
    at = chain.head()
    keys, rows = chain.hotkeys(at), []
    for plan in json.loads(engine._get_round_doc(number, "weights")):
        vector = to_u16({hotkey: ppm for hotkey, ppm, _ in plan["rows"]}, keys, chain.owner_hotkey(at))
        row = {"block": at.number, "mechanism": plan["mechanism"], "v": 1}
        rows += [row | {"uid": u, "hotkey": keys[u], "planned": x, "returned": x} for u, x in vector.items()]
    folder = engine.cfg.rounds_dir / "localnet" / str(number)
    (folder / "chain.json").write_bytes(dump("chain", rows))
    assert engine.run(number) == "weighed"


def _files(engine, number):
    return {name: json.loads(engine._get_round_doc(number, name)) for name in WORKED_OUT}


def _refused(patch, engine):
    """Our check of the modules has a fault, and refuses the better codec."""
    honest = engine._check_bundle

    def check(round_, entry, modules, p):
        wrong = entry.startswith(MINER1_KP.ss58_address)
        return {"code": "B_SIZE"} if wrong else honest(round_, entry, modules, p)

    patch.setattr(engine, "_check_bundle", check)


def _failed(patch, engine):
    """Our runner has a fault, and gives the better codec a patch as large as the file."""
    honest = engine.job_runner

    def run(runner, modules, *more, **options):
        pack, unpack = honest(runner, modules, *more, **options)
        if modules["pack.wasm"].sha256 == _pack(engine):
            pack["output"]["size"] *= 3
        return pack, unpack

    patch.setattr(engine, "job_runner", run)


def _row(engine):
    return next(c for c in engine.store.all_commitments() if c["hotkey"] == MINER1_KP.ss58_address)


def _pack(engine):
    return (engine.store.get_bundle(_row(engine)["manifest"]) or {}).get("pack_sha256")


def _fix(engine, **change):
    corrects = engine.store.get_round(FIRST)["round_hash"]
    entry = f"{_row(engine)['hotkey']}:{_row(engine)['block']}"
    fix = {"corrects": corrects, "round": FIRST, "from_round": NEXT, "entries": [entry], "reason": "Ours."}
    return fix | change


@pytest.mark.parametrize(
    ("wrong", "known"),
    [(FIRST, True), (FIRST + 1, True), (FIRST, False)],
    ids=["refused during the pause", "refused after it", "pause known too late"],
)
def test_a_pause_that_stood_then_is_applied_again(tmp_path, monkeypatch, wrong, known):
    """The domain is paused in the round in which the entry opens. A pause that reached the list maker only after its
    lists had closed held nothing up, and the candidates of the round show that."""
    pauses = closing(FIRST, ["native"])

    def refused(patch, engine):
        honest = engine._admit_fetched

        def admit(round_, c):
            if round_ == wrong and c["hotkey"] == MINER1_KP.ss58_address:
                return engine._refuse(round_, c, "B_SIZE")
            return honest(round_, c)

        patch.setattr(engine, "_admit_fetched", admit)

    then = pauses if known else ()
    calm, *_ = _history(tmp_path / "calm", monkeypatch, pauses=then)
    engine, chain, _ = _history(tmp_path / "wrong", monkeypatch, refused, wrong=wrong, pauses=then)
    engine.cfg.pauses = lambda: pauses
    fix = _fix(engine, round=wrong, corrects=engine.store.get_round(wrong)["round_hash"])
    engine.cfg.network["corrections"] = [fix]
    states = {}
    correct(engine, fix)
    for number in range(wrong, NEXT):
        assert _files(engine, number) == _files(calm, number), number
        [states[number]] = [row["state"] for row in _files(engine, number)["bundles"] if row["entry"] in fix["entries"]]
        assert engine.run(number) == "weighed"
    held = known and wrong == FIRST
    assert states == dict.fromkeys(range(wrong, NEXT), "admitted") | ({FIRST: "fetched"} if held else {})
    old.play(engine, chain, [NEXT])
    said = _verifier(monkeypatch, [engine], chain, NEXT + 1)(str(NEXT), fix, public=True)
    # As in any round with a pause, only the word of the list maker says that both entries had to wait.
    assert said["status"] == ("not checked" if known else "match"), said["reason"]
    assert [(row["code"], row["round"]) for row in said["unproven"]] == [("fetched", FIRST)] * (2 if known else 0)


@pytest.mark.parametrize("fault", [_refused, _failed])
def test_a_corrected_line_is_the_one_without_our_mistake(tmp_path, monkeypatch, fault):
    calm, chain, _ = _history(tmp_path / "calm", monkeypatch)
    engine, chain, ran = _history(tmp_path / "wrong", monkeypatch, fault)
    root = engine.cfg.rounds_dir / "localnet"
    before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
    paid = {number: engine._get_round_doc(number, "chain") for number in range(FIRST, NEXT)}
    assert _files(engine, FIRST) != _files(calm, FIRST)
    ran.clear()
    fix = _fix(engine)
    engine.cfg.network["corrections"] = [fix]
    told = correct(engine, fix)
    assert set(told) == set(range(FIRST, NEXT)) and {"evidence", "records"} & told[FIRST].keys()
    assert {run[0] for run in ran} == {_pack(engine)}  # nobody else runs again
    last = engine.store.get_round(FIRST - 1)["round_hash"]
    for number in range(FIRST, NEXT):
        assert _files(engine, number) == _files(calm, number), number
        old_hash = digest("round", before[root / str(number) / "round.json"])
        assert engine.run(number) == "weighed"
        folder = root / f"{number}-{old_hash[:8]}"
        head = json.loads((folder / "round.json").read_bytes())
        assert (head["corrects"], head["previous"]) == (old_hash, last)
        assert (folder / "chain.json").read_bytes() == paid[number]  # what was paid stays paid
        assert (engine.cfg.public_mirror / "bundles" / _row(engine)["manifest"]).is_dir()
        last = digest("round", (folder / "round.json").read_bytes())
    assert {path: path.read_bytes() for path in before} == before
    old.play(engine, chain, [NEXT])
    head = json.loads((root / str(NEXT) / "round.json").read_bytes())
    assert (head["corrects"], head["previous"], head["previous_chain"]) == (None, last, digest("chain", paid[NEXT - 1]))


def _corrected(tmp_path, patch, fault=_refused, **change):
    """A history with the mistake, its correction, and the round that builds on it."""
    engine, chain, _ = _history(tmp_path, patch, fault)
    fix = _fix(engine, **change)
    engine.cfg.network["corrections"] = [fix]
    told = correct(engine, fix)
    for number in range(FIRST, NEXT):
        engine.run(number)
    old.play(engine, chain, [NEXT])
    return engine, chain, fix, told


def _names(engine):
    root = engine.cfg.rounds_dir / "localnet"
    return root, {number: next(path.name for path in root.glob(f"{number}-*")) for number in range(FIRST, NEXT)}


def _verifier(patch, engines, chain, number, root=None):
    """`nomon verify` on the folder of the first engine, or on a finished public tree."""
    engine = engines[0]
    _without_codecs(patch)
    patch.setattr(verify, "versions", lambda _: engine.cfg.versions)
    patch.setattr(verify, "_draw", lambda *_: [])
    patch.setattr(verify, "verify_receipt", lambda item, *_, **__: item["result"] | {"v": 1})
    patch.setattr(verify, "_check_charges", lambda *_: None)
    if root is None:
        starts = {domain: row["manifest"] for domain, row in engine.cfg.start_bundles.items()}
        root = engine.cfg.rounds_dir / "localnet"
        _write_context(root, engines, chain, starts, old.P, number)

    def check(folder, *fixes, public=False):
        init = verify.Replay.__init__

        def with_chain(self, *args):
            init(self, *args)
            self.chain, self.network = chain, chain.network

        with patch.context() as here:
            if public:
                here.setattr(verify.Replay, "__init__", with_chain)
            return verdict(
                lambda: verify.verify(root / folder, "localnet", {"localnet": {"corrections": [*fixes]}}, True)
            )

    return check


@pytest.mark.parametrize("public", [False, True])
def test_the_verifier_follows_the_second_line(tmp_path, monkeypatch, public):
    engine, chain, fix, _ = _corrected(tmp_path, monkeypatch)
    _, names = _names(engine)
    check = _verifier(monkeypatch, [engine], chain, NEXT + 1)
    for folder in (str(FIRST - 1), *names.values(), str(NEXT)):
        said = check(folder, fix, public=public)
        assert said["status"] == "match", (folder, said["reason"])
    for number, name in names.items():
        said = check(str(number), fix, public=public)
        assert said["status"] == "mismatch" and name in said["reason"] and fix["reason"] in said["reason"]
    assert check(names[FIRST], public=public)["status"] == check(str(NEXT), public=public)["status"] == "mismatch"
    said = check(names[FIRST], fix | {"corrects": "ab" * 32}, public=public)
    assert said["status"] == "mismatch" and "another round" in said["reason"]
    said = check(names[FIRST], fix | {"entries": []}, public=public)
    assert said["status"] == "mismatch" and "has to be void" in said["reason"]
    # What another correction names does not count for this one.
    other = fix | {"entries": [f"{MINER2_KP.ss58_address}:1"]}
    earlier = fix | {"round": -2, "from_round": -1}
    said = check(names[FIRST], earlier, other, public=public)
    assert said["status"] == "mismatch" and "names no" in said["reason"]


def test_a_stranger_checks_a_correction_from_the_public_tree_alone(tmp_path, monkeypatch):
    engine, chain, _ = _history(tmp_path / "engine", monkeypatch, _refused)
    cfg, out = engine.cfg, tmp_path / "public"
    source, tree = cfg.rounds_dir / "localnet", out / "localnet"
    net = cfg.network | {"validators": [{"hotkey": VAL1_KP.ss58_address}]}
    starts = {row["dir"].name: row["dir"] for row in cfg.start_bundles.values()}

    def hand_on(*fixes):
        now, bundles = net | {"corrections": [*fixes]}, cfg.public_mirror / "bundles"
        places = (cfg.rounds_dir, cfg.results_dir, out, starts, bundles)
        return publish("localnet", now, *places, chain, cfg.versions)

    hand_on()
    before = {path: path.read_bytes() for path in tree.rglob("*") if path.is_file()}
    better = out / "materials" / _row(engine)["manifest"]
    assert not better.exists()  # refused by our mistake, so nobody could have it
    fix = _fix(engine)
    cfg.network["corrections"] = [fix]
    correct(engine, fix)
    for number in range(FIRST, NEXT):
        engine.run(number)
    old.play(engine, chain, [NEXT])
    with pytest.raises(Refused, match="networks.toml names no correction for"):
        hand_on()
    with pytest.raises(Refused, match=f"corrects another round {FIRST} than"):
        hand_on(fix | {"corrects": "ab" * 32})
    assert not list(tree.glob("*-*")) and not (tree / str(NEXT)).exists()
    assert hand_on(fix) == [*range(FIRST, NEXT + 1)] and hand_on(fix) == []

    _, names = _names(engine)
    assert {path.name for path in tree.glob("*-*")} == set(names.values())
    context = tree / "context.json"
    assert {path: path.read_bytes() for path in before if path != context} == {
        path: raw for path, raw in before.items() if path != context
    }
    assert better.is_dir() and not (tree / "results").exists()
    _sign_again(source, names[NEXT - 1], lambda head: head.update(corrects="ab" * 32), None, peer=False)
    with pytest.raises(Refused, match="holds another round"):
        hand_on(fix)
    stray = source / f"{FIRST}-{'ab' * 4}"
    shutil.copytree(tree / names[FIRST], stray)
    with pytest.raises(Refused, match=stray.name):
        hand_on(fix)
    assert not (tree / stray.name).exists()
    shutil.move(tmp_path / "engine", tmp_path / "gone")  # the tree is all that a stranger has
    check = _verifier(monkeypatch, [engine], chain, NEXT + 1, tree)
    monkeypatch.setattr(verify, "_source_clock", lambda *_: None)  # of a trial on a local chain, which is not public

    def charged(rows, _, materials, *more):
        admitted = {row["manifest"] for row in rows if row["state"] == "admitted"}
        assert {local(materials / manifest, None, old.P)[1] for manifest in admitted} == admitted

    monkeypatch.setattr(verify, "_check_charges", charged)
    for folder in (*names.values(), str(NEXT)):
        said = check(folder, fix, public=True)
        assert said["status"] == "match", (folder, said["reason"])
    assert names[FIRST] in check(str(FIRST), fix, public=True)["reason"]
    assert [r.folder.name for r in pages.standing(pages.read(out, "localnet", {}))][FIRST:] == [
        *names.values(),
        str(NEXT),
    ]


def test_another_validator_works_out_the_same_line(tmp_path, monkeypatch):
    two = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    monkeypatch.setattr(rounds, "_network", lambda first=2000, make=rounds._network: make(first) | {"validators": two})
    maker, chain, ran = _history(tmp_path, monkeypatch, _refused)
    late = rounds._build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=maker.peers, name="late")[0]
    rounds._use_rules(late, old.P)
    late.cfg.reviewed, late.codec_checker, late.job_runner = maker.cfg.reviewed, maker.codec_checker, maker.job_runner
    for number in range(NEXT):
        assert late.catch_up(number) == "published"
        _weigh(late, chain, number)
    fix = _fix(maker)
    chain.network["corrections"] = [fix]
    asked = []

    def fetched(domains, manifest, hotkey, base, folder, p):
        asked.append((hotkey, base))
        if not (folder / manifest).exists():
            shutil.copytree(maker.cfg.private_bundles / manifest, folder / manifest)

    monkeypatch.setattr(corrections, "fetch_bundle", fetched)
    for engine in (maker, late):
        ran.clear()
        correct(engine, fix)
        assert {run[0] for run in ran} == {_pack(maker)}  # also where no job ran before
        for number in range(FIRST, NEXT):
            assert engine.run(number) == "weighed"
    assert asked == [(MINER1_KP.ss58_address, "https://better.example.org/b")] * 2
    old.play(maker, chain, [NEXT])
    assert late.catch_up(NEXT) == "published"
    shutil.copytree(late.cfg.rounds_dir / "localnet", maker.cfg.rounds_dir / "localnet/peer")
    _, names = _names(maker)
    check = _verifier(monkeypatch, [maker, late], chain, NEXT + 1)
    for folder in (names[FIRST], names[NEXT - 1], str(NEXT)):
        said = check(folder, fix, public=True)
        assert said["status"] == "match", (folder, said["reason"])
    root = maker.cfg.rounds_dir / "localnet"
    for reading in (root / names[NEXT - 1] / "chain.json", root / "peer" / _names(late)[1][NEXT - 1] / "chain.json"):
        honest = reading.read_bytes()
        reading.write_bytes(dump("chain", [row | {"block": row["block"] + 1} for row in json.loads(honest)]))
        said = check(names[NEXT - 1], fix, public=True)
        assert said["status"] == "mismatch" and "another reading" in said["reason"]
        reading.write_bytes(honest)
    signed = root / "peer" / _names(late)[1][FIRST]
    head = json.loads((signed / "round.json").read_bytes())
    raw = dump("round", head | {"corrects": "ab" * 32})
    (signed / "round.json").write_bytes(raw)
    (signed / "round.sig").write_text(VAL2_KP.sign(bytes.fromhex(digest("round", raw))).hex())
    assert check(names[FIRST], fix, public=True)["status"] == "mismatch"


def test_without_entries_the_first_round_becomes_void(tmp_path, monkeypatch):
    engine, chain, fix, told = _corrected(tmp_path, monkeypatch, _failed, entries=[])
    root, names = _names(engine)
    head = json.loads((root / names[FIRST] / "round.json").read_bytes())
    assert (head["state"], head["corrects"]) == ("void", fix["corrects"]) and told[FIRST]["results"]
    check = _verifier(monkeypatch, [engine], chain, NEXT + 1)
    for folder in (*names.values(), str(NEXT)):
        for public in (False, True):
            said = check(folder, fix, public=public)
            assert said["status"] == "match", (folder, said["reason"])
    said = check(names[FIRST], _fix(engine) | {"corrects": fix["corrects"]}, public=public)
    assert said["status"] == "mismatch" and "may not be void" in said["reason"]


def test_a_void_round_hands_on_the_entries_that_only_its_list_holds(tmp_path, monkeypatch):
    """An entry that has ended stands in one more list. If that round becomes void, the next one has to list it."""

    def broken(patch, engine):
        honest = engine.job_runner

        def run(runner, modules, *more, **options):
            pack, unpack = honest(runner, modules, *more, **options)
            if modules["pack.wasm"].sha256 == _pack(engine):
                pack |= {"code": "X_TRAP", "output": None}
            return pack, unpack

        patch.setattr(engine, "job_runner", run)

    engine, *_ = _history(tmp_path, monkeypatch, broken)
    wrong, entry = FIRST + 1, _fix(engine)["entries"][0]
    listed = [entry in {row["entry"] for row in _files(engine, number)["bundles"]} for number in (wrong, wrong + 1)]
    assert listed == [True, False]
    fix = _fix(engine, round=wrong, entries=[], corrects=engine.store.get_round(wrong)["round_hash"])
    engine.cfg.network["corrections"] = [fix]
    correct(engine, fix)
    assert entry in {row["entry"] for row in _files(engine, wrong + 1)["bundles"]}
    assert engine.store.tasks_for_round(wrong) == []


def _other_tasks(files):
    files["tasks"][0]["project"] += "x"


@pytest.mark.parametrize(
    ("name", "change", "why"),
    [
        ("tasks", _other_tasks, "another tasks.json"),
        (None, lambda head: head.update(selection_hash="ab" * 32), "other blocks"),
        (None, lambda head: head.update(corrects="ab" * 32), "does not name the round"),
    ],
)
def test_a_correction_that_changes_more_than_it_may_is_refused(tmp_path, monkeypatch, name, change, why):
    engine, chain, fix, _ = _corrected(tmp_path, monkeypatch)
    root, names = _names(engine)
    check = _verifier(monkeypatch, [engine], chain, NEXT + 1)
    _sign_again(root, names[FIRST], change, name, peer=False)
    said = check(names[FIRST], fix)
    assert said["status"] == "mismatch" and why in said["reason"], said["reason"]


def _spoiled(engine, number, name, change):
    """A file of a round as it was signed first, with a fault that its validator signs as well."""
    folder = engine.cfg.rounds_dir / "localnet" / str(number)
    rows = json.loads(engine._get_round_doc(number, name))
    change(rows)
    (folder / f"{name}.json").write_bytes(dump(name, rows))
    engine._freeze(number, engine.store.get_round(number)["state"], {name: dump(name, rows)})


@pytest.mark.parametrize("public", [False, True])
def test_a_correction_does_not_hide_that_we_paid_something_else(tmp_path, monkeypatch, public):
    engine, chain, _ = _history(tmp_path, monkeypatch, _refused)

    def swap(rows):
        for row in rows:
            row["planned"] = row["returned"] = 65_535 - row["planned"]

    _spoiled(engine, NEXT - 1, "chain", swap)
    fix = _fix(engine)
    engine.cfg.network["corrections"] = [fix]
    correct(engine, fix)
    for number in range(FIRST, NEXT):
        engine.run(number)
    old.play(engine, chain, [NEXT])
    said = _verifier(monkeypatch, [engine], chain, NEXT + 1)(_names(engine)[1][NEXT - 1], fix, public=public)
    assert said["status"] == ("mismatch" if public else "not checked"), said["reason"]


@pytest.mark.parametrize("left_out", [False, True])
def test_a_correction_leaves_no_preference_out(tmp_path, monkeypatch, left_out):
    make = old.engine

    def with_remark(folder, patch):
        made = make(folder, patch)
        net, p = made[0].cfg.network, made[0].cfg.p
        for number, domain in ((FIRST - 1, "android"), (FIRST, "native")):
            block = cutoff_block(number, net["first_cutoff"], p) - 5
            made[2].remarks_by_block[block] = [(MINER2_KP.ss58_address, write(net, p, block, {domain: 1_000_000}))]
        return made

    monkeypatch.setattr(old, "engine", with_remark)
    engine, chain, _ = _history(tmp_path, monkeypatch, _refused)
    fix = _fix(engine)
    engine.cfg.network["corrections"] = [fix]
    with monkeypatch.context() as patch:
        if left_out:
            patch.setattr(engine, "_round_preferences", lambda _: [])
        correct(engine, fix)
    for number in range(FIRST, NEXT):
        engine.run(number)
    assert json.loads(engine._get_round_doc(FIRST - 1, "preferences"))
    said = _verifier(monkeypatch, [engine], chain, NEXT)(_names(engine)[1][FIRST], fix)
    if left_out:
        assert said["status"] == "mismatch" and "preferences" in said["reason"]
    else:
        assert said["status"] == "match", said["reason"]


def test_the_engine_does_not_go_on_from_a_round_that_was_wrong(tmp_path, monkeypatch):
    engine, chain, _ = _history(tmp_path, monkeypatch, _refused)
    engine.cfg.network["corrections"] = [_fix(engine)]
    with pytest.raises(Refused, match=f"round {NEXT - 1} was wrong"):
        old.play(engine, chain, [NEXT])


def test_a_correction_comes_neither_too_early_nor_too_late(tmp_path, monkeypatch):
    engine, *_ = _history(tmp_path, monkeypatch, _refused)
    later = {"round": FIRST + 1, "corrects": engine.store.get_round(FIRST + 1)["round_hash"]}
    for change, why in (
        ({"from_round": NEXT + 1}, "has to wait"),
        ({"from_round": NEXT - 1}, "too late"),
        ({"corrects": "ab" * 32}, "another round"),
        ({"entries": ["nobody:1"]}, "no entry"),
        (later, f"was not refused in round {FIRST + 1}"),
    ):
        with pytest.raises(Refused, match=why):
            correct(engine, _fix(engine, **change))


@pytest.mark.parametrize("after", ["missed", "void"])
def test_a_plan_that_can_still_be_sent_holds_a_correction_up(tmp_path, monkeypatch, after):
    """Without a plan after it, the publisher goes on with the plan of the round before."""
    engine, *_ = _history(tmp_path, monkeypatch, _refused, unpaid=(FIRST, NEXT - 2))
    with engine.store.tx():
        engine.store.save_round(NEXT - 1, after)
    with pytest.raises(Refused, match=f"round {NEXT - 2} is published, so its correction has to wait"):
        correct(engine, _fix(engine))
    _weigh(engine, engine.chain, NEXT - 2)
    correct(engine, _fix(engine))  # the plan of round FIRST can go out no more


def test_a_correction_can_be_corrected(tmp_path, monkeypatch):
    middle = FIRST + 2
    engine, chain, _ = _history(tmp_path, monkeypatch, _refused, until=middle)
    fixes = engine.cfg.network["corrections"] = [_fix(engine, from_round=middle)]
    root = engine.cfg.rounds_dir / "localnet"
    correct(engine, fixes[0])
    assert [engine.run(number) for number in (FIRST, FIRST + 1)] == ["weighed"] * 2
    once = Path(engine.store.get_round(FIRST + 1)["round_dir"]).name
    old.play(engine, chain, [middle])
    _weigh(engine, chain, middle)
    second = next(c for c in engine.store.all_commitments() if c["hotkey"] == MINER2_KP.ss58_address)
    fixes.append(
        _fix(engine, round=FIRST + 1, from_round=middle + 1, entries=[f"{second['hotkey']}:{second['block']}"])
        | {"corrects": engine.store.get_round(FIRST + 1)["round_hash"]}
    )
    correct(engine, fixes[1])
    assert [engine.run(number) for number in (FIRST + 1, middle)] == ["weighed"] * 2
    assert corrections._waiting(engine) is None
    twice = Path(engine.store.get_round(FIRST + 1)["round_dir"]).name
    newest = Path(engine.store.get_round(middle)["round_dir"])
    assert upgrade.newest(root, engine.cfg.network) == newest != root / str(middle)
    monkeypatch.setattr(recompute, "versions", lambda _: engine.cfg.versions)
    monkeypatch.setattr(recompute, "find_runner", lambda: engine.runner)
    monkeypatch.setattr(recompute, "run_task", engine.job_runner)
    monkeypatch.setattr(verify, "check_codec", engine.codec_checker)
    seen, read_folder = [], recompute.verify_round_dir
    monkeypatch.setattr(recompute, "verify_round_dir", lambda folder: seen.append(folder) or read_folder(folder))
    said = recompute.recompute(engine.store.db_path.parent, "localnet", middle, {"localnet": engine.cfg.network})
    assert seen[0] == newest and said["jobs"] == len(_files(engine, middle)["results"])
    old.play(engine, chain, [middle + 1])
    line = [folder.name for _, folder, _ in _folders(root, {"corrections": fixes})]
    assert line[FIRST + 1 : FIRST + 5] == [f"{FIRST}-{fixes[0]['corrects'][:8]}", str(FIRST + 1), once, twice]
    read = season_input._rounds(root, middle + 1, engine.cfg.network)
    assert digest("round", dump("round", read[FIRST + 1][0])) == engine.store.get_round(FIRST + 1)["round_hash"]
    assert list(read) == list(range(middle + 2))
    check = _verifier(monkeypatch, [engine], chain, middle + 2)
    for folder in (twice, str(middle + 1)):
        said = check(folder, *fixes, public=True)
        assert said["status"] == "match", (folder, said["reason"])
    for folder in (str(FIRST + 1), once):
        assert twice in check(folder, *fixes, public=True)["reason"]
    replaced = digest("round", (root / once / "round.json").read_bytes())
    assert json.loads((root / twice / "round.json").read_bytes())["corrects"] == replaced


def test_the_same_codec_entered_again_needs_a_person_if_it_has_run(tmp_path, monkeypatch):
    engine, *_ = _history(tmp_path, monkeypatch, _refused)
    files = engine._modules(engine.cfg.private_bundles / _row(engine)["manifest"], _row(engine)["manifest"])
    engine.store.db.execute(
        "UPDATE bundle SET pack_sha256 = ?, unpack_sha256 = ? WHERE hotkey = ?",
        (files["pack.wasm"].sha256, files["unpack.wasm"].sha256, MINER2_KP.ss58_address),
    )
    with pytest.raises(Refused, match=f"B_KNOWN.*{MINER2_KP.ss58_address}"):
        correct(engine, _fix(engine))


def test_a_correction_is_tried_in_a_copy_and_then_taken_over(tmp_path, monkeypatch):
    engine, *_ = _history(tmp_path, monkeypatch, _refused)
    fix, store, path = _fix(engine), engine.store, tmp_path / "tried.db"
    before = list(store.db.iterdump())
    engine.store = copy_of(store, path)
    correct(engine, fix)
    files = {number: _files(engine, number) for number in range(FIRST, NEXT)}
    engine.store.close()
    assert list(store.db.iterdump()) == before
    engine.store = store
    take_over(store, path)
    assert {number: _files(engine, number) for number in range(FIRST, NEXT)} == files
    assert engine.run(FIRST) == "weighed"


@pytest.fixture
def command(monkeypatch):
    """`nomon correct` for the engine of a history. Its home is the folder of the history."""

    def call(engine, *more):
        store, home = engine.store, engine.store.db_path.parent
        (home / "reviewed.txt").write_text("\n".join(engine.cfg.reviewed))

        def build(args, network, copy):
            assert (args.hotkey, network) == (VAL1_KP.ss58_address, engine.cfg.network) and copy is not store
            engine.store = copy
            return engine

        monkeypatch.setattr(corrections, "_build", build)
        monkeypatch.setattr(cli.tomllib, "loads", lambda _: {"testnet": engine.cfg.network})
        places = [f"--home={home}", f"--replies={home}", f"--recorded={home}"]
        words = ["nomon", "correct", "--network=testnet", f"--hotkey={VAL1_KP.ss58_address}", *places, *more]
        monkeypatch.setattr(cli.sys, "argv", words)
        try:
            return cli.main()
        finally:
            engine.store = store

    return call


def test_the_command_shows_what_differs_before_it_writes(tmp_path, monkeypatch, command, capsys):
    engine, *_ = _history(tmp_path, monkeypatch, _refused)
    engine.cfg.network["corrections"] = [_fix(engine)]
    before = list(engine.store.db.iterdump())
    assert command(engine, "--dry-run") == 0
    shown = capsys.readouterr().out
    for name in ("bundles", "records", "weights"):
        assert f"Round {FIRST}, {name}.json:\n- " in shown or f"Round {FIRST}, {name}.json:\n+ " in shown
    assert MINER1_KP.ss58_address in shown and "Nothing was written." in shown
    assert list(engine.store.db.iterdump()) == before
    assert command(engine) == 0
    assert shown.replace("Nothing was written.\n", "") in capsys.readouterr().out
    assert [engine.store.get_round(number)["state"] for number in range(FIRST, NEXT)] == ["scored"] * (NEXT - FIRST)
    assert [engine.run(number) for number in range(FIRST, NEXT)] == ["weighed"] * (NEXT - FIRST)
    assert command(engine) == 0 and "No correction waits." in capsys.readouterr().out
    assert not list(engine.store.db_path.parent.glob("correct-*"))


def test_a_correction_can_be_tried_the_day_before_beside_the_engine(tmp_path, monkeypatch, command, capsys):
    engine, *_ = _history(tmp_path, monkeypatch, _refused, until=NEXT - 1)
    engine.cfg.network["corrections"] = [_fix(engine)]
    with corrections.alone(engine.store.db_path):
        assert command(engine, "--dry-run") == 0 and f"Round {NEXT - 2}" in capsys.readouterr().out
        assert command(engine) == 1 and "another process" in capsys.readouterr().err
    assert command(engine) == 1 and "has to wait" in capsys.readouterr().err


def test_the_publisher_signs_the_second_line_and_never_pays_for_it(tmp_path, monkeypatch):
    engine, chain, _ = _history(tmp_path, monkeypatch, _refused, unpaid=(FIRST,))
    signer, replies, cfg = engine.outbox, tmp_path / "replies", engine.cfg
    for number in range(FIRST, NEXT):  # what the publisher left for the first line
        for name in ("round.sig", "chain.json"):
            source = cfg.rounds_dir / "localnet" / str(FIRST + 1 if name == "chain.json" else number) / name
            (replies / str(number)).mkdir(parents=True, exist_ok=True)
            shutil.copy(source, replies / str(number) / name)
    engine.outbox = Replies(replies, cfg)
    cfg.network["corrections"] = [_fix(engine)]
    correct(engine, cfg.network["corrections"][0])
    database = engine.store.db_path
    for number in range(FIRST, NEXT):
        assert engine.step(number) == "scored"  # it waits, although a signature of the first line is there
        with monkeypatch.context() as patch:
            patch.setitem(cfg.network, "corrections", [])
            with pytest.raises(Refused, match="W_CHECK.*no correction"):
                serve(signer, database, cfg, replies, number)
        serve(signer, database, cfg, replies, number)
        # The weights of the first line were never read back in the first round, and those of the second are not sent.
        assert engine.run(number) == ("published" if number == FIRST else "weighed")
        assert engine.run(number) == ("published" if number == FIRST else "weighed")
        assert request(database, cfg, chain, number) is None


def test_the_passes_of_both_processes_publish_the_second_line_without_an_alarm(tmp_path, monkeypatch):
    """A pass takes the newest round first, and that one links to a round which still waits for its signature."""
    engine, *_ = _history(tmp_path, monkeypatch, _refused)
    signer, replies, cfg = engine.outbox, tmp_path / "replies", engine.cfg
    engine.outbox = Replies(replies, cfg)
    cfg.network["corrections"] = [_fix(engine)]
    correct(engine, cfg.network["corrections"][0])
    for _ in range(2 * (NEXT - FIRST)):
        assert process.tick(engine) == []
        for number in range(FIRST, NEXT):
            if engine.store.get_round(number)["state"] == "scored":
                serve(signer, engine.store.db_path, cfg, replies, number)
    assert {engine.store.get_round(number)["state"] for number in range(FIRST, NEXT)} == {"weighed"}
