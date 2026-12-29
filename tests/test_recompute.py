"""After a security fix, a validator runs the jobs of its newest round again (docs/releases.md)."""

import json

from nomon import recompute, verify
from spec.cost import unpacker_share
from spec.entries import cutoff_block, drand_round_at
from spec.formats import write_text
from tests.test_round import (
    MINER1_KP,
    TO_PUBLISHED,
    FakeFetchQueue,
    RecordedChain,
    _build_engine,
    _fake_codec_checker,
    _make_miner_bundle,
    _network,
    _rdir,
    _run_at,
    _seal_and_open,
)


def test_a_judged_round_runs_again_on_the_files_of_the_validator(tmp_path, monkeypatch, capsys):
    net, url, who = _network(), "https://m1.example.org/b", MINER1_KP.ss58_address
    first, home = net["first_cutoff"], tmp_path / "v1"
    chain = RecordedChain(net, start_block=first)
    engine, store, _ = _build_engine(tmp_path, chain)
    p, check = engine.cfg.p, _fake_codec_checker()
    last = p["sealed_rounds"]
    manifest, _ = _make_miner_bundle(tmp_path / "miner", who)
    pulse = drand_round_at(chain._time(cutoff_block(last, first, p)) + 3)
    claim = write_text("r", "n", manifest, who, url)
    chain.set_commitment(first - 1, who, _seal_and_open(chain, claim, pulse, monkeypatch))
    engine.fetch_queue = FakeFetchQueue(engine.cfg.private_bundles, {url: tmp_path / "miner"})
    engine.codec_checker = check
    engine.cfg.reviewed.add(manifest)
    for row in engine.cfg.start_bundles.values():
        row["charged_bytes"] = unpacker_share(check(None, None, None, p)["compressed"], p)
    for number in range(last + 1):
        assert _run_at(engine, chain, number, *TO_PUBLISHED) == "published"
    results = json.loads((_rdir(store, last) / "results.json").read_bytes())
    assert {row["round"] for row in results} > {last} and any(row["entry"].startswith(who) for row in results)

    def run(runner=engine.job_runner) -> tuple[int, dict]:
        monkeypatch.setattr(recompute, "run_task", runner)
        return recompute.main(), json.loads(capsys.readouterr().out)

    def other(**changed):
        def runner(*args, **options):
            pack, unpack = engine.job_runner(*args, **options)
            return pack | changed, unpack

        return runner

    monkeypatch.setattr(recompute, "find_runner", lambda: engine.runner)
    monkeypatch.setattr(verify, "check_codec", check)
    words = ["recompute", str(home), str(last), "--network", "localnet", "--without-jail"]
    monkeypatch.setattr(recompute.sys, "argv", words)
    code, said = run()
    assert (code, said["differed"], said["jobs"]) == (0, [], len(results))
    code, said = run(other(fuel="1"))
    assert code == 1 and len(said["differed"]) == len(results) and said["differed"][0][-1] == ["fuel_pack"]
    code, said = run(other(code="I_TIMEOUT", output=None))
    assert code == 2 and "I_TIMEOUT" in said["error"]
    monkeypatch.setattr(verify, "check_codec", lambda *a, **k: check(*a, **k) | {"code": "I_HOST"})
    assert run()[0] == 2
    monkeypatch.setattr(verify, "check_codec", check)
    engine.cfg.private_bundles.rename(home / "gone")
    if engine.cfg.public_mirror.exists():
        engine.cfg.public_mirror.rename(home / "gone-too")
    code, said = run()
    assert code == 2 and "no copy of the bundle" in said["error"]
