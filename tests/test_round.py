"""Tests for `nomon/round.py`: state machine on a recorded chain, crash recovery at every state."""

import contextlib
import hashlib
import json
import os
import random
import signal
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from bittensor.sp_core import Keypair

from nomon import tree as tree_tool
from nomon.chain import Block, Prepared
from nomon.engine import tick
from nomon.journal import request
from nomon.outbox import Outbox
from nomon.preferences import Log, write
from nomon.receipts import verify_round_dir
from nomon.round import (
    EXCHANGE_BLOCKS,
    HEARD_BLOCKS,
    MAX_COMMITMENTS,
    MemoryPeers,
    RoundConfig,
    RoundEngine,
    _differences,
)
from nomon.status import format_status, read_status
from nomon.store import Store
from nomon.versions import versions
from spec.codes import Refused
from spec.entries import cutoff_block
from spec.formats import DOMAINS, digest, dump, tree
from spec.params import PPM, load
from spec.params import domains as base_domains
from spec.steering import snapshot_blocks

OWNER = Keypair.create_from_uri("//Alice").ss58_address
VAL1_KP = Keypair.create_from_uri("//Bob")
VAL2_KP = Keypair.create_from_uri("//Charlie")
MINER1_KP = Keypair.create_from_uri("//Dave")
MINER2_KP = Keypair.create_from_uri("//Eve")
MINER3_KP = Keypair.create_from_uri("//Ferdie")


def _wallet(kp: Keypair) -> Any:
    return SimpleNamespace(hotkey=kp, hotkeypub=kp, coldkey=kp, coldkeypub=kp)


KEPT_BLOCKS, ARCHIVE = 300, 10**9


class RecordedChain:
    """Deterministic in-memory chain matching `nomon.chain.Chain`'s public interface.

    Like the nodes of the public networks it forgets the state of a block after an hour (research/reports/05-chain.md).
    Whoever catches up needs an archive node: `keeps` = `ARCHIVE`.
    """

    def __init__(self, network: dict[str, Any], start_block: int = 1000, start_time: int = 1_800_000_000):
        self.network = network
        self.finalized = self.began = start_block
        self.start_time = start_time
        self.hotkeys_by_block: dict[int, list[str]] = {}
        self.default_hotkeys: list[str] = [OWNER, VAL1_KP.ss58_address, VAL2_KP.ss58_address, MINER1_KP.ss58_address]
        self.commit_history: list[tuple[int, str, list[list]]] = []
        self.remarks_by_block: dict[int, list[tuple[str, str]]] = {}
        self.stakes_by_block: dict[int, dict[str, int]] = {}
        self.owners_map: dict[str, str] = {}
        self.drand_sigs: dict[int, str] = {}
        self.fail_prepare_after: int | None = None
        self.keeps = KEPT_BLOCKS
        self.engines: dict[Path, RoundEngine] = {}  # that read this chain, by their database

    def advance_to(self, block_num: int) -> None:
        self.finalized = max(self.finalized, block_num)

    def _hash(self, number: int) -> str:
        return hashlib.sha256(f"recorded-block:{number}".encode()).hexdigest()

    def _time(self, number: int) -> int:
        return self.start_time + number * self.network["block_seconds"]

    def head(self) -> Block:
        return self.block(self.finalized)

    def block(self, number: int, hash: str | None = None) -> Block:
        if number > self.finalized:
            raise Refused("I_CHAIN", f"block {number} is not final")
        h = self._hash(number)
        if hash not in (None, h):
            raise Refused("I_CHAIN", f"block {number} hash mismatch")
        found = Block(number, h, self._time(number))
        self._state(found)
        return found

    def _state(self, at: Block) -> None:
        if self.began < at.number < self.finalized - self.keeps:  # Tests do not begin before the start.
            raise Refused("I_CHAIN", f"State discarded for {at.number}. Use an archive node")

    def hotkeys(self, at: Block) -> list[str]:
        self._state(at)
        return list(self.hotkeys_by_block.get(at.number, self.default_hotkeys))

    def owner_hotkey(self, at: Block) -> str:
        self._state(at)
        return OWNER

    def commitments(self, at: Block) -> list[dict]:
        self._state(at)
        latest: dict[str, tuple[int, list[list]]] = {}
        for blk, hk, fields in self.commit_history:
            if blk <= at.number:
                latest[hk] = (blk, fields)
        return [{"hotkey": hk, "block": blk, "fields": fields} for hk, (blk, fields) in sorted(latest.items())]

    def entries(self, cutoff: Block, p: dict[str, int]) -> list[dict]:
        from spec.entries import round_of

        first = self.network["first_cutoff"]
        rows = self.commitments(self.block(cutoff.number - 1))
        return [r for r in rows if round_of(r["block"], first, p) == round_of(cutoff.number - 1, first, p)]

    def stakes(self, at: Block) -> dict[str, int]:
        self._state(at)
        return dict(self.stakes_by_block.get(at.number, {}))

    def amounts(self, at: Block, coldkeys: list[str]) -> dict[str, int]:
        s = self.stakes(at)
        return {ck: s[ck] for ck in coldkeys if s.get(ck, 0) > 0}

    def owners(self, at: Block, accounts: list[str]) -> dict[str, str]:
        self._state(at)
        return {a: self.owners_map[a] for a in accounts if a in self.owners_map}

    def has_remark(self, number: int) -> bool:
        return bool(self.remarks(Block(number, self._hash(number), self._time(number))))

    def remarks(self, at: Block) -> list[tuple[str, str]]:
        self._state(at)
        return list(self.remarks_by_block.get(at.number, []))

    def signature(self, drand_round: int) -> str | None:
        return self.drand_sigs.get(drand_round)

    def set_commitment(self, block_num: int, hotkey: str, fields: list[list]) -> None:
        self.commit_history.append((block_num, hotkey, fields))

    # --- Outbox hooks ---

    def prepare(self, hotkey: str, fields: list[list], before: int) -> Prepared | None:
        last = self.finalized + 15
        if last >= before:
            return None
        unsigned = SimpleNamespace(
            payload=f"{hotkey}:{last}:{json.dumps(fields)}".encode(), fields=fields, hotkey=hotkey
        )
        return Prepared(link=self, unsigned=unsigned, last=last)

    def send(self, prepared: Prepared, signature: bytes) -> bool:
        self.finalized += 1
        self.commit_history.append((self.finalized, prepared.unsigned.hotkey, prepared.unsigned.fields))
        return True

    def landed(self, hotkey: str, fields: list[list], last: int) -> int | None:
        for row in self.commitments(self.head()):
            if row["hotkey"] == hotkey and row["fields"] == fields:
                return row["block"]
        return None


def _make_candidates(cutoff_time: int, count: int = 24, domain: str = "native") -> list[dict]:
    srcs = (
        ("debian", "pypi", "github") if domain == "native" else ("fdroid",) if domain == "android" else ("huggingface",)
    )
    hosts = {
        "debian": "https://deb.debian.org/debian/pool/main",
        "pypi": "https://files.pythonhosted.org/packages",
        "github": "https://github.com/example/tool/releases/download",
        "fdroid": "https://f-droid.org/repo",
        "huggingface": "https://huggingface.co/example/model/resolve/main",
    }
    rows = []
    for i in range(count):
        src = srcs[i % len(srcs)]
        old_data = f"old-pkg-{domain}-{src}-{i}".encode() * 10
        new_data = f"new-pkg-{domain}-{src}-{i}".encode() * 10
        rows.append(
            {
                "domain": domain,
                "first_seen": cutoff_time + 60 + i,
                "licence": "MIT",
                "new_files": [
                    [f"{hosts[src]}/p{i}_2.pkg", len(new_data), hashlib.sha256(new_data).hexdigest(), "stated"]
                ],
                "old_files": [
                    [f"{hosts[src]}/p{i}_1.pkg", len(old_data), hashlib.sha256(old_data).hexdigest(), "stated"]
                ],
                "platform": "linux-arm64",
                "project": f"{src}:pkg{i:02d}",
                "project_since": cutoff_time - 400 * 86_400,
                "published": cutoff_time + 30 + i,
                "published_from": "inrelease:Date",
                "source": src,
                "v": 1,
                "version_new": "2.0-1",
                "version_old": "1.0-1",
            }
        )
    return rows


def _fake_trees(row: dict, block_hash: str) -> tuple[bytes, bytes]:
    """Every draw has trees of its own, or a validator that lacks those of one round would not be noticed."""
    old, new = (
        tree({"bin": f"{side}:{row['project']}:{row[f'version_{side}']}:{block_hash[:8]}".encode() * 4})
        for side in ("old", "new")
    )
    return old, new


def _restore_fake_task(candidates: list[dict], block_hash: str, task: dict, work: Path, p: dict[str, int]) -> None:
    slot = work / task["domain"] / f"{task['position']:04d}"
    slot.mkdir(parents=True)
    for side, data in zip(("old", "new"), _fake_trees(task, block_hash), strict=True):
        (slot / f"{side}.tree").write_bytes(data)


def _make_selector(candidates_data: dict[str, tuple[bytes, bytes]] | None = None):
    """Deterministic task selector producing real tree streams for tests."""
    from spec.tasks import fix, order

    tool = hashlib.sha256(Path(tree_tool.__file__).read_bytes()).hexdigest()

    def selector(candidates: list[dict], block_hash: str, cutoff_time: int, work: Path, p: dict[str, int]) -> dict:
        drawn = order(candidates, block_hash)
        outcomes: dict[tuple[str, int], tuple[str, int | None]] = {}
        prepared: dict[tuple[str, int], dict] = {}
        while (st := fix(drawn, outcomes, cutoff_time, p))["needed"] is not None:
            dom, pos = st["needed"]
            row = drawn[dom][pos]
            old_bytes, new_bytes = _fake_trees(row, block_hash)
            slot = work / dom / f"{pos:04d}"
            slot.mkdir(parents=True, exist_ok=True)
            (slot / "old.tree").write_bytes(old_bytes)
            (slot / "new.tree").write_bytes(new_bytes)
            prepared[dom, pos] = {
                "old_tree_bytes": len(old_bytes),
                "old_tree_sha256": hashlib.sha256(old_bytes).hexdigest(),
                "new_tree_bytes": len(new_bytes),
                "new_tree_sha256": hashlib.sha256(new_bytes).hexdigest(),
                "old_files": [
                    [row["old_files"][0][0], len(old_bytes), hashlib.sha256(old_bytes).hexdigest(), "computed"]
                ],
                "new_files": [
                    [row["new_files"][0][0], len(new_bytes), hashlib.sha256(new_bytes).hexdigest(), "computed"]
                ],
            }
            outcomes[dom, pos] = ("ok", len(old_bytes) + len(new_bytes))
        tasks_rows, passed_rows = [], []
        for dom in sorted(drawn):
            for idx, pos in enumerate(st["tasks"][dom]):
                row, info = drawn[dom][pos], prepared[dom, pos]
                tasks_rows.append(
                    {
                        "domain": dom,
                        "first_seen": row["first_seen"],
                        "index": idx,
                        "licence": row["licence"],
                        "links_left_out": 0,
                        "new_files": info["new_files"],
                        "new_tree_bytes": info["new_tree_bytes"],
                        "new_tree_sha256": info["new_tree_sha256"],
                        "old_files": info["old_files"],
                        "old_tree_bytes": info["old_tree_bytes"],
                        "old_tree_sha256": info["old_tree_sha256"],
                        "platform": row["platform"],
                        "position": pos,
                        "project": row["project"],
                        "published": row["published"],
                        "published_from": row["published_from"],
                        "sample_offset": None,
                        "source": row["source"],
                        "tree_tool": tool,
                        "version_new": row["version_new"],
                        "version_old": row["version_old"],
                    }
                )
            for pos, code in sorted(st["passed"][dom].items()):
                row = drawn[dom][pos]
                passed_rows.append(
                    {
                        "code": code,
                        "domain": dom,
                        "found_sha256": None,
                        "new_files": row["new_files"],
                        "old_files": row["old_files"],
                        "position": pos,
                        "project": row["project"],
                        "source": row["source"],
                        "version_new": row["version_new"],
                        "version_old": row["version_old"],
                    }
                )
        doc = {"passed": passed_rows, "tasks": tasks_rows, "v": 1}
        return {"bytes": dump("tasks", doc), "few": st["few"], "gone": [], "stumbles": [], "tasks": doc}

    return selector


def _fake_job_runner(cost_scale: dict[str, int] | None = None):
    """Deterministic runner stub returning valid pack+unpack result dicts without launching Wasmtime."""
    scales = cost_scale or {}

    def run(runner, modules, old_file, new_file, work, p, *, without_jail=False):
        for file in (old_file, new_file):
            data = file.path.read_bytes()
            assert (len(data), hashlib.sha256(data).hexdigest()) == (file.size, file.sha256)
        label = modules["pack.wasm"].sha256
        pct = scales.get(label, 100)
        patch_len = max(16, new_file.size * pct // 100)
        patch_sha = hashlib.sha256(f"{label}:{old_file.sha256}:{new_file.sha256}".encode()).hexdigest()
        pack = {
            "code": "ok",
            "compile_ms": 10,
            "compressed": None,
            "fuel": "50000",
            "machine": "test-machine",
            "memory": 65536,
            "output": {"sha256": patch_sha, "size": patch_len},
            "run_ms": 5,
            "v": 1,
            "wasmtime": "48.0.12",
        }
        unpack = {
            "code": "ok",
            "compile_ms": 5,
            "compressed": None,
            "fuel": "10000",
            "machine": "test-machine",
            "memory": 32768,
            "output": {"sha256": new_file.sha256, "size": new_file.size},
            "run_ms": 2,
            "v": 1,
            "wasmtime": "48.0.12",
        }
        return pack, unpack

    return run


def _make_start_bundles(root: Path) -> dict[str, dict[str, Any]]:
    out = {}
    for dom in DOMAINS:
        d = root / "start" / dom
        d.mkdir(parents=True, exist_ok=True)
        pack = f"start-pack-{dom}".encode()
        unpack = f"start-unpack-{dom}".encode()
        lic = b"Apache-2.0"
        (d / "pack.wasm").write_bytes(pack)
        (d / "unpack.wasm").write_bytes(unpack)
        (d / "LICENSE").write_bytes(lic)
        manifest = {
            "build": {"command": "make", "image": "docker.io/library/rust@sha256:" + "0" * 64},
            "domains": dom[0],
            "files": {
                "LICENSE": {"sha256": hashlib.sha256(lic).hexdigest(), "size": len(lic)},
                "pack.wasm": {"sha256": hashlib.sha256(pack).hexdigest(), "size": len(pack)},
                "unpack.wasm": {"sha256": hashlib.sha256(unpack).hexdigest(), "size": len(unpack)},
            },
            "hotkey": OWNER,
            "licence": "Apache-2.0",
            "name": f"start {dom}",
            "source": {"commit": "a" * 40, "url": "https://example.org/nomon"},
            "terms": 1,
            "v": 1,
        }
        mbytes = dump("manifest", manifest)
        (d / "manifest.json").write_bytes(mbytes)
        out[dom] = {"manifest": digest("manifest", mbytes), "dir": d, "charged_bytes": 100}
    return out


def _network(first_cutoff: int = 2000) -> dict[str, Any]:
    return {
        "genesis": "0x" + "aa" * 32,
        "netuid": 772,
        "first_cutoff": first_cutoff,
        "endpoints": ["ws://recorded"],
        "block_seconds": 12,
        "owner": OWNER,
        "coldkeys": [{"address": OWNER, "role": "owner"}],
        "validators": [{"hotkey": VAL1_KP.ss58_address}],
        "miners": [],
        "mirror": "https://mirror.example.org",
    }


def _build_engine(
    tmp_path: Path,
    chain: Any,
    *,
    validator_kp: Keypair = VAL1_KP,
    network: dict[str, Any] | None = None,
    peers: Any = None,
    cands_fn=None,
    job_runner=None,
    name: str = "v1",
) -> tuple[RoundEngine, Store, Outbox]:
    net = network or chain.network
    base = tmp_path / name
    store = Store(base / "engine.db")
    outbox = Outbox(base / "outbox.db", chain, _wallet(validator_kp))
    runner = SimpleNamespace(program=Path("/bin/true"), fuel="ff" * 32, target="test-machine", wasmtime="48.0.12")
    starts = _make_start_bundles(base)
    cfg = RoundConfig(
        network_name="localnet",
        network=net,
        versions=versions("localnet"),
        start_bundles=starts,
        validator_hotkey=validator_kp.ss58_address,
        rounds_dir=base / "rounds",
        results_dir=base / "results",
        private_bundles=base / "private",
        public_mirror=base / "public",
        without_jail=True,
    )
    engine = RoundEngine(
        cfg,
        store,
        chain,
        outbox,
        runner,
        source_feed=cands_fn or (lambda cutoff_t, *_: _make_candidates(cutoff_t)),
        task_selector=_make_selector(),
        peer_reader=peers or MemoryPeers(),
        job_runner=job_runner or _fake_job_runner(),
        clock=(lambda: chain._time(chain.finalized)) if isinstance(chain, RecordedChain) else time.time,
    )
    engine.task_restorer = _restore_fake_task
    if isinstance(chain, RecordedChain):
        chain.engines[store.db_path], engine.elapsed = engine, engine.clock  # jobs take blocks there
    return engine, store, outbox


def _use_rules(engine: RoundEngine, p: dict[str, int]) -> None:
    engine.cfg.versions = (replace(engine.cfg.versions[0], p=p),)


def _snapshot_dir(folder: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(folder.iterdir()) if p.is_file() and p.name != "round.sig"}


def _advance(chain: RecordedChain, number: int, target: int, *engines: RoundEngine) -> None:
    """What all engines of a chain do until this block: they keep what it forgets, and open the next round.

    With an archive node nothing has to be read in time.
    """
    if chain.keeps == ARCHIVE:
        chain.advance_to(target)
    chain.engines |= {engine.store.db_path: engine for engine in engines}
    while chain.finalized < target:
        chain.advance_to(min(target, chain.finalized + HEARD_BLOCKS))
        for engine in chain.engines.values():
            engine._read_in_time()
            if engine.store.get_round(number):
                engine.run(len(engine.store.rounds_all()))


def _drive_round(engine: RoundEngine, chain: RecordedChain, round_: int, p: dict[str, int]) -> list[str]:
    """Advance chain across round block milestones while stepping the state machine one arrow at a time."""
    cut = cutoff_block(round_, chain.network["first_cutoff"], p)
    milestones = [
        cut,
        cut + p["list_block"],
        cut + p["round_blocks"],
        cut + p["start_block"],
        cut + p["plan_block"],
        cut + p["publish_block"],
    ]
    seen: list[str] = []
    idx = 0
    for _ in range(32):
        st = engine.step(round_)
        if not seen or seen[-1] != st:
            seen.append(st)
        if st in ("published", "void", "missed", "weighed"):
            break
        if idx < len(milestones):
            if milestones[idx] == cut + p["plan_block"]:
                _observe_openings(engine, chain, round_ + 1, p)
            _advance(chain, round_, milestones[idx], engine)
            idx += 1
    return seen


def _observe_openings(engine, chain, number, p):
    # The next round opens while this one is still being judged.
    if not any(engine._opens(c) == number and c["state"] == "committed" for c in engine.store.all_commitments()):
        return
    cut = cutoff_block(number, chain.network["first_cutoff"], p)
    chain.advance_to(cut)
    engine.run(number)
    # Nothing promises a look at the very block of the deadline.
    chain.advance_to(cut + p["open_blocks"] + 7)
    engine.run(number)


@pytest.mark.parametrize("fault", ["void", "no results", "no signature"])
def test_a_round_that_one_validator_signed_wrongly_is_taken_from_the_next(tmp_path, fault):
    chain, peers, maker, other = _two_validators(tmp_path, MINER1_KP.ss58_address)
    for block in (*TO_PUBLISHED, EXCHANGED):
        _run_at(maker, chain, 0, block)
        other.run(0)
    files = peers.published[VAL1_KP.ss58_address, 0]
    if fault == "no signature":
        del files["round.sig"]
    else:
        summary = json.loads(files["round.json"])
        del summary["files"]["results.json"]
        if fault == "void":
            summary |= {"state": "void", "reason": "I_LIST"}
        files["round.json"] = dump("round", summary)
        files["round.sig"] = VAL1_KP.sign(bytes.fromhex(digest("round", files["round.json"]))).hex().encode()
    chain.keeps = ARCHIVE
    late = _build_engine(tmp_path, chain, validator_kp=MINER1_KP, peers=peers, name="late")[0]
    assert late.catch_up(0) == "published"


@pytest.mark.parametrize("restart", [False, True])
def test_a_long_run_needs_no_old_state(tmp_path, restart):
    """The jobs take longer than any node keeps the state of the blocks that decide."""
    chain, _, maker, reader = _two_validators(tmp_path)
    run, runs, per_job = _fake_job_runner(), [], 24

    def slow(*args, **more):
        runs.append(1)
        if restart and len(runs) == 20:
            raise KeyboardInterrupt
        chain.advance_to(chain.finalized + per_job)
        return run(*args, **more)

    for engine in (maker, reader):
        _run_at(engine, chain, 0, 0)
    chain.advance_to(chain.finalized + reader.cfg.p["list_block"])
    maker.run(0)
    reader.job_runner = slow
    first = chain.network["first_cutoff"]
    for look in range(reader.cfg.p["list_deadline_block"], EXCHANGED + 1, 10):
        if first + look >= chain.finalized:
            chain.advance_to(first + look)
            for engine in (maker, reader):
                with contextlib.suppress(KeyboardInterrupt):
                    engine.run(0)
    assert len(runs) * per_job > KEPT_BLOCKS + HEARD_BLOCKS
    for engine in (maker, reader):
        assert engine.run(0) == "published"


def test_no_list_is_promised_without_the_files_of_its_bundles(tmp_path, monkeypatch):
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net, p, url = _network(), load("localnet"), "https://m1.example.org/b"
    first, last = net["first_cutoff"], p["sealed_rounds"]
    chain = RecordedChain(net, start_block=first)
    manifest, _ = _make_miner_bundle(tmp_path / "miner", MINER1_KP.ss58_address)
    claim = write_text("r", "n", manifest, MINER1_KP.ss58_address, url)
    pulse = drand_round_at(chain._time(cutoff_block(last, first, p)) + 3)
    chain.set_commitment(first - 1, MINER1_KP.ss58_address, _seal_and_open(chain, claim, pulse, monkeypatch))
    engine = _build_engine(tmp_path, chain)[0]
    engine.fetch_queue = FakeFetchQueue(engine.cfg.private_bundles, {url: tmp_path / "miner"})
    engine.codec_checker = _fake_codec_checker()
    engine.cfg.reviewed.add(manifest)
    for number in range(last + 1):
        assert _run_at(engine, chain, number, *TO_PUBLISHED) == "published"
    _run_at(engine, chain, last + 1, 0)
    for folder in (engine.cfg.private_bundles, engine.cfg.public_mirror, *engine.peers.bundles.values()):
        if folder.exists():
            folder.rename(folder.with_name(f"{folder.name}-gone"))
    with pytest.raises(Refused, match=manifest):
        _run_at(engine, chain, last + 1, "list_block")
    assert engine._find_validator_text(VAL1_KP.ss58_address, "l", last + 1, chain.finalized) is None
    assert request(engine.store.db_path, engine.cfg, chain, last + 1) is None, "the publisher would sign it"


def _seen_text(hotkey: str, round_: int, results_hash: str) -> list:
    from spec.formats import tagged, write_text

    return ["raw", write_text("s", round_, tagged("seen", hotkey, results_hash)).encode().hex(), None]


def _run_at(engine, chain, number, *blocks):
    """Look at a round only at these blocks, named as in the rules. Everything else goes on in between."""
    cut = cutoff_block(number, chain.network["first_cutoff"], engine.cfg.p)
    for block in blocks:
        _advance(chain, number, cut + (engine.cfg.p[block] if isinstance(block, str) else block), engine)
        state = engine.run(number)
    return state


TO_COMPARED = 0, "list_block", "round_blocks", "start_block"
EXCHANGED = load("localnet")["publish_block"] + EXCHANGE_BLOCKS  # Nobody waits for a file any more.
TO_PUBLISHED = *TO_COMPARED, "plan_block", "publish_block"


def test_full_round_walks_every_state_through_weighed(tmp_path: Path):
    net = _network(first_cutoff=2000)
    net["owner"] = MINER2_KP.ss58_address  # The owner's coldkey is not the burn recipient.
    p = load("localnet")
    chain = RecordedChain(net, start_block=cutoff_block(0, 2000, p))
    engine, store, _ = _build_engine(tmp_path, chain)

    seen = _drive_round(engine, chain, 0, p)
    assert seen == ["open", "collecting", "listed", "selected", "running", "compared", "scored", "published"]

    # Publisher writes chain.json with both mechanisms confirmed -> weighed.
    row = store.get_round(0)
    assert row is not None and row["round_dir"] is not None
    round_dir = Path(row["round_dir"])
    chain_rows = [
        {"block": 3200, "hotkey": OWNER, "mechanism": 0, "planned": 65535, "returned": 65535, "uid": 0, "v": 1},
        {"block": 3201, "hotkey": OWNER, "mechanism": 1, "planned": 65535, "returned": 65535, "uid": 0, "v": 1},
    ]
    assert all(plan["vector"]["rows"] == [[OWNER, 1_000_000, "burned"]] for plan in store.plans_for_round(0))
    (round_dir / "chain.json").write_bytes(dump("chain", chain_rows[:1]))
    assert engine.step(0) == "published"
    for change in (
        {"mechanism": 2},
        {"uid": 1},
        {"hotkey": VAL1_KP.ss58_address},
        {"block": 2500},
        {"returned": 65534},
        {"planned": 1, "returned": 1},
    ):
        (round_dir / "chain.json").write_bytes(dump("chain", [chain_rows[0], chain_rows[1] | change]))
        with pytest.raises(Refused, match="W_CHECK"):
            engine.step(0)
    chain.hotkeys_by_block[3201] = [VAL1_KP.ss58_address, OWNER]
    chain_rows[1]["uid"] = 1  # New UID at the second mechanism's readback block.
    (round_dir / "chain.json").write_bytes(dump("chain", chain_rows))
    assert engine.step(0) == "weighed"
    row_after = store.get_round(0)
    assert row_after is not None and row_after["state"] == "weighed"
    assert (round_dir / "round.json").is_file()
    assert (round_dir / "round.sig").is_file()
    assert (round_dir / "stakes.json").is_file()  # round 0 is first round of season 0


def _stored_rounds(engine, *numbers):
    from vectors.compare import stored

    context = {
        "owner": OWNER,
        "registered": engine.chain.default_hotkeys,
        "start": {domain: info["manifest"] for domain, info in engine.cfg.start_bundles.items()},
        "team": engine.cfg.team_hotkeys,
        "validator": engine.cfg.validator_hotkey,
    }
    root = engine.cfg.rounds_dir
    (root / "inputs.json").write_text(json.dumps({f"localnet/{i}": context for i in numbers}))
    return list(stored(root))


def test_first_season_needs_real_history_and_records_each_snapshot_when_final(tmp_path):
    bad = _network(first_cutoff=475)
    premature, _, _ = _build_engine(tmp_path / "premature", RecordedChain(bad))
    with pytest.raises(Refused, match="I_CHAIN"):
        premature.step(0)

    net, p = _network(), load("localnet")
    blocks = snapshot_blocks(0, net["first_cutoff"], p)
    chain = RecordedChain(net, start_block=blocks[0] - 1)
    chain.keeps = ARCHIVE  # The looks lie further apart than an hour.
    eng, store, _ = _build_engine(tmp_path / "ready", chain)
    for i, block in enumerate(blocks):
        chain.stakes_by_block[block] = {MINER2_KP.ss58_address: i + 1}
        assert store.get_snapshot(block) is None
        chain.advance_to(block)
        assert eng.run(0) == eng.run(0) == "waiting_cutoff"
        assert store.get_snapshot(block) == {
            "block": [block, chain.block(block).hash],
            "stakes": {MINER2_KP.ss58_address: str(i + 1)},
        }
    chain.advance_to(net["first_cutoff"])
    assert _drive_round(eng, chain, 0, p)[-1] == "published"
    replay = _stored_rounds(eng, 0)
    assert len(replay) == 1 and "problem" not in replay[0]


def test_late_list_transitions_to_void_with_i_list(tmp_path: Path):
    net = _network(first_cutoff=2000)
    p = load("localnet")
    # Head already past list_deadline_block before lists are committed -> void (I_LIST).
    chain = RecordedChain(net, start_block=cutoff_block(0, 2000, p) + p["list_deadline_block"] + 10)
    engine, store, _ = _build_engine(tmp_path, chain)
    assert engine.run(0) == "void"
    row = store.get_round(0)
    assert row is not None and row["reason"] == "I_LIST" and row["round_dir"] is not None
    round_doc = json.loads((Path(row["round_dir"]) / "round.json").read_text())
    assert round_doc["state"] == "void" and round_doc["reason"] == "I_LIST"

    # A text that was sent in time but landed too late.
    chain = RecordedChain(net, start_block=2000)
    engine, store, outbox = _build_engine(tmp_path, chain, name="landed late")
    outbox.commit = lambda text, deadline: deadline + 1
    assert _run_at(engine, chain, 0, 0, "list_block", "list_deadline_block") == "void"
    row = store.get_round(0)
    assert row and row["reason"] == "I_LIST"


@pytest.mark.parametrize(("letter", "resume"), [("l", "listed"), ("t", "selected"), ("s", "compared")])
def test_recover_after_commit_without_reselecting_or_sending_again(tmp_path: Path, letter, resume):
    net = _network()
    cut, p = net["first_cutoff"], load("localnet")
    chain = RecordedChain(net, start_block=cut)
    eng, st, outbox = _build_engine(tmp_path, chain)
    commit = outbox.commit

    def crash(text, deadline):
        block = commit(text, deadline)
        if text.startswith(f"n1{letter}|"):
            chain.advance_to(deadline + 1)
            raise KeyboardInterrupt
        return block

    outbox.commit = crash
    with pytest.raises(KeyboardInterrupt):
        _drive_round(eng, chain, 0, p)
    st.close()
    outbox.db.close()
    before = list(chain.commit_history)
    restarted, store, _ = _build_engine(tmp_path, chain)
    restarted.source_feed = lambda *_: pytest.fail("already fixed feed read again")
    restarted.task_selector = lambda *_: pytest.fail("already fixed tasks selected again")
    restarted.job_runner = lambda *_a, **_kw: pytest.fail("stored result run again")
    assert restarted.step(0) == resume
    assert chain.commit_history == before
    assert store.reconstruct_round(0)["events"][-1]["detail"]["block"] == before[-1][0]


def _finish_trial(engine, chain):
    p = engine.cfg.p
    state = _drive_round(engine, chain, 0, p)[-1]
    if state != "published":
        return state
    block = chain.network["first_cutoff"] + p["publish_block"]
    chain.advance_to(block)
    chain.keeps = ARCHIVE  # Weights are read back soon. Here a whole round may lie between.
    rows = [
        {"block": block, "hotkey": OWNER, "mechanism": m, "planned": 65535, "returned": 65535, "uid": 0, "v": 1}
        for m in (0, 1)
    ]
    (_rdir(engine.store, 0) / "chain.json").write_bytes(dump("chain", rows))
    return engine.step(0)


@pytest.mark.parametrize("late", [False, True])
def test_publication_keeps_the_confirmed_link_at_first_signature(tmp_path, late):
    net, p = _network(), load("localnet")
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    engine, store, outbox = _build_engine(tmp_path, chain)
    assert _drive_round(engine, chain, 0, p)[-1] == "published"
    expected = None
    if not late:
        assert _finish_trial(engine, chain) == "weighed"
        path = _rdir(store, 0) / "chain.json"
        expected = digest("chain", path.read_bytes())
        path.write_bytes(dump("chain", []))  # A replacement is not a confirmed reading.
    sign, sent = outbox.sign, []

    def interrupt(data: bytes, kind: str = "round") -> str:
        assert kind == "round"
        sent.append((data, sign(data, kind)))
        raise KeyboardInterrupt

    outbox.sign = interrupt
    with pytest.raises(KeyboardInterrupt):
        _drive_round(engine, chain, 1, p)
    if late:
        assert _finish_trial(engine, chain) == "weighed"
    store.close()
    outbox.db.close()
    resumed, store, outbox = _build_engine(tmp_path, chain)
    assert resumed.step(1) == "published"
    folder = _rdir(store, 1)
    assert sent == [((folder / "round.json").read_bytes(), (folder / "round.sig").read_text())]
    assert json.loads(sent[0][0])["previous_chain"] == expected
    assert outbox.db.execute("SELECT COUNT(*) FROM outbox WHERE kind='sign'").fetchone()[0] == 2


def _kill_worker(folder: Path, target: str, point: str):
    """Save only the external chain's state. SIGKILL leaves the SQLite transactions and files untouched."""
    net, p = _network(), load("localnet")
    cut = net["first_cutoff"]
    chain = RecordedChain(net, start_block=cut)
    engine, store, _ = _build_engine(folder, chain)
    calls = 0

    def die():
        (folder / "external.json").write_text(json.dumps([chain.finalized, chain.commit_history]))
        os.kill(os.getpid(), signal.SIGKILL)

    step, save, run = engine.step, store.save_round, engine.job_runner

    def checkpoint(number, state, **fields):
        if state == target and point == "before_write":
            die()
        save(number, state, **fields)
        if state == target and point == "after_write":
            die()

    def advance(round_):
        state = step(round_)
        if state == target and point == "after_commit":
            die()
        return state

    def task(*args, **kwargs):
        nonlocal calls
        calls += 1
        if target == "job" and calls == int(point):
            die()
        if target == "missed":
            chain.advance_to(cut + p["publish_block"] + 1)
        return run(*args, **kwargs)

    if target == "void":
        chain.advance_to(cut + p["list_deadline_block"] + 1)
    engine.step, engine.job_runner, store.save_round = advance, task, checkpoint
    _finish_trial(engine, chain)
    raise AssertionError(f"never reached {target} {point}")


def test_killed_at_every_state_and_mid_state_produces_byte_identical_files(tmp_path: Path):
    net, p = _network(), load("localnet")
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    normal, store, _ = _build_engine(tmp_path / "base", chain)
    assert _finish_trial(normal, chain) == "weighed"
    baseline = _snapshot_dir(_rdir(store, 0))
    assert set(baseline) == {
        "round.json",
        "tasks.json",
        "results.json",
        "measured.json",
        "evidence.json",
        "records.json",
        "state.json",
        "preferences.json",
        "weights.json",
        "candidates.json",
        "bundles.json",
        "stakes.json",
        "chain.json",
    }
    void_chain = RecordedChain(net, start_block=net["first_cutoff"] + p["list_deadline_block"] + 1)
    void, void_store, _ = _build_engine(tmp_path / "void", void_chain)
    assert _finish_trial(void, void_chain) == "void"
    void_files = _snapshot_dir(_rdir(void_store, 0))

    rng = random.Random(2026)
    states = (
        "open",
        "collecting",
        "listed",
        "selected",
        "running",
        "compared",
        "scored",
        "published",
        "weighed",
        "missed",
        "void",
    )
    stops = [
        (state, point) for state in states for point in ("after_commit", rng.choice(("before_write", "after_write")))
    ]
    stops.extend(("job", str(rng.randint(1, 20))) for _ in range(5))
    child = """
import sys
from pathlib import Path
from tests.test_round import _kill_worker
_kill_worker(Path(sys.argv[1]), *sys.argv[2:])
"""
    for i, (target, point) in enumerate(stops):
        folder = tmp_path / str(i)
        result = subprocess.run([sys.executable, "-c", child, folder, target, point], check=False, timeout=60)
        assert result.returncode == -signal.SIGKILL, (target, point)
        height, commits = json.loads((folder / "external.json").read_bytes())
        resumed_chain = RecordedChain(net, start_block=height)
        resumed_chain.commit_history = commits
        engine, resumed, _ = _build_engine(folder, resumed_chain)
        signed = engine.cfg.rounds_dir / "localnet" / "0" / "round.sig"
        prior = signed.read_bytes() if signed.exists() else None
        final = _finish_trial(engine, resumed_chain)
        if target == "missed":
            assert final == "missed" and not signed.exists()
            assert not resumed.plans_for_round(0)
        else:
            assert final == ("void" if target == "void" else "weighed")
            # sr25519 signs with fresh randomness. Check each signature, and an existing one must survive exactly.
            verify_round_dir(signed.parent, validator_hotkey=VAL1_KP.ss58_address)
            if prior is not None:
                assert signed.read_bytes() == prior
            assert _snapshot_dir(signed.parent) == (void_files if final == "void" else baseline), (target, point)
        resumed.close()
    print(f"Round recovery: {len(stops)} confirmed kills, {len(states)} states")


def test_missed_round_catches_up_without_running_codecs(tmp_path: Path):
    """A validator that misses a selected file marks `missed` and catches up via spec/records.py without running codecs."""
    net = _network(first_cutoff=2000)
    net["validators"] = [{"hotkey": VAL1_KP.ss58_address}, {"hotkey": VAL2_KP.ss58_address}]
    p = load("localnet")
    cut = cutoff_block(0, 2000, p)
    peers = MemoryPeers()

    # Validator 1 runs the full round and publishes to peers.
    c = RecordedChain(net, start_block=cut)
    eng1, st1, _ = _build_engine(tmp_path / "v1", c, validator_kp=VAL1_KP, network=net, peers=peers)
    assert _drive_round(eng1, c, 0, p)[-1] == "published"
    row1 = st1.get_round(0)
    assert row1 is not None and row1["round_dir"] is not None
    v1_dir = Path(row1["round_dir"])
    peers.publish_round(VAL1_KP.ss58_address, 0, v1_dir)

    # Validator 2 cannot fetch a selected task -> enters missed, then catches up with zero codec calls.
    codec_calls = 0

    def forbid_runner(*args, **kwargs):
        nonlocal codec_calls
        codec_calls += 1
        raise AssertionError("catch-up must not run codecs")

    def missing_selector(*args, **kwargs):
        raise Refused("T_GONE", "upstream vanished")

    c.keeps = ARCHIVE
    eng2, st2, _ = _build_engine(
        tmp_path / "v2", c, validator_kp=VAL2_KP, network=net, peers=peers, job_runner=forbid_runner
    )
    eng2.task_selector = missing_selector
    assert _drive_round(eng2, c, 0, p)[-1] == "missed"
    row2_mid = st2.get_round(0)
    assert row2_mid is not None and row2_mid["state"] == "missed"
    original = peers.published[VAL1_KP.ss58_address, 0]
    peers.published[VAL1_KP.ss58_address, 0] = original | {"round.sig": b"0" * 128}
    with pytest.raises(Refused, match="F_HASH"):
        eng2.catch_up(0)
    for change in ({"netuid": 771}, {"selection_hash": "00" * 32}, {"plan_block": cut - 1}):
        raw = dump("round", json.loads(original["round.json"]) | change)
        peers.published[VAL1_KP.ss58_address, 0] = original | {
            "round.json": raw,
            "round.sig": eng1.outbox.sign(raw).encode(),
        }
        with pytest.raises(Refused, match="F_HASH"):
            eng2.catch_up(0)
        assert st2.get_round(0) == row2_mid
        assert st2.records_all() == [] and st2.plans_for_round(0) == []
    peers.published[VAL1_KP.ss58_address, 0] = original
    # Catch up from published round files -> reaches published with identical consensus files and 0 codec runs.
    assert eng2.catch_up(0) == "published"
    assert codec_calls == 0
    row2 = st2.get_round(0)
    assert row2 is not None and row2["own_judged"] == 0 and row2["round_dir"] is not None
    v2_dir = Path(row2["round_dir"])
    for fname in ("tasks.json", "results.json", "evidence.json", "records.json", "state.json", "weights.json"):
        assert (v2_dir / fname).read_bytes() == (v1_dir / fname).read_bytes()
    assert st2.tasks_for_round(0) == st1.tasks_for_round(0)
    with pytest.raises(Refused, match="I_CHAIN"):
        eng2.catch_up(0)

    # A fresh follower can recover the whole missed round from the archived lists and signed files.
    peers.lists.clear()
    c.advance_to(cut + p["publish_block"] + 1)
    restarted, empty, _ = _build_engine(
        tmp_path / "offline", c, validator_kp=VAL2_KP, network=net, peers=peers, job_runner=forbid_runner
    )
    assert restarted.catch_up(0) == "published"
    assert empty.tasks_for_round(0) == st1.tasks_for_round(0)
    assert empty.records_all() == st1.records_all()
    assert empty.plans_for_round(0) == st1.plans_for_round(0)
    assert codec_calls == 0


@pytest.mark.parametrize("fault", ["refused", "passed over", "no file", "broken file", "for ever"])
def test_a_follower_tries_again_for_the_files_while_the_round_lasts(tmp_path, fault):
    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    maker = _build_engine(tmp_path, chain, peers=peers)[0]
    reader, store, _ = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="reader")
    good, draws = reader.task_selector, []
    pause = p["start_block"] - p["round_blocks"]

    def broken(*args, **kwargs):
        draws.append(chain.finalized)
        if fault == "passed over":
            return good(*args, **kwargs) | {"bytes": b"another draw"}
        raise Refused("T_GONE", "upstream vanished")

    for block in (0, "list_block"):
        _run_at(maker, chain, 0, block)
        _run_at(reader, chain, 0, block)
    assert _run_at(maker, chain, 0, "round_blocks", "start_block") == "compared"
    tasks = peers.lists[0, "tasks"]
    if fault == "no file":
        del peers.lists[0, "tasks"]
    elif fault == "broken file":
        peers.lists[0, "tasks"] = b"[]"
    else:
        reader.task_selector = broken
    assert reader.run(0) == reader.run(0) == "listed"
    assert len(draws) == (fault not in ("no file", "broken file"))  # not a second download at once
    chain.advance_to(chain.finalized + pause)
    if fault == "for ever":
        assert _run_at(reader, chain, 0, p["publish_block"] - 1) == "listed"
        assert _run_at(reader, chain, 0, "publish_block") == "missed"
        row = store.get_round(0)
        assert row and row["reason"] == "T_GONE"
        return
    reader.task_selector, peers.lists[0, "tasks"] = good, tasks
    assert reader.run(0) == "compared"


def _stumble(count: int, *, every: bool) -> dict:
    where = f"TypeError tasks.py:{count}"
    return {"all": every, "count": count, "example": "T_FORMAT: odd", "source": "pypi", "tried": 9, "where": where}


def test_what_our_reader_did_not_understand_is_an_event_of_the_round(tmp_path):
    """One for each place, once, however often the draw is tried. From the third on, or if nothing else came, it is
    one that a person hears of."""
    net = _network()
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()

    def feed(cutoff_time, _, stumbles):
        stumbles.tried["pypi"] = 9
        stumbles.found["pypi", "KeyError tasks.py:1"] = {"all": False, "count": 9, "example": "T_FORMAT: odd"}
        return _make_candidates(cutoff_time)

    maker, first, _ = _build_engine(tmp_path, chain, peers=peers, cands_fn=feed)
    reader, second, _ = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="reader")
    good, p = reader.task_selector, reader.cfg.p
    odd = {"bytes": b"another draw", "stumbles": [_stumble(2, every=False), _stumble(3, every=False)]}
    reader.task_selector = lambda *args: good(*args) | odd
    for block in (0, "list_block"):
        _run_at(maker, chain, 0, block)
        _run_at(reader, chain, 0, block)
    _run_at(maker, chain, 0, "round_blocks", "start_block")

    def told(store):
        events = [event for event in store.reconstruct_round(0)["events"] if event["process"] == "sources"]
        return [(event["code"], event["detail"]["step"], event["detail"]["count"]) for event in events]

    for _ in range(2):
        assert reader.run(0) == "listed"
        chain.advance_to(chain.finalized + p["start_block"] - p["round_blocks"])
    assert told(first) == [("nothing_understood", "list", 9)]
    assert told(second) == [("strange", "draw", 2), ("not_understood", "draw", 3)]
    assert "T_FORMAT" in [event["code"] for event in second.reconstruct_round(0)["events"]]  # and not T_GONE


@pytest.mark.parametrize("back", [False, True])
def test_the_list_maker_draws_again_until_the_block_that_ends_the_draw(tmp_path, back):
    net = _network()
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    engine, store, _ = _build_engine(tmp_path, chain)
    good, p = engine.task_selector, engine.cfg.p

    def down(*_, **__):
        raise Refused("F_UNREACHABLE", "the whole source is down")

    engine.task_selector = down
    assert _run_at(engine, chain, 0, 0, "list_block", "round_blocks") == "listed"
    if back:
        engine.task_selector = good
        assert _run_at(engine, chain, 0, p["round_blocks"] + 2) == "listed"  # The pause is not over.
        assert _run_at(engine, chain, 0, p["round_blocks"] + 3) == "running"
        return
    assert _run_at(engine, chain, 0, "start_block") == "listed"
    assert _run_at(engine, chain, 0, p["start_block"] + 1) == "void"
    row = store.get_round(0)
    assert row and row["reason"] == "I_LIST"


@pytest.mark.parametrize("missed", [False, True])
def test_catch_up_links_to_the_last_signed_round(tmp_path, missed):
    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    chain.keeps = ARCHIVE
    peers = MemoryPeers()
    maker = _build_engine(tmp_path, chain, peers=peers)[0]
    reader = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="reader")[0]
    assert _drive_round(maker, chain, 0, p)[-1] == reader.catch_up(0) == "published"
    if missed:
        cut = cutoff_block(1, net["first_cutoff"], p)
        assert _run_at(maker, chain, 1, "list_block", "list_deadline_block") == reader.run(1) == "listed"
        chain.advance_to(cut + p["round_blocks"])
        assert maker.step(1) == reader.step(1) == "selected"
        chain.advance_to(cut + p["publish_block"] + 1)
        assert maker.run(1) == reader.run(1) == "missed"
        assert all(number != 1 for _, number in peers.published)
    number = 2 if missed else 1
    assert _drive_round(maker, chain, number, p)[-1] == "published"
    sig = peers.published[VAL1_KP.ss58_address, 0]["round.sig"]
    peers.published[VAL1_KP.ss58_address, 0]["round.sig"] = b"0" * len(sig)
    with pytest.raises(Refused, match="F_HASH"):
        reader.catch_up(number)
    peers.published[VAL1_KP.ss58_address, 0]["round.sig"] = sig
    if missed:
        with pytest.raises(Refused, match="I_CHAIN"):
            reader.catch_up(number, archive_checked=False)
    assert reader.catch_up(number) == "published"
    replay = _stored_rounds(maker, 0, number)
    assert len(replay) == 2 and not any("problem" in row for row in replay)
    if missed:
        signature = _rdir(maker.store, 0) / "round.sig"
        signature.write_bytes(b"0" * len(sig))
        assert "problem" in _stored_rounds(maker, 0, number)[-1]
        signature.write_bytes(sig)
        for change in (
            {"own_judged": 1},
            {"archive_checked": 0},
            {"cutoff_hash": "00" * 32},
            {"cutoff_block": cut + 1},
        ):
            with maker.store.tx():
                maker.store.save_round(1, "missed", **change)
            assert "problem" in _stored_rounds(maker, 0, number)[-1]
            with maker.store.tx():
                maker.store.save_round(
                    1, "missed", cutoff_block=cut, cutoff_hash=chain.block(cut).hash, archive_checked=1, own_judged=0
                )


def test_no_round_is_judged_or_signed_before_the_earlier_ones_are_over(tmp_path):
    net = _network()
    engine, store, _ = _build_engine(tmp_path, RecordedChain(net, start_block=net["first_cutoff"]))
    assert _run_at(engine, engine.chain, 0, *TO_COMPARED) == "compared"
    assert _run_at(engine, engine.chain, 1, *TO_PUBLISHED) == "collecting"
    assert engine.run(0) == "published"
    # Its lists needed the entries that round 0 left, and their time is over.
    assert engine.run(1) == "void"
    first = store.get_round(0)
    assert first
    assert json.loads((_rdir(store, 1) / "round.json").read_bytes())["previous"] == first["round_hash"]
    assert _run_at(engine, engine.chain, 2, *TO_PUBLISHED) == "published"
    assert [row["round"] for row in store.records_all()] == sorted(row["round"] for row in store.records_all())


@pytest.mark.parametrize("seen", [False, True])
def test_a_missed_round_blocks_the_next_one_until_it_is_caught_up(tmp_path, seen):
    net = _network()
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps = ARCHIVE
    maker = _build_engine(tmp_path, chain, peers=peers)[0]
    reader, store, _ = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="reader")
    assert _run_at(maker, chain, 0, *TO_COMPARED) == "compared"
    if seen:
        assert reader.run(0) == "compared"
        with store.tx():
            store.save_round(0, "missed", reason="I_CHAIN")
    assert _run_at(maker, chain, 0, "publish_block", EXCHANGED) == "published"
    files = peers.published.pop((maker.cfg.validator_hotkey, 0))
    for block in TO_COMPARED:
        _run_at(maker, chain, 1, block)
        assert reader.run(1) == ("open" if block == 0 and not seen else "collecting")
    # Nobody serves the round, so it waits, and tells a person once.
    (event,) = [e for e in store.reconstruct_round(0)["events"] if e["code"] == "catch_up_failed"]
    assert "F_UNREACHABLE" in event["detail"]["why"]
    peers.published[maker.cfg.validator_hotkey, 0] = files
    assert reader.run(1) == "compared"


def test_the_list_maker_catches_up_a_round_from_another_validator(tmp_path):
    net = _network()
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps = ARCHIVE
    maker, made, _ = _build_engine(tmp_path, chain, peers=peers)
    reader, store, _ = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="reader")
    assert _run_at(maker, chain, 0, 0, "list_block") == "listed"
    chain.advance_to(net["first_cutoff"] + maker.cfg.p["round_blocks"])
    assert maker.step(0) == "selected"  # and here it stops until all is over
    assert _run_at(reader, chain, 0, "round_blocks", "start_block") == "compared"
    assert _run_at(reader, chain, 0, "publish_block") == "published"
    assert maker.run(0) == "missed"
    maker.job_runner = lambda *_, **__: pytest.fail("catching up runs no codec")
    assert _run_at(maker, chain, 1, 0, "list_block") == "listed"
    row = made.get_round(0)
    assert row and row["state"] == "published" and row["own_judged"] == 0
    maker.job_runner = reader.job_runner
    reader.run(1)
    for block in TO_PUBLISHED[2:]:
        _run_at(maker, chain, 1, block)
        reader.run(1)
    assert maker.run(1) == reader.run(1) == "published"
    for number in (0, 1):
        one, two = (json.loads((_rdir(st, number) / "round.json").read_bytes()) for st in (made, store))
        assert one["files"] == two["files"]
    assert made.records_all() == store.records_all()


def test_a_result_text_without_its_results_is_no_source(tmp_path):
    net = _network()
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps = ARCHIVE
    maker = _build_engine(tmp_path, chain, peers=peers)[0]
    assert _run_at(maker, chain, 0, *TO_PUBLISHED) == "published"
    late = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="late")[0]
    end = net["first_cutoff"] + maker.cfg.p["publish_block"]
    chain.set_commitment(end, VAL1_KP.ss58_address, [_seen_text(VAL1_KP.ss58_address, 0, "42" * 32)])
    with pytest.raises(Refused, match="F_HASH"):
        late.catch_up(0)
    row = late.store.get_round(0)
    assert row and row["state"] == "missed"


@pytest.mark.parametrize("maker_signed", [True, False])
def test_false_results_are_not_caught_up(tmp_path, maker_signed):
    net, late_kp = _network(), MINER1_KP
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP, late_kp)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps = ARCHIVE
    good = _fake_job_runner()

    def wrong(*args, **kwargs):
        pack, unpack = good(*args, **kwargs)
        return pack | {"output": pack["output"] | {"size": pack["output"]["size"] + 7}}, unpack

    maker, made, _ = _build_engine(tmp_path, chain, peers=peers)
    false = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="false", job_runner=wrong)[0]
    late, store, _ = _build_engine(tmp_path, chain, validator_kp=late_kp, peers=peers, name="late")
    if not maker_signed:  # Two others had a result in time, and they differ.
        net["validators"].append({"hotkey": OWNER})
        chain.default_hotkeys = sorted({*chain.default_hotkeys, OWNER})
    for engine in (maker, false):
        engine._compare_peers = lambda *_, **__: {}  # Neither cares what the others found.
    for block in TO_PUBLISHED:
        _run_at(maker, chain, 0, block)
        false.run(0)
    if not maker_signed:
        maker_text = next(r for r in reversed(chain.commit_history) if r[1] == VAL1_KP.ss58_address)
        results = json.loads((_rdir(made, 0) / "round.json").read_bytes())["files"]["results.json"]
        chain.commit_history.remove(maker_text)
        chain.set_commitment(maker_text[0], OWNER, [_seen_text(OWNER, 0, results)])
    files = peers.published.pop((VAL1_KP.ss58_address, 0))
    # The false file answers, but whoever would have to stand for it has not signed it.
    with pytest.raises(Refused, match="F_UNREACHABLE"):
        late.catch_up(0)
    peers.published[VAL1_KP.ss58_address, 0] = files
    if maker_signed:
        assert late.catch_up(0) == "published"
        assert (_rdir(store, 0) / "results.json").read_bytes() == (_rdir(made, 0) / "results.json").read_bytes()
    else:
        with pytest.raises(Refused, match="F_HASH"):
            late.catch_up(0)


def test_a_result_text_that_was_replaced_still_counts(tmp_path):
    net = _network()
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps = ARCHIVE
    maker = _build_engine(tmp_path, chain, peers=peers)[0]
    assert _run_at(maker, chain, 0, *TO_PUBLISHED) == "published"
    for early in (9, 5):  # It had taken the text back, twice, before the last block that counts.
        chain.set_commitment(chain.finalized - early, VAL1_KP.ss58_address, [["raw", b"other".hex(), None]])
    late = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="late")[0]
    assert late.catch_up(0) == "published"
    for block in range(chain.finalized - MAX_COMMITMENTS, chain.finalized):  # Nobody searches behind so many.
        chain.set_commitment(block, VAL1_KP.ss58_address, [["raw", b"other".hex(), None]])
    late = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="later")[0]
    with pytest.raises(Refused, match="nobody can tell"):
        late.catch_up(0)


@pytest.mark.parametrize("who", ["maker", "other"])
def test_a_validator_with_two_results_is_no_source(tmp_path, who):
    net = _network()
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP, MINER1_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps = ARCHIVE
    maker = _build_engine(tmp_path, chain, peers=peers)[0]
    other = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="other")[0]
    for block in TO_PUBLISHED:
        _run_at(maker, chain, 0, block)
        other.run(0)
    assert maker.run(0) == other.run(0) == "published"
    hotkey = (maker if who == "maker" else other).cfg.validator_hotkey
    second = [_seen_text(hotkey, 0, "42" * 32)]
    chain.commit_history.append((chain.finalized - 5, hotkey, second))
    late, store, _ = _build_engine(tmp_path, chain, validator_kp=MINER1_KP, peers=peers, name="late")
    if who == "other":
        assert late.catch_up(0) == "published"
        return
    with pytest.raises(Refused, match="F_HASH"):
        late.catch_up(0)
    _run_at(maker, chain, 1, 0, "list_block", "list_deadline_block")
    for _ in range(3):
        assert late.run(1) == "collecting"
    assert [e["code"] for e in store.reconstruct_round(0)["events"]].count("catch_up_failed") == 1


@pytest.mark.parametrize("maker_signed", [True, False])
def test_another_validator_cannot_make_the_search_for_texts_long(tmp_path, monkeypatch, maker_signed):
    net = _network()
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP, MINER1_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps = ARCHIVE
    maker = _build_engine(tmp_path, chain, peers=peers)[0]
    assert _run_at(maker, chain, 0, *TO_PUBLISHED) == "published"
    end, looks, whole = chain.finalized, [], chain.commitments
    if not maker_signed:
        seen = b"n1s|".hex()
        chain.commit_history = [r for r in chain.commit_history if not any(f[1].startswith(seen) for f in r[2])]
    for block in range(end - 200, end):
        chain.commit_history.append((block, VAL2_KP.ss58_address, [["raw", b"other".hex(), None]]))
    monkeypatch.setattr(chain, "commitments", lambda at: looks.append(at.number) or whole(at))
    late = _build_engine(tmp_path, chain, validator_kp=MINER1_KP, peers=peers, name="late")[0]
    if maker_signed:
        assert late.catch_up(0) == "published"
    else:
        with pytest.raises(Refused, match="F_UNREACHABLE"):
            late.catch_up(0)
        assert late._holders(0) == {}
    assert len([block for block in looks if block <= end]) < 40


def test_only_the_old_state_of_the_list_maker_is_needed(tmp_path, monkeypatch):
    net = _network()
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP, MINER1_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps = ARCHIVE
    maker = _build_engine(tmp_path, chain, peers=peers)[0]
    assert _run_at(maker, chain, 0, *TO_PUBLISHED) == "published"
    end, whole, gone = chain.finalized, chain.commitments, []
    text = next(row[0] for row in reversed(chain.commit_history) if row[1] == VAL1_KP.ss58_address)
    chain.commit_history.append((end - 5, VAL2_KP.ss58_address, [["raw", b"other".hex(), None]]))

    def without_archive(at):
        if at.number in gone:
            raise Refused("I_CHAIN", "state discarded")
        return whole(at)

    late = _build_engine(tmp_path, chain, validator_kp=MINER1_KP, peers=peers, name="late")[0]
    monkeypatch.setattr(chain, "commitments", without_archive)
    gone.append(text - 1)
    with pytest.raises(Refused, match="I_CHAIN"):  # The list maker may have said something else before. No guess.
        late.catch_up(0)
    gone[:] = (block for block in range(text, end) if block != net["first_cutoff"] + maker.cfg.p["start_block"])
    assert late.catch_up(0) == "published"


@pytest.mark.parametrize("gone", [False, True])
def test_the_tasks_of_a_missed_round_are_there_when_an_entry_needs_them(tmp_path, monkeypatch, gone):
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    first, opens = net["first_cutoff"], p["sealed_rounds"]
    chain, peers = RecordedChain(net, start_block=first), MemoryPeers()
    chain.keeps = ARCHIVE
    hk, url, bundle = MINER1_KP.ss58_address, "https://m1.example.org/b", tmp_path / "miner"
    manifest, _ = _make_miner_bundle(bundle, hk)
    moment = chain._time(cutoff_block(opens, first, p)) + 3
    claim = write_text("r", "n", manifest, hk, url)
    chain.set_commitment(first - 1, hk, _seal_and_open(chain, claim, drand_round_at(moment), monkeypatch))
    maker, made, _ = _build_engine(tmp_path, chain, peers=peers)
    late, store, _ = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="late")
    for engine in (maker, late):
        engine.fetch_queue = FakeFetchQueue(engine.cfg.private_bundles, {url: bundle})
        engine.codec_checker = _fake_codec_checker()
        engine.cfg.reviewed.add(manifest)
    asked = []

    def dropped(candidates, block_hash, task, work, p):
        asked.append(chain.finalized)
        raise Refused("T_GONE", task["project"])

    if gone:
        late.task_restorer = dropped
    for number in range(opens + 2):
        for block in TO_PUBLISHED:
            _run_at(maker, chain, number, block)
            if number:  # It was away in the first round.
                late.run(number)
    rows = [store.get_round(number) for number in range(opens + 2)]
    # Without the tasks it cannot judge the round in which the entry starts. It goes on trying, then catches that up.
    assert [row and row["own_judged"] for row in rows] == [0, 1, 1, 0 if gone else 1, 1]
    for number in range(opens + 2):
        assert (_rdir(store, number) / "state.json").read_bytes() == (_rdir(made, number) / "state.json").read_bytes()
    events = [e for e in store.reconstruct_round(opens)["events"] if e["code"] == "T_GONE"]
    assert bool(events) == gone
    assert len(set(asked)) > 2 if gone else not asked
    # The first try comes with the catching up and not when the entry starts. By then a source may have dropped them.
    assert not gone or asked[0] < cutoff_block(opens, first, p)


@pytest.mark.parametrize(("broken", "paused"), [(False, False), (True, False), (False, True)])
def test_a_list_maker_measures_an_entry_that_it_caught_up(tmp_path, monkeypatch, broken, paused):
    """Whoever catches up a round runs no code of a miner. The next list still has to say what the entry pays."""
    from spec.entries import drand_round_at
    from spec.formats import write_text

    chain, peers, maker, other = _two_validators(tmp_path)
    p, first, opens = maker.cfg.p, chain.network["first_cutoff"], maker.cfg.p["sealed_rounds"]
    chain.keeps = ARCHIVE
    hk, url, bundle = MINER1_KP.ss58_address, "https://m1.example.org/b", tmp_path / "miner"
    manifest, _ = _make_miner_bundle(bundle, hk)
    claim = write_text("r", "n", manifest, hk, url)
    moment = drand_round_at(chain._time(cutoff_block(opens, first, p)) + 3)
    chain.set_commitment(first - 1, hk, _seal_and_open(chain, claim, moment, monkeypatch))

    def ready(engine):
        engine.fetch_queue = FakeFetchQueue(engine.cfg.private_bundles, {url: bundle})
        engine.codec_checker = _fake_codec_checker()
        engine.cfg.reviewed.add(manifest)

    ready(maker)
    ready(other)
    for number in range(opens + 1):
        for block in TO_PUBLISHED:
            for engine in (maker, other):
                _run_at(engine, chain, number, block)
    del chain.engines[maker.store.db_path]  # The database of the list maker is lost.
    ready(again := _build_engine(tmp_path, chain, peers=peers, name="again")[0])
    for number in range(opens + 1):
        assert again.catch_up(number) == "published"
    [entry] = again.store.all_commitments()
    assert (entry["state"], entry["charged_bytes"]) == ("admitted", None)
    if broken:
        monkeypatch.setattr(again, "_check_bundle", lambda *_: {"code": "I_HOST"})
    if paused:
        row = {"network": "localnet", "domains": ["native"], "from_block": 1, "until_block": 10**6, "reason": "a hole"}
        again.cfg.pauses = lambda: [row]
    _run_at(again, chain, opens + 1, 0, "list_block")
    if paused:  # The list says that the entry waits: a follower refuses an admitted one without its charge.
        [row] = json.loads(again._get_round_doc(opens + 1, "bundles"))
        assert (row["state"], row["charged_bytes"]) == ("fetched", None)
        return
    [entry] = again.store.all_commitments()
    assert (entry["charged_bytes"] is None) == broken
    assert again.store.rounds_all()[opens + 1]["state"] == ("collecting" if broken else "listed")


def test_that_nobody_has_a_round_is_read_once(tmp_path, monkeypatch):
    net = _network()
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    engine = _build_engine(tmp_path, chain)[0]
    p = engine.cfg.p
    assert _run_at(engine, chain, 0, 0, "list_block") == "listed"
    chain.advance_to(net["first_cutoff"] + p["round_blocks"])
    assert engine.step(0) == "selected"
    assert _run_at(engine, chain, 1, 0) == "collecting"
    assert _run_at(engine, chain, 0, p["publish_block"] + 1) == "missed"
    whole = chain.commitments

    def without_archive(at):
        if chain.finalized - at.number > 300:
            raise Refused("I_CHAIN", "state discarded")
        return whole(at)

    monkeypatch.setattr(chain, "commitments", without_archive)
    chain.advance_to(cutoff_block(1, net["first_cutoff"], p) + p["list_block"])
    assert _run_at(engine, chain, 1, *TO_PUBLISHED[1:]) == "published"


def test_a_cutoff_waits_for_the_one_before_it(tmp_path):
    """A validator that was away meets the second entry of a hotkey, and the second message of a staker, first."""
    from nomon.preferences import write
    from spec.entries import drand_round_at

    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    first, second = (cutoff_block(number, net["first_cutoff"], p) for number in (0, 1))
    chain, peers = RecordedChain(net, start_block=first), MemoryPeers()
    chain.keeps = ARCHIVE
    for number, block in enumerate((first - 3, second - 3)):
        opens = drand_round_at(chain._time(cutoff_block(number + p["sealed_rounds"], net["first_cutoff"], p) + 1))
        chain.set_commitment(block, MINER1_KP.ss58_address, [["sealed", "ab" * 40, opens]])
        chain.remarks_by_block[block] = [(MINER2_KP.ss58_address, write(net, p, block, {"native": 1_000_000}))]
    maker, made, _ = _build_engine(tmp_path, chain, peers=peers)
    reader, store, _ = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="reader")
    assert _run_at(maker, chain, 0, *TO_COMPARED) == "compared"
    assert _run_at(maker, chain, 1, 0) == "collecting"
    assert reader.run(1) == "open"
    assert _run_at(maker, chain, 0, "plan_block", "publish_block") == "published"
    assert reader.catch_up(0) == "published"
    for block in TO_COMPARED:
        _run_at(maker, chain, 1, block)
        reader.run(1)
    assert maker.run(1) == reader.run(1) == "compared"
    assert [row["reason"] for row in store.all_commitments()] == [None, "C_SECOND"]
    assert store.all_commitments() == made.all_commitments()
    assert store.preferences_all() == made.preferences_all()


@pytest.mark.parametrize("listed", [False, True])
def test_catch_up_reconstructs_a_void_round_at_the_deadline(tmp_path, listed):
    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    cut = net["first_cutoff"]
    chain = RecordedChain(net, start_block=cut)
    chain.keeps = ARCHIVE
    maker, _, _ = _build_engine(tmp_path / "maker", chain)
    if listed:
        chain.advance_to(cut + p["list_block"])
        assert maker.run(0) == "listed"
    chain.advance_to(cut + p["publish_block"] + 1)
    assert maker.run(0) == "void"
    # Only the finalized chain is available to this follower.
    follower, store, _ = _build_engine(tmp_path / "follower", chain, validator_kp=VAL2_KP)
    assert follower.catch_up(0) == "void"
    row = store.get_round(0)
    assert row is not None and row["own_judged"] == 0
    checked = verify_round_dir(_rdir(store, 0), validator_hotkey=VAL2_KP.ss58_address)
    assert checked["round"]["reason"] == "I_LIST" and checked["files"] == {}
    assert not store.records_all() and not store.jobs_for_round(0)


# --- Lists, follower agreement, refusals, and peer result exchange ---


def test_second_validator_with_different_feed_reaches_same_round_from_lists(tmp_path: Path):
    """Validator 2 has a completely different local feed, yet gets byte-identical round files from validator 1's lists."""
    net = _network(first_cutoff=2000)
    net["validators"] = [{"hotkey": VAL1_KP.ss58_address}, {"hotkey": VAL2_KP.ss58_address}]
    p = load("localnet")
    cut = cutoff_block(0, 2000, p)
    chain = RecordedChain(net, start_block=cut)
    peers = MemoryPeers()

    # Track exact order: own n1s must be on chain BEFORE peer get_results is ever called.
    peer_reads_seen_on_chain: list[tuple[str, bool]] = []
    orig_get_results = peers.get_results

    def spying_get_results(hotkey: str, round_: int, seen_hash: str) -> bytes | None:
        on_chain = {
            r["hotkey"]
            for r in chain.commitments(chain.head())
            if any(k == "raw" and bytes.fromhex(d).decode().startswith("n1s|0|") for k, d, _ in r["fields"])
        }
        peer_reads_seen_on_chain.append((hotkey, VAL1_KP.ss58_address in on_chain and VAL2_KP.ss58_address in on_chain))
        return orig_get_results(hotkey, round_, seen_hash)

    peers.get_results = spying_get_results  # type: ignore[method-assign]

    eng1, st1, _ = _build_engine(
        tmp_path / "v1",
        chain,
        validator_kp=VAL1_KP,
        network=net,
        peers=peers,
        cands_fn=lambda ct, *_: _make_candidates(ct, count=24),
    )
    # Validator 2 has a completely different local feed (empty / other versions).
    eng2, st2, _ = _build_engine(
        tmp_path / "v2",
        chain,
        validator_kp=VAL2_KP,
        network=net,
        peers=peers,
        cands_fn=lambda *_: [],
    )

    milestones = [
        cut,
        cut + p["list_block"],
        cut + p["round_blocks"],
        cut + p["start_block"],
        cut + p["plan_block"],
        cut + p["publish_block"],
    ]
    for target in milestones:
        chain.advance_to(target)
        for _ in range(4):
            eng1.step(0)
            eng2.step(0)

    row1, row2 = st1.get_round(0), st2.get_round(0)
    assert row1 is not None and row1["state"] == "published" and row1["round_dir"] is not None
    assert row2 is not None and row2["state"] == "published" and row2["round_dir"] is not None
    assert peer_reads_seen_on_chain and all(ok for _, ok in peer_reads_seen_on_chain)

    # Lists were committed strictly before list_deadline_block and before selection block.
    ev1 = {e["code"]: e["detail"] for e in st1.reconstruct_round(0)["events"]}
    assert ev1["lists_committed"]["block"] <= cut + p["list_deadline_block"] < cut + p["round_blocks"]

    dir1, dir2 = Path(row1["round_dir"]), Path(row2["round_dir"])
    for fname in (
        "candidates.json",
        "bundles.json",
        "tasks.json",
        "results.json",
        "evidence.json",
        "records.json",
        "state.json",
        "weights.json",
        "preferences.json",
        "stakes.json",
    ):
        assert (dir1 / fname).read_bytes() == (dir2 / fname).read_bytes(), f"validators differed on {fname}"


def test_list_refusals_missing_commitment_wrong_hash_and_late_list(tmp_path: Path):
    """Missing on-chain commitment, wrong list hash, and late list are refused with their reason codes."""
    from nomon.chain import seal
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net = _network(first_cutoff=2000)
    net["validators"] = [{"hotkey": VAL1_KP.ss58_address}, {"hotkey": VAL2_KP.ss58_address}]
    p = load("localnet")
    cut = cutoff_block(0, 2000, p)

    # 1) Wrong hash on candidates.json -> F_HASH.
    c1 = RecordedChain(net, start_block=cut)
    c1.keeps = ARCHIVE
    peers1 = MemoryPeers()
    eng_maker, _, _ = _build_engine(tmp_path / "m1", c1, validator_kp=VAL1_KP, network=net, peers=peers1)
    eng_fol, _, _ = _build_engine(tmp_path / "f1", c1, validator_kp=VAL2_KP, network=net, peers=peers1)
    eng_maker.step(0)
    eng_maker.step(0)
    eng_fol.step(0)
    eng_fol.step(0)
    c1.advance_to(cut + p["list_block"])
    assert eng_maker.step(0) == "listed"
    peers1.lists[0, "candidates"] = b"[]"  # tamper after on-chain n1l commit
    c1.advance_to(cut + p["list_deadline_block"])
    with pytest.raises(Refused, match="F_HASH"):
        eng_fol.step(0)

    # 2) On-chain commitment missing from bundles.json -> C_MISMATCH.
    c2 = RecordedChain(net, start_block=cut)
    c2.keeps = ARCHIVE
    peers2 = MemoryPeers()
    opens_r = drand_round_at(
        c2.block(cut).time
        + (p["sealed_rounds"] * p["round_blocks"] + p["reveal_reserve_blocks"]) * net["block_seconds"]
    )
    claim = write_text("r", "n", "12" * 32, MINER1_KP.ss58_address, "https://miner.example.org/b")
    c2.set_commitment(cut - 2, MINER1_KP.ss58_address, [["sealed", seal(claim.encode(), opens_r), opens_r]])
    eng_fol2, st2, _ = _build_engine(tmp_path / "f2", c2, validator_kp=VAL2_KP, network=net, peers=peers2)
    eng_fol2.step(0)
    eng_fol2.step(0)
    c2.advance_to(cut + p["list_deadline_block"])
    empty_cands = dump("candidates", [])
    empty_bundles = dump("bundles", [])  # omits MINER1's on-chain commitment!
    peers2.put_list(0, "candidates", empty_cands)
    peers2.put_list(0, "bundles", empty_bundles)
    n1l = write_text("l", 0, digest("candidates", empty_cands), digest("bundles", empty_bundles))
    c2.set_commitment(cut + p["list_block"], VAL1_KP.ss58_address, [["raw", n1l.encode().hex(), None]])
    with pytest.raises(Refused, match="C_MISMATCH"):
        eng_fol2.step(0)
    st2.save_round(0, "collecting", state_blob=None)  # Now the chain says something else.
    peers2.put_list(0, "bundles", b"no json")
    n1l = write_text("l", 0, digest("candidates", empty_cands), digest("bundles", b"no json"))
    c2.set_commitment(cut + p["list_block"], VAL1_KP.ss58_address, [["raw", n1l.encode().hex(), None]])
    with pytest.raises(Refused, match="F_HASH: bundles.json of the list maker"):
        eng_fol2.step(0)
    n1l = write_text("l", 0, digest("candidates", empty_cands), digest("bundles", empty_bundles))

    original = eng_fol2._build_bundles_list(0)
    assert len(original) == 1
    for mutation in (
        {"block_hash": "ff" * 32},
        {"manifest": "aa" * 32},
        {"rules": "00" * 32},
        {"state": "admitted"},
        {"team": 1},
    ):
        with pytest.raises(Refused, match="C_MISMATCH"):
            eng_fol2._verify_bundles_cover_chain(0, [original[0] | mutation])
    with pytest.raises(Refused, match="C_MISMATCH"):
        eng_fol2._verify_bundles_cover_chain(0, [*original, original[0] | {"entry": f"{OWNER}:1"}])

    # 3) Late list committed AFTER list_deadline_block -> void (I_LIST).
    c3 = RecordedChain(net, start_block=cut)
    c3.keeps = ARCHIVE
    peers3 = MemoryPeers()
    eng_fol3, st3, _ = _build_engine(tmp_path / "f3", c3, validator_kp=VAL2_KP, network=net, peers=peers3)
    eng_fol3.step(0)
    eng_fol3.step(0)
    late_blk = cut + p["list_deadline_block"] + 5
    c3.advance_to(late_blk)
    peers3.put_list(0, "candidates", empty_cands)
    peers3.put_list(0, "bundles", empty_bundles)
    c3.set_commitment(late_blk, VAL1_KP.ss58_address, [["raw", n1l.encode().hex(), None]])
    assert eng_fol3.step(0) == "void"
    row3 = st3.get_round(0)
    assert row3 is not None and row3["reason"] == "I_LIST"


@pytest.mark.parametrize("late", [False, True])
def test_a_follower_rebuilds_each_refusal_that_the_chain_can_show(tmp_path, monkeypatch, late):
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    first, opening = net["first_cutoff"], p["sealed_rounds"]
    chain = RecordedChain(net, start_block=first)
    moment = chain._time(cutoff_block(opening, first, p) + (p["open_blocks"] + 50 if late else 1))
    claim = write_text("r", "n", "12" * 32, MINER1_KP.ss58_address, "https://miner.example.org/b")
    fields = _seal_and_open(chain, claim, drand_round_at(moment), monkeypatch)
    chain.set_commitment(first - 1, MINER1_KP.ss58_address, fields)
    chain.keeps = ARCHIVE
    follower = _build_engine(tmp_path, chain, validator_kp=VAL2_KP)[0]
    assert follower.run(0) == "collecting"
    (row,) = follower._build_bundles_list(0)
    monkeypatch.setattr(follower, "_previous", lambda *_, **__: None)  # The rounds between do not matter here.
    chain.advance_to(cutoff_block(opening, first, p) + p["list_block"])
    opened = {"domains": "n", "manifest": "12" * 32}
    fetched, host = opened | {"state": "fetched"}, opened | {"state": "refused", "reason": "F_HASH"}
    wrong = [{"state": "refused", "reason": code} for code in ("C_LATE", "C_UNREGISTERED", "C_FORMAT", "F_HASH")]
    wrong += [opened | {"state": "refused", "reason": "C_LATE"}, host | {"manifest": "34" * 32}]
    wrong += [host | {"reason": code} for code in ("I_LIST", "T_GONE", "R_BEATEN")]
    good = [fetched, host]
    if late:
        good, wrong = [wrong[0]], [*wrong[1:], *good]
    for change in good:
        words = follower._verify_bundles_cover_chain(opening, [row | change])
        assert words == ({} if late else {row["entry"]: "F_HASH" if change is host else "fetched"})
    for change in wrong:
        with pytest.raises(Refused, match="C_MISMATCH"):
            follower._verify_bundles_cover_chain(opening, [row | change])
    chain.drand_sigs.clear()
    if not late:
        with pytest.raises(Refused, match="I_CHAIN"):  # Without the pulse we know nothing against the maker.
            follower._verify_bundles_cover_chain(opening, [row | host])


@pytest.mark.parametrize("shared", ["memory", "methods"])
def test_peer_disagreement_reruns_resolves_i_disagree_and_flags_x_unstable(tmp_path: Path, shared: str):
    """Transient mismatch resolves to I_DISAGREE on re-run; persistent start-line mismatch halts with I_HOST."""
    net = _network(first_cutoff=2000)
    net["validators"] = [{"hotkey": VAL1_KP.ss58_address}, {"hotkey": VAL2_KP.ss58_address}]
    p = load("localnet")
    cut = cutoff_block(0, 2000, p)
    chain = RecordedChain(net, start_block=cut)
    peers = MemoryPeers()
    if shared == "methods":  # a reader with nothing behind its methods that the engine could look into
        methods = {n: getattr(peers, n) for n in dir(peers) if n[0] != "_" and callable(getattr(peers, n))}
        peers = SimpleNamespace(bundles=peers.bundles, **methods)

    real = _fake_job_runner()
    glitched_once = False

    def glitchy_v2(runner, modules, old_f, new_f, work, params, *, without_jail=False):
        nonlocal glitched_once
        pack, unpack = real(runner, modules, old_f, new_f, work, params, without_jail=without_jail)
        if not glitched_once:
            glitched_once = True
            pack = pack | {"output": {"sha256": "99" * 32, "size": pack["output"]["size"] + 7}}
        return pack, unpack

    eng1, st1, _ = _build_engine(
        tmp_path / "v1", chain, validator_kp=VAL1_KP, network=net, peers=peers, job_runner=real
    )
    eng2, st2, _ = _build_engine(
        tmp_path / "v2", chain, validator_kp=VAL2_KP, network=net, peers=peers, job_runner=glitchy_v2
    )
    for target in (
        cut,
        cut + p["list_block"],
        cut + p["round_blocks"],
        cut + p["start_block"],
        cut + p["plan_block"],
        cut + p["publish_block"],
    ):
        _advance(chain, 0, target)
        for _ in range(4):
            eng1.step(0)
            eng2.step(0)

    # Validator 2 glitched once, re-ran on peer comparison, matched v1, logged I_DISAGREE, and published identical results!
    events2 = [e["code"] for e in st2.reconstruct_round(0)["events"]]
    assert "I_DISAGREE" in events2
    r1, r2 = st1.get_round(0), st2.get_round(0)
    assert r1 is not None and r2 is not None and r1["state"] == r2["state"] == "published"
    assert (Path(r1["round_dir"]) / "results.json").read_bytes() == (
        Path(r2["round_dir"]) / "results.json"
    ).read_bytes()


def test_result_exchange_needs_a_peer_repeat_before_blame(tmp_path):
    from spec.formats import write_text

    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    cut = net["first_cutoff"]
    chain, peers = RecordedChain(net, start_block=cut), MemoryPeers()
    normal = _fake_job_runner()

    def different_start(*args, **kwargs):
        pack, unpack = normal(*args, **kwargs)
        pack["output"]["sha256"] = "42" * 32
        return pack, unpack

    one, store, _ = _build_engine(tmp_path, chain, peers=peers)
    other, _, _ = _build_engine(
        tmp_path, chain, name="v2", validator_kp=VAL2_KP, peers=peers, job_runner=different_start
    )
    for block in (cut, cut + p["list_block"], cut + p["round_blocks"], cut + p["start_block"]):
        _advance(chain, 0, block, one, other)
        one.run(0)
        other.run(0)
    _advance(chain, 0, cut + p["plan_block"], one, other)
    assert one.step(0) == "compared"  # The peer committed but has not served its file.
    assert other.step(0) == "compared"  # Wait for its repeat, too.
    assert one.step(0) == "compared"  # Both repeats are here. The peer can still replace its text.
    _advance(chain, 0, cut + p["publish_block"], one, other)
    with pytest.raises(Refused, match="I_HOST"):
        one.step(0)  # The start lines still differ.
    repeats = dict(peers.reruns)
    for key in list(peers.reruns):
        if key[0] == other.cfg.validator_hotkey:
            peers.reruns[key] = {"code": "ok"}  # What the peer serves as its repeat is none.
    late = cut + p["publish_block"] + 1
    chain.set_commitment(late, one.cfg.validator_hotkey, [["raw", write_text("s", 1, "11" * 32).encode().hex(), None]])
    # A later commitment cannot erase the one at the deadline.
    assert _run_at(one, chain, 0, EXCHANGED) == "compared"  # Its results are here, so its host may just be slow.
    nothing = dict(peers.reruns)
    peers.reruns.update(repeats)
    with pytest.raises(Refused, match="I_HOST"):  # The late repeat counts, as it does for the other one.
        one.run(0)
    peers.reruns.update(nothing)
    next_lists = p["round_blocks"] + p["list_block"]
    assert _run_at(one, chain, 0, next_lists - 1) == "compared"
    assert _run_at(one, chain, 0, next_lists) == "published"
    assert any(e["code"] == "missing_repeat" for e in store.reconstruct_round(0)["events"])


def _two_validators(tmp_path, *more):
    net = _network()
    net["validators"] = [{"hotkey": hotkey} for hotkey in (VAL1_KP.ss58_address, VAL2_KP.ss58_address, *more)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    one = _build_engine(tmp_path, chain, peers=peers)[0]
    return chain, peers, one, _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="other")[0]


def test_a_validator_counts_from_its_first_round_on(tmp_path, monkeypatch):
    """Until then nobody waits for it, it judges nothing, and it takes the rounds from the files of the first one."""
    chain, _, one, other = _two_validators(tmp_path)
    chain.network["validators"][1]["from_round"], chain.keeps = 1, ARCHIVE
    for block in (*TO_COMPARED, "plan_block"):
        states = [_run_at(engine, chain, 0, block) for engine in (one, other)]
    assert states[0] == "published" and not other.store.get_round(0)["own_judged"]
    assert not [row for row in chain.commit_history if row[1] == VAL2_KP.ss58_address]
    for block in TO_PUBLISHED:
        states = [_run_at(engine, chain, 1, block) for engine in (one, other)]
    assert states == ["published"] * 2 == [other.store.get_round(number)["state"] for number in range(2)]
    first, second = (json.loads((_rdir(engine.store, 1) / "round.json").read_bytes()) for engine in (one, other))
    assert other.store.get_round(1)["own_judged"] and _differences(first, second) == []
    monkeypatch.setattr("nomon.round._differences", lambda *_: ["x"])
    for number in range(2):
        one._compare_rounds(number)
    events = [event for number in range(2) for event in one.store.reconstruct_round(number)["events"]]
    assert [event["round"] for event in events if event["code"] == "round_differs"] == [1]


# What stands on testnet for round 1, by validator 1: the trial of research/thin-line, which has no files of a round.
TRIAL = {
    8_748_543: (
        "l",
        "b389774efc2295205753167d5887eaeb6fb8073ab90695a0b76cb8b6106ceeef",
        "d00c5461c4e0ca27e5acbc37ab6b658f5d053f687af14b25a0e8d0255b536478",
    ),
    8_748_727: ("t", "7d708cd8c8fe5200a7bdaec0f240ac0a75054c7ba4235fc08709b484cb68ebdd"),
    8_748_748: ("s", "daa85c70cd0fc30dc94ed502f0af96ae088e47a948aed48f438947a2dc80937d"),
}


@pytest.mark.parametrize(("start", "stored"), [(2, False), (8, False), (8, True)])
def test_a_round_in_which_no_validator_counts_is_void_whatever_stands_on_chain(tmp_path, start, stored):
    """With the clock of testnet. The engine begins at the cutoff of `start`, and the second validator a round later.

    `stored`: with the databases of engines that took the trial for the word of validator 1 and stood still there.
    """
    from spec.formats import write_text

    net, p = _network(8_734_300), load("testnet")
    rows = [
        {"hotkey": VAL1_KP.ss58_address, "from_round": 2},
        {"hotkey": VAL2_KP.ss58_address, "from_round": start + 1},
    ]
    net["validators"] = [{"hotkey": row["hotkey"]} for row in rows] if stored else rows
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    chain.keeps, fields = ARCHIVE, []
    for block, (letter, *hashes) in TRIAL.items():
        fields = [*fields, ["raw", write_text(letter, 1, *hashes).encode().hex(), None]]
        chain.set_commitment(block, VAL1_KP.ss58_address, fields)

    def build() -> list[RoundEngine]:
        two = ((VAL1_KP, "one"), (VAL2_KP, "other"))
        built = [_build_engine(tmp_path, chain, validator_kp=kp, peers=peers, name=name)[0] for kp, name in two]
        for engine in built:
            _use_rules(engine, p)
        return built

    engines = build()
    chain.advance_to(cutoff_block(start, net["first_cutoff"], p))
    if stored:
        for engine in engines:
            assert engine.run(0) == "void"
            for number in (1, 2, 1):
                with contextlib.suppress(Refused):  # round 1 waits for files that nobody has
                    engine.run(number)
            assert engine._manifest(1).keys() == {"at_plan", "heard", "text_l", "text_t", "texts"}
            engine.store.close()
        net["validators"] = rows
        engines = build()
    for engine in engines:
        assert [engine.run(number) for number in range(start)] == ["void"] * start
        assert {row["reason"] for row in engine.store.rounds_all()} == {"I_LIST"}
    assert len(chain.commit_history) == len(TRIAL), "and nobody puts a text of its own there"
    for number in (start, start + 1):
        for block in TO_PUBLISHED:
            states = [_run_at(engine, chain, number, block) for engine in engines]
    assert states == ["published"] * 2
    judged = [[row["own_judged"] for row in engine.store.rounds_all()[start : start + 2]] for engine in engines]
    assert judged == [[1, 1], [0, 1]]


def test_an_older_release_signs_the_same_round_beside_a_validator_that_does_not_count_yet(tmp_path):
    """It does not know `from_round` and waits for the text of that validator until its time is over."""
    files = []
    for name, listed in (("alone", [VAL1_KP]), ("older", [VAL1_KP, VAL2_KP])):
        net = _network()
        net["validators"] = [{"hotkey": key.ss58_address} for key in listed]
        chain = RecordedChain(net, start_block=net["first_cutoff"])
        engine = _build_engine(tmp_path, chain, name=name)[0]
        state = _run_at(engine, chain, 0, *TO_COMPARED, "plan_block")
        assert state == ("published" if name == "alone" else "compared")
        assert _run_at(engine, chain, 0, "publish_block") == "published"
        files.append((_rdir(engine.store, 0) / "round.json").read_bytes())
    assert files[0] == files[1]


def test_a_text_is_not_judged_before_its_last_block_is_final(tmp_path):
    """An endpoint can be behind the one that said that the block is final. The text may still be replaced there."""
    chain, _, engine, _ = _two_validators(tmp_path)
    at, other = chain.finalized + 5, VAL2_KP.ss58_address
    chain.set_commitment(at - 20, other, [["raw", b"first".hex(), None]])
    chain.advance_to(at - 1)
    with pytest.raises(Refused, match="I_CHAIN"):
        engine._row_at(other, at)
    chain.set_commitment(at, other, [["raw", b"second".hex(), None]])
    chain.advance_to(at)
    assert engine._row_at(other, at)["block"] == at


def test_a_validator_never_signs_a_second_version_of_a_round(tmp_path):
    """Its database is an old copy, and the version that it signed in the meantime is public."""
    net, p, peers = _network(), load("localnet"), MemoryPeers()
    for name, more in (("before", 60), ("now", 0)):
        chain = RecordedChain(net, start_block=net["first_cutoff"])
        found = [_make_candidates(chain._time(net["first_cutoff"]) + more)]
        engine, store, outbox = _build_engine(
            tmp_path, chain, peers=peers, cands_fn=lambda *_, found=found: found[0], name=name
        )
        if name == "before":
            assert _drive_round(engine, chain, 0, p)[-1] == "published"
            assert (VAL1_KP.ss58_address, 0) in peers.published
    with pytest.raises(Refused, match="has signed round 0 with another files"):
        _drive_round(engine, chain, 0, p)
    assert store.rounds_all()[0]["state"] != "published"
    assert not outbox.db.execute("SELECT 1 FROM outbox WHERE kind = 'sign'").fetchall()


@pytest.mark.parametrize("second", ["other", "none"])
@pytest.mark.parametrize(
    ("letter", "opens", "closes"),
    [("l", "list_block", "list_deadline_block"), ("t", "round_blocks", "start_block")],
)
def test_only_the_text_that_stands_at_its_last_block_counts(tmp_path, letter, opens, closes, second):
    """A list maker that signs two texts would otherwise give two lists to followers that look at different blocks."""
    from spec.formats import write_text

    chain, peers, maker, early = _two_validators(tmp_path)
    late, away = (
        _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name=name)[0] for name in ("late", "away")
    )
    engines = maker, early, late, away
    for block in (0,) if letter == "l" else (0, "list_block", "list_deadline_block"):
        for engine in engines:
            _run_at(engine, chain, 0, block)
    _run_at(maker, chain, 0, opens)
    assert early.run(0) == away.run(0) == {"l": "collecting", "t": "running"}[letter]
    text = write_text(letter, 0, *["ab" * 32] * (2 if letter == "l" else 1)) if second == "other" else "nothing"
    last = chain.network["first_cutoff"] + maker.cfg.p[closes]
    chain.set_commitment(last - 1, VAL1_KP.ss58_address, [["raw", text.encode().hex(), None]])
    for block in (closes, "round_blocks", "start_block", maker.cfg.p["start_block"] + 1, "publish_block"):
        for engine in engines if block == "publish_block" else engines[:3]:
            with contextlib.suppress(Refused):  # Nobody has the files behind the other text.
                _run_at(engine, chain, 0, block)
    rows = [engine.store.get_round(0) or {} for engine in engines]
    # Nobody can get the files behind the other list, so nobody draws, and without a draw the round is void. The
    # followers find that out when the next round needs this one.
    ends = {"none": {"void"}, "other": {"void", "collecting"} if letter == "l" else {"missed"}}
    assert {row["state"] for row in rows} == ends[second]
    assert not peers.results


def test_results_are_served_once_every_validator_has_committed(tmp_path):
    """They lie at a public address. Whoever reads them before its own text is on chain could copy them (WGT-11)."""
    chain, peers, one, other = _two_validators(tmp_path)
    chain.keeps = ARCHIVE
    assert _run_at(one, chain, 0, *TO_COMPARED, "plan_block") == "compared"
    other_text = (chain.finalized, VAL1_KP.ss58_address, [_seen_text(VAL1_KP.ss58_address, 0, "42" * 32)])
    chain.commit_history.append(other_text)
    with pytest.raises(Refused, match="I_CHAIN"):  # Its own text on chain names other results.
        one.run(0)
    chain.commit_history.remove(other_text)
    assert not peers.results and not list(one.cfg.results_dir.rglob("*.json"))
    assert other.run(0) == "compared"  # It has to wait for the file of the first one.
    assert [key[0] for key in peers.results] == [VAL2_KP.ss58_address]
    assert one.run(0) == other.run(0) == "published"


@pytest.mark.parametrize("looks", [True, False])
def test_whoever_replaces_its_result_text_after_reading_ours_counts_as_late(tmp_path, looks):
    """Its first text names nothing. With it every validator has one, so we serve our results, and it copies them."""
    chain, peers, one, other = _two_validators(tmp_path)
    _copy_results(chain, peers, one, other.cfg.validator_hotkey, 0, looks)


def test_a_copier_is_named_in_each_round(tmp_path):
    chain, peers, one, other = _two_validators(tmp_path)
    for number in range(2):
        _copy_results(chain, peers, one, other.cfg.validator_hotkey, number, False)


def _copy_results(chain, peers, one, hotkey, number, looks):
    p = one.cfg.p
    cut = cutoff_block(number, chain.network["first_cutoff"], p)
    chain.set_commitment(cut + p["start_block"] + 1, hotkey, [_seen_text(hotkey, number, "42" * 32)])
    assert _run_at(one, chain, number, *TO_COMPARED, "plan_block") == "compared"
    served = next(data for (_, r, _), data in peers.results.items() if r == number)
    chain.set_commitment(cut + p["plan_block"] + 5, hotkey, [_seen_text(hotkey, number, digest("results", served))])
    peers.put_results(hotkey, number, digest("results", served), served)
    if looks:
        assert _run_at(one, chain, number, p["plan_block"] + 6) == "published"
    assert _run_at(one, chain, number, "publish_block") == "published"
    for _ in range(2):
        assert _run_at(one, chain, number + 1, 0, p["publish_block"] - p["round_blocks"]) == "collecting"
    events = [e["detail"] for e in one.store.reconstruct_round(number)["events"] if e["code"] == "unclear_results"]
    assert events == [{"validator": hotkey}]


def test_results_are_served_at_the_publish_block_and_awaited_a_little_longer(tmp_path):
    chain, peers, one, other = _two_validators(tmp_path, MINER1_KP.ss58_address)  # The third one commits nothing.
    chain.keeps = ARCHIVE
    for engine in (one, other):
        assert _run_at(engine, chain, 0, *TO_COMPARED) == "compared"
    end = one.cfg.p["publish_block"]
    assert _run_at(one, chain, 0, "plan_block", end - 1) == "compared" and not peers.results
    assert _run_at(one, chain, 0, end) == "compared"  # The file of the second one is on its way.
    assert [key[0] for key in peers.results] == [VAL1_KP.ss58_address]
    assert _run_at(one, chain, 0, EXCHANGED - 1) == "compared"
    assert _run_at(one, chain, 0, EXCHANGED) == "published"
    assert other.run(0) == "published"


@pytest.mark.parametrize("raw", [b"[]x", b"not json", b'[{"v":1}]', None])
def test_a_peer_with_unreadable_results_counts_as_one_without_results(tmp_path, raw):
    from spec.formats import tagged, write_text

    net, peer = _network(), VAL2_KP.ss58_address
    net["validators"] = [{"hotkey": VAL1_KP.ss58_address}, {"hotkey": peer}]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    engine, store, _ = _build_engine(tmp_path, chain, peers=peers)
    assert _run_at(engine, chain, 0, *TO_COMPARED) == "compared"
    stated = digest("results", raw or b"[]")
    text = write_text("s", 0, tagged("seen", peer, stated))
    chain.advance_to(chain.finalized + 1)
    chain.set_commitment(chain.finalized, peer, [["raw", text.encode().hex(), None]])
    peers.put_results(peer, 0, stated, raw or b"other bytes than the committed ones")
    assert _run_at(engine, chain, 0, "plan_block") == "compared"
    assert _run_at(engine, chain, 0, "publish_block", EXCHANGED) == "published"
    (event,) = [e for e in store.reconstruct_round(0)["events"] if e["code"] == "peer_unreadable"]
    assert event["detail"]["peer"] == peer


# --- Entries, COM-07, max_run_bytes, REC-01/04/05, FET-05 (Glyph 2026-07-16), SBX-07, STR-01/04/06 ---


def _rdir(store: Store, r: int) -> Path:
    row = store.get_round(r)
    assert row is not None and row["round_dir"] is not None
    return Path(row["round_dir"])


def _make_miner_bundle(folder: Path, hotkey: str, domains: str = "n", tag: bytes = b"v1") -> tuple[str, dict]:
    folder.mkdir(parents=True, exist_ok=True)
    pack = b"miner-pack-" + tag
    unpack = b"miner-unpack-" + tag
    lic = b"Apache-2.0 licence text"
    (folder / "pack.wasm").write_bytes(pack)
    (folder / "unpack.wasm").write_bytes(unpack)
    (folder / "LICENSE").write_bytes(lic)
    manifest = {
        "build": {"command": "make", "image": "docker.io/library/rust@sha256:" + "1" * 64},
        "domains": domains,
        "files": {
            "LICENSE": {"sha256": hashlib.sha256(lic).hexdigest(), "size": len(lic)},
            "pack.wasm": {"sha256": hashlib.sha256(pack).hexdigest(), "size": len(pack)},
            "unpack.wasm": {"sha256": hashlib.sha256(unpack).hexdigest(), "size": len(unpack)},
        },
        "hotkey": hotkey,
        "licence": "Apache-2.0",
        "name": f"miner {tag.decode()}",
        "source": {"commit": "b" * 40, "url": "https://example.org/miner"},
        "terms": 1,
        "v": 1,
    }
    raw = dump("manifest", manifest)
    (folder / "manifest.json").write_bytes(raw)
    return digest("manifest", raw), manifest


def _fake_codec_checker(compressed: int = 2000):
    def check(runner, modules, work, p, *, without_jail=False):
        return {
            "code": "ok",
            "compile_ms": 1,
            "compressed": compressed,
            "fuel": None,
            "machine": "test-machine",
            "memory": 4096,
            "output": None,
            "run_ms": 1,
            "v": 1,
            "wasmtime": "48.0.12",
        }

    return check


class FakeFetchQueue:
    """In-memory FetchQueue stand-in for deterministic offline entry/FET-05/canary tests."""

    def __init__(self, private: Path, sources: dict[str, Path | str], *, healthy: bool = True):
        self.private = private
        self.sources = sources  # base URL -> local bundle dir Path, or error code ("F_UNREACHABLE", "F_ADDRESS", ...)
        self.healthy = healthy
        self.claims: dict[str, Any] = {}
        self.states: dict[str, Any] = {}

    def add(self, claim: Any) -> Any:
        self.claims[claim.entry] = claim
        if claim.entry not in self.states:
            self.states[claim.entry] = SimpleNamespace(entry=claim.entry, state="pending", reason=None)
        return self.states[claim.entry]

    def step(self, block: int, now: float | None = None) -> Any:
        fault = False
        for entry, claim in self.claims.items():
            cur = self.states[entry]
            if cur.state != "pending":
                continue
            target = self.sources.get(claim.base, "F_UNREACHABLE")
            if isinstance(target, Path) and target.is_dir():
                dest = self.private / claim.manifest
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    import shutil

                    shutil.copytree(target, dest)
                self.states[entry] = SimpleNamespace(entry=entry, state="fetched", reason=None)
            elif target in ("F_UNREACHABLE", "F_ADDRESS"):
                if not self.healthy:
                    fault = True
                elif target == "F_ADDRESS":
                    self.states[entry] = SimpleNamespace(entry=entry, state="invalid", reason="F_ADDRESS")
                elif block >= claim.deadline_block:
                    self.states[entry] = SimpleNamespace(entry=entry, state="unreachable", reason="F_UNREACHABLE")
            else:
                self.states[entry] = SimpleNamespace(entry=entry, state="invalid", reason=str(target))
        return SimpleNamespace(states=dict(self.states), tried=list(self.claims), network_fault=fault)


def _seal_and_open(chain: RecordedChain, claim: str, drand_round: int, monkeypatch) -> list[list]:
    """Deterministic seal/open helper avoiding external drand network calls in unit tests."""
    from nomon import round as round_mod

    blob_hex = claim.encode().hex()
    chain.drand_sigs[drand_round] = "dd" * 48
    monkeypatch.setattr(round_mod, "open_seal", lambda sealed, dr, sig: bytes.fromhex(sealed))
    return [["sealed", blob_hex, drand_round]]


def test_the_engine_does_not_start_under_rules_without_the_time_lock(tmp_path):
    engine, store, outbox = _build_engine(tmp_path, RecordedChain(_network()))
    _use_rules(engine, engine.cfg.p | {"time_lock": 0})
    with pytest.raises(ValueError, match="time_lock"):
        RoundEngine(engine.cfg, store, engine.chain, outbox, engine.runner)


def test_slow_chain_reports_the_early_pulse_without_punishing_the_miner(tmp_path):
    from nomon.chain import seal
    from spec.entries import drand_time
    from spec.formats import write_text
    from tests.test_chain import ROUND, SIGNATURE

    # The local chain took 664 s to advance from 475 to 2635. The seal met the
    # advertised 540 s minimum and opened at 552 s, before the actual draw.
    net = _network()  # Move the interval forward to leave room for the initial snapshots.
    net["block_seconds"] = 0.25
    p = load("localnet")
    cut = net["first_cutoff"]
    span = p["sealed_rounds"] * p["round_blocks"]

    class SlowChain(RecordedChain):
        def _time(self, number):
            return drand_time(ROUND) - 552 + (number - cut) * 664 // span

    chain = SlowChain(net, start_block=cut)
    wallet, url = MINER1_KP.ss58_address, "https://miner.example.org/b"
    folder = tmp_path / "miner"
    manifest, _ = _make_miner_bundle(folder, wallet)
    text = write_text("r", "n", manifest, wallet, url)
    chain.set_commitment(cut - 1, wallet, [["sealed", seal(text.encode(), ROUND), ROUND]])
    chain.drand_sigs[ROUND] = SIGNATURE
    eng, store, _ = _build_engine(tmp_path, chain)
    eng.fetch_queue = FakeFetchQueue(eng.cfg.private_bundles, {url: folder})
    for number in range(p["sealed_rounds"] + 1):
        assert _drive_round(eng, chain, number, p)[-1] == "published"
    events = store.reconstruct_round(p["sealed_rounds"])["events"]
    opened = next(e["detail"] for e in events if e["code"] == "claim_opened")
    assert opened["early_seconds"] == 112
    assert opened["opening_block"] == cut + span
    assert opened["drand_round"] == ROUND
    assert store.all_commitments()[0]["state"] == "fetched"


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("look", [180, 181, 690])
def test_an_opening_is_judged_whenever_the_engine_looks_after_its_deadline(tmp_path, monkeypatch, late, look):
    from nomon import fetch
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net, p = _network(), load("localnet")
    assert (p["open_blocks"], p["list_block"]) == (180, 690)
    cut, last = net["first_cutoff"], p["sealed_rounds"]
    chain = RecordedChain(net, start_block=cut)
    engine, store, _ = _build_engine(tmp_path, chain)
    engine.clock = lambda: chain.head().time
    moment = chain._time(cutoff_block(last, cut, p) + (p["open_blocks"] + 50 if late else 1))
    claim = write_text("r", "n", "12" * 32, MINER1_KP.ss58_address, "https://miner.example.org/b")
    fields = _seal_and_open(chain, claim, drand_round_at(moment), monkeypatch)
    chain.set_commitment(cut - 1, MINER1_KP.ss58_address, fields)

    def dead(*_):
        raise Refused("F_UNREACHABLE", "down")

    monkeypatch.setattr(fetch, "bundle", dead)
    monkeypatch.setattr(fetch, "network_ok", lambda *_: True)
    for number in range(last - 1):
        assert _run_at(engine, chain, number, *TO_PUBLISHED) == "published"
    assert _run_at(engine, chain, last - 1, *TO_COMPARED) == "compared"
    _run_at(engine, chain, last, 0, look)
    assert _run_at(engine, chain, last - 1, "publish_block") == "published"
    assert _run_at(engine, chain, last, *TO_PUBLISHED) == "published"
    (entry,) = store.all_commitments()
    assert (entry["state"], entry["reason"]) == ("refused", "C_LATE" if late else "F_UNREACHABLE")


def test_a_pulse_that_nobody_has_holds_up_no_other_claim(tmp_path, monkeypatch):
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net, p = _network(), load("localnet")
    cut, last = net["first_cutoff"], p["sealed_rounds"]
    chain = RecordedChain(net, start_block=cut)
    opens = drand_round_at(chain._time(cutoff_block(last, cut, p) + p["reveal_reserve_blocks"]))
    sources = {}
    for n, key in enumerate((MINER1_KP, MINER2_KP)):
        folder, url = tmp_path / f"miner{n}", f"https://m{n}.example.org/b"
        sources[url] = folder
        text = write_text("r", "n", _make_miner_bundle(folder, key.ss58_address)[0], key.ss58_address, url)
        chain.default_hotkeys += [key.ss58_address]
        chain.set_commitment(cut - 2 + n, key.ss58_address, _seal_and_open(chain, text, opens + n, monkeypatch))
    engine, store, _ = _build_engine(tmp_path, chain)
    engine.fetch_queue = FakeFetchQueue(engine.cfg.private_bundles, sources)
    for number in range(last):
        for block in TO_PUBLISHED:
            _run_at(engine, chain, number, block)
    there = chain.signature

    def signature(pulse):
        if pulse == opens:
            raise Refused("I_CHAIN", "drand does not answer")
        return there(pulse)

    monkeypatch.setattr(chain, "signature", signature)
    with pytest.raises(Refused, match="I_CHAIN"):
        _run_at(engine, chain, last, 0, p["open_blocks"])
    assert [row["state"] for row in store.all_commitments()] == ["committed", "fetched"]


def test_open_during_collection_keep_private_until_review_and_list(tmp_path: Path, monkeypatch):
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net, p = _network(), load("localnet")
    cut = net["first_cutoff"]
    chain = RecordedChain(net, start_block=cut)
    hk, url = MINER1_KP.ss58_address, "https://m1.example.org/b"
    bundle = tmp_path / "miner"
    manifest, _ = _make_miner_bundle(bundle, hk)
    moment = chain.block(cut).time + p["sealed_rounds"] * p["round_blocks"] * net["block_seconds"]
    claim = write_text("r", "n", manifest, hk, url)
    chain.set_commitment(cut - 1, hk, _seal_and_open(chain, claim, drand_round_at(moment + 3), monkeypatch))
    engine, store, _ = _build_engine(tmp_path, chain)
    engine.fetch_queue = FakeFetchQueue(engine.cfg.private_bundles, {url: bundle})
    engine.codec_checker = lambda *_a, **_kw: pytest.fail("unreviewed code went to the compiler")
    for r in range(p["sealed_rounds"]):
        assert _drive_round(engine, chain, r, p)[-1] == "published"
    assert store.all_commitments()[0]["state"] == "fetched"
    assert manifest not in engine.peers.bundles
    assert _drive_round(engine, chain, 3, p)[-1] == "published"
    assert (
        json.loads((_rdir(store, 3) / "state.json").read_bytes())["domains"]["native"]["entries"][0]["state"]
        == "waiting"
    )
    assert not engine.cfg.public_mirror.exists()
    engine.cfg.reviewed.add(manifest)
    engine.codec_checker = _fake_codec_checker()
    assert _drive_round(engine, chain, 4, p)[-1] == "published"
    assert store.all_commitments()[0]["state"] == "admitted"
    assert engine.peers.bundles[manifest].is_dir()


@pytest.mark.parametrize("ours", [False, True])
def test_a_module_that_always_breaks_its_check_is_refused_unless_the_host_is_broken(tmp_path, monkeypatch, ours):
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net, p = _network(), load("localnet")
    cut, last = net["first_cutoff"], p["sealed_rounds"]
    chain = RecordedChain(net, start_block=cut)
    hk, url, bundle = MINER1_KP.ss58_address, "https://m1.example.org/b", tmp_path / "miner"
    manifest, doc = _make_miner_bundle(bundle, hk)
    moment = chain._time(cutoff_block(last, cut, p)) + 3
    claim = write_text("r", "n", manifest, hk, url)
    chain.set_commitment(cut - 1, hk, _seal_and_open(chain, claim, drand_round_at(moment), monkeypatch))
    engine, store, _ = _build_engine(tmp_path, chain)
    engine.fetch_queue = FakeFetchQueue(engine.cfg.private_bundles, {url: bundle})
    engine.cfg.reviewed.add(manifest)
    good, checks = _fake_codec_checker(), []

    def crash(runner, modules, *args, **kwargs):
        miners = modules["pack.wasm"].sha256 == doc["files"]["pack.wasm"]["sha256"]
        checks.append(miners)
        broken = {"code": "I_HOST", "compressed": None} if miners or ours else {}
        return good(runner, modules, *args, **kwargs) | broken

    engine.codec_checker = crash
    for number in range(last - 1):
        assert _run_at(engine, chain, number, *TO_PUBLISHED) == "published"
    assert _run_at(engine, chain, last - 1, *TO_COMPARED) == "compared"
    if ours:
        with pytest.raises(Refused, match="I_HOST"):
            _run_at(engine, chain, last, 0, 1)
        assert store.all_commitments()[0]["state"] == "readable"
        engine.codec_checker = good  # Our machine is well again.
    _run_at(engine, chain, last, 0, 1)
    assert checks == [True, True, True, False]
    entry = store.all_commitments()[0]
    assert (entry["state"], entry["reason"]) == (("admitted", None) if ours else ("refused", "I_HOST"))
    assert _run_at(engine, chain, last - 1, "publish_block") == "published"
    assert _run_at(engine, chain, last, *TO_PUBLISHED) == "published"


@pytest.mark.parametrize("caught_up", [False, True])
@pytest.mark.parametrize("code", ["I_TIMEOUT", "B_COMPILE", "C_MISMATCH"])
def test_a_follower_whose_host_cannot_check_a_module_takes_the_list(tmp_path, monkeypatch, code, caught_up):
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": kp.ss58_address} for kp in (VAL1_KP, VAL2_KP)]
    first, last = net["first_cutoff"], p["sealed_rounds"]
    chain, peers = RecordedChain(net, start_block=first), MemoryPeers()
    hk, url, bundle = MINER1_KP.ss58_address, "https://m1.example.org/b", tmp_path / "miner"
    manifest, doc = _make_miner_bundle(bundle, hk)
    claim = write_text("r", "n", manifest, hk, url)
    moment = chain._time(cutoff_block(last, first, p)) + 3
    chain.set_commitment(first - 1, hk, _seal_and_open(chain, claim, drand_round_at(moment), monkeypatch))
    maker = _build_engine(tmp_path, chain, peers=peers)[0]
    reader, store, _ = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, peers=peers, name="reader")
    maker.fetch_queue = FakeFetchQueue(maker.cfg.private_bundles, {url: bundle})
    checks, good = [], _fake_codec_checker()
    said = {"compressed": 10**6} if code == "C_MISMATCH" else {"code": code, "compressed": None}
    maker.codec_checker = good

    def slow(runner, modules, *args, **kwargs):
        checks.append(modules["pack.wasm"].sha256 == doc["files"]["pack.wasm"]["sha256"])
        return good(runner, modules, *args, **kwargs) | (said if checks[-1] else {})

    reader.codec_checker = slow
    for engine in (maker, reader):
        engine.cfg.reviewed.add(manifest)
    for number in range(last - 1):
        for block in TO_PUBLISHED:
            _run_at(maker, chain, number, block)
            reader.run(number)
    for block in TO_COMPARED:
        _run_at(maker, chain, last - 1, block)
        reader.run(last - 1)
    _run_at(maker, chain, last, 0, 1)
    _run_at(maker, chain, last - 1, "publish_block")
    assert reader.run(last - 1) == maker.run(last - 1) == "published"
    for block in TO_PUBLISHED:
        _run_at(maker, chain, last, block)
        if block == "round_blocks" and code != "I_TIMEOUT" and not caught_up:
            with pytest.raises(Refused, match=code):  # That is no slow host: one of the two reads the rules wrong.
                reader.run(last)
            return
        if not caught_up:
            reader.run(last)
    maker.run(last)
    assert reader.run(last) if not caught_up else reader.catch_up(last) == "published"
    assert checks == ([] if caught_up else [True, True, True, False])
    events = [e["detail"] for e in store.reconstruct_round(last)["events"] if e["code"] == "check_differs"]
    assert events == ([] if caught_up else [{"code": code, "entry": f"{hk}:{first - 1}"}])
    assert (_rdir(store, last) / "state.json").read_bytes() == (_rdir(maker.store, last) / "state.json").read_bytes()


def test_a_persistent_peer_difference_ends_the_entry(tmp_path, monkeypatch):
    _, _, _, _, cut, folders, _, _ = _selective_delivery(tmp_path, monkeypatch, "unstable")
    entry = f"{MINER1_KP.ss58_address}:{cut - 3}"
    for folder in folders:
        state = json.loads((folder / "state.json").read_bytes())
        native = state["domains"]["native"]
        row = next(e for e in native["entries"] if e["entry"] == entry)
        assert (row["state"], row["reason"]) == ("refused", "X_UNSTABLE")
        assert all(codec["entry"] != entry for codec in native["line"])
        assert all(r["entry"] != entry for r in json.loads((folder / "records.json").read_bytes()))


def _selective_delivery(tmp_path, monkeypatch, case):
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net = _network(first_cutoff=2000)
    net["validators"] = [{"hotkey": VAL1_KP.ss58_address}, {"hotkey": VAL2_KP.ss58_address}]
    p = load("localnet")
    cut0 = cutoff_block(0, 2000, p)
    chain = RecordedChain(net, start_block=cut0)
    chain.default_hotkeys = [
        OWNER,
        VAL1_KP.ss58_address,
        VAL2_KP.ss58_address,
        MINER1_KP.ss58_address,
        MINER2_KP.ss58_address,
        MINER3_KP.ss58_address,
    ]
    peers = MemoryPeers()

    # Miner 1: valid sealed entry committed before cutoff 0, then OVERWRITTEN after cutoff 0!
    b1_dir = tmp_path / "src_m1"
    m1_hash, m1_doc = _make_miner_bundle(b1_dir, MINER1_KP.ss58_address, "n", b"m1")
    opens_r = drand_round_at(
        chain.block(cut0).time
        + (p["sealed_rounds"] * p["round_blocks"] + p["reveal_reserve_blocks"]) * net["block_seconds"]
    )
    claim1 = write_text("r", "n", m1_hash, MINER1_KP.ss58_address, "https://m1.example.org/b")
    fields1 = _seal_and_open(chain, claim1, opens_r, monkeypatch)
    chain.set_commitment(cut0 - 3, MINER1_KP.ss58_address, fields1)
    # Overwrite AFTER cutoff 0!
    chain.set_commitment(cut0 + 5, MINER1_KP.ss58_address, [["raw", b"overwritten".hex(), None]])

    # Miner 2: valid sealed entry whose bundle host is MISSING (unreachable) at opening!
    m2_hash = "22" * 32
    claim2 = write_text("r", "n", m2_hash, MINER2_KP.ss58_address, "https://dead.example.org/b")
    fields2 = _seal_and_open(chain, claim2, opens_r, monkeypatch)
    chain.set_commitment(cut0 - 2, MINER2_KP.ss58_address, fields2)

    # Miner 3: claim set to open TOO EARLY (1 round instead of sealed_rounds=3) -> C_EARLY!
    early_r = drand_round_at(chain.block(cut0).time + p["round_blocks"] * net["block_seconds"])
    claim3 = write_text("r", "n", "33" * 32, MINER3_KP.ss58_address, "https://early.example.org/b")
    chain.set_commitment(cut0 - 1, MINER3_KP.ss58_address, [["sealed", claim3.encode().hex(), early_r]])

    eng1, st1, _ = _build_engine(tmp_path, chain, validator_kp=VAL1_KP, network=net, peers=peers, name="v1")
    eng2, st2, _ = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, network=net, peers=peers, name="v2")
    # Miner 1 serves ONLY validator 1 (via fq1); validator 2 has NO direct access to m1.example.org!
    fq1 = FakeFetchQueue(eng1.cfg.private_bundles, {"https://m1.example.org/b": b1_dir})
    fq2 = FakeFetchQueue(eng2.cfg.private_bundles, {})
    eng1.fetch_queue, eng1.codec_checker = fq1, _fake_codec_checker()
    eng2.fetch_queue, eng2.codec_checker = fq2, _fake_codec_checker()
    eng1.cfg.reviewed.add(m1_hash)
    eng2.cfg.reviewed.add(m1_hash)
    if case == "unstable":
        eng2.job_runner = _fake_job_runner({m1_doc["files"]["pack.wasm"]["sha256"]: 80})
    normal = eng1.job_runner

    def wrong_rival_once(*args, **kwargs):
        eng1.job_runner = normal
        pack, unpack = normal(*args, **kwargs)
        pack["output"]["size"] //= 2
        return pack, unpack

    # Run rounds 0, 1, 2 (sealed), then round 3 (opening!).
    for r in range(4):
        if case == "corrected" and r == 3:
            eng1.job_runner = wrong_rival_once
        cut = cutoff_block(r, 2000, p)
        for target in (
            cut,
            cut + p["list_block"],
            cut + p["round_blocks"],
            cut + p["start_block"],
            cut + p["plan_block"],
            cut + p["publish_block"],
        ):
            if target == cut + p["plan_block"]:
                if case == "corrected" and r == 3:
                    continue  # Do the comparison at the deadline, without a peer repeat.
                _observe_openings(eng1, chain, r + 1, p)
                if r == 2:
                    assert (eng1.cfg.private_bundles / m1_hash).is_dir()
                    assert m1_hash not in peers.bundles
                    assert not eng1.cfg.public_mirror.exists()
            _advance(chain, r, target, eng1, eng2)
            for _ in range(4):
                eng1.step(r)
                eng2.step(r)

    # Check round 3 results for BOTH validators!
    row1, row2 = st1.get_round(3), st2.get_round(3)
    assert row1 is not None and row1["state"] == "published"
    assert row2 is not None and row2["state"] == "published"
    dir1, dir2 = Path(row1["round_dir"]), Path(row2["round_dir"])

    # (4) Both validators reached byte-identical consensus files despite selective delivery!
    for fname in ("bundles.json", "results.json", "evidence.json", "state.json", "records.json", "weights.json"):
        assert (dir1 / fname).read_bytes() == (dir2 / fname).read_bytes(), f"selective delivery mismatch on {fname}"

    return net, chain, peers, m1_hash, cut0, (dir1, dir2), st1, st2


@pytest.mark.parametrize("case", ["stable", "unstable", "corrected"])
def test_com07_overwritten_missing_early_and_selective_delivery(tmp_path: Path, monkeypatch, case):
    """COM-07: (1) overwritten commitment survives, (2) missing bundle spends season slot,
    (3) early-opening claim is refused C_EARLY and spends slot, (4) bundle served to 1 validator only
    is mirrored so validator 2 gets the exact same round."""
    net, chain, peers, m1_hash, cut0, (dir1, dir2), st1, st2 = _selective_delivery(tmp_path, monkeypatch, case)
    m1_entry = f"{MINER1_KP.ss58_address}:{cut0 - 3}"
    p = load("localnet")
    bundles3 = {b["entry"]: b for b in json.loads((dir1 / "bundles.json").read_text())}
    m1_over = f"{MINER1_KP.ss58_address}:{cut0 + 5}"
    m2_entry = f"{MINER2_KP.ss58_address}:{cut0 - 2}"
    m3_entry = f"{MINER3_KP.ss58_address}:{cut0 - 1}"
    # (1) Miner 1 survived the post-cutoff overwrite and was mirrored after opening.
    assert bundles3[m1_entry]["state"] == "admitted"
    assert bundles3[m1_entry]["mirror"] == f"https://mirror.example.org/bundles/{m1_hash}"
    assert bundles3[m1_over]["state"] == "refused" and bundles3[m1_over]["reason"] == "C_SECOND"
    if case == "unstable":
        # Both repeats disagree. Only the first screening batch still belongs in the round.
        for folder in (dir1, dir2):
            results = json.loads((folder / "results.json").read_bytes())
            measured = json.loads((folder / "measured.json").read_bytes())
            challenged = [r for r in results if r["entry"] == m1_entry]
            assert len(challenged) == p["screen_tasks"]
            assert all(r["code"] == "X_UNSTABLE" and r["saving_ppm"] == -p["cap_ppm"] for r in challenged)
            assert len(measured) == len(results)
    else:
        ev3 = json.loads((dir1 / "evidence.json").read_text())
        m1_ev = next(e for e in ev3 if e["entry"] == m1_entry)
        assert m1_ev["rounds"] == 4  # sealed rounds 0, 1, 2 + opening round 3
        if case == "corrected":
            # The challenger sorted first. Its saving must follow the corrected start-line cost.
            assert any(e["code"] == "I_DISAGREE" for e in st1.reconstruct_round(3)["events"])

    (verified,) = [e["detail"] for e in st2.reconstruct_round(3)["events"] if e["code"] == "lists_verified"]
    assert verified["refused_by_maker"] == {m2_entry: "F_UNREACHABLE"}  # The chain shows the others.
    notice = f"{m2_entry}: F_UNREACHABLE only by the word of the list maker"
    assert notice in format_status(read_status(st2.db_path, net, p))

    # (2) Miner 2 refused with F_UNREACHABLE, (3) Miner 3 refused with C_EARLY.
    assert bundles3[m2_entry]["state"] == "refused"
    assert bundles3[m2_entry]["reason"] == "F_UNREACHABLE"
    assert bundles3[m3_entry]["state"] == "refused"
    assert bundles3[m3_entry]["reason"] == "C_EARLY"

    # All three entries spent their season slot in season 1 (round 3 opens in season 1; C_SECOND is NO_ENTRY)!
    state3 = json.loads((dir1 / "state.json").read_text())
    assert state3["domains"]["native"]["charged"]["1"] == 3

    # A validator that lost all of it takes the round, though both have corrected what they had on chain.
    chain.keeps = ARCHIVE
    late, store, _ = _build_engine(tmp_path, chain, validator_kp=VAL2_KP, network=net, peers=peers, name="late")
    late.cfg.reviewed.add(m1_hash)
    for number in range(3):
        assert late.catch_up(number) == "published"
    maker_key, own = (VAL1_KP.ss58_address, 3), (VAL2_KP.ss58_address, 3)
    maker_files = peers.published[maker_key]
    monkeypatch.delitem(peers.published, own)  # Its public folder is gone too.

    def refused(match, files):
        with monkeypatch.context() as changed:
            changed.setitem(peers.published, maker_key, files)
            with pytest.raises(Refused, match=match):
                late.catch_up(3)

    def forged(change, name="results"):
        rows = json.loads(maker_files[f"{name}.json"])
        change(next(row for row in rows if row.get("entry") in (m1_entry, None)))
        files = maker_files | {f"{name}.json": dump(name, rows)}
        summary = json.loads(files["round.json"])
        summary["files"][f"{name}.json"] = digest(name, files[f"{name}.json"])
        raw = files["round.json"] = dump("round", summary)
        return files | {"round.sig": VAL1_KP.sign(bytes.fromhex(digest("round", raw))).hex().encode()}

    refused("F_HASH.*recomputed", forged(lambda plan: plan.update(version_key=plan["version_key"] + 1), "weights"))
    if case == "corrected":
        refused("F_HASH.*saving", forged(lambda row: row.update(saving_ppm=row["saving_ppm"] + 1)))
        refused("F_HASH.*nobody", forged(lambda row: row.update(patch_bytes=row["patch_bytes"] + 1)))
    if case != "stable":
        lost = {
            hotkey: next(key for key in peers.results if key[:2] == (hotkey, 3)) for hotkey in (own[0], maker_key[0])
        }
        for hotkey, key in lost.items():
            with monkeypatch.context() as changed:
                changed.delitem(peers.results, key)
                if case == "unstable" or hotkey == own[0]:  # It alone can explain the change.
                    refused(f"F_UNREACHABLE.*{hotkey}", maker_files)
        if case == "corrected":  # Each run is one that the other had on chain, so nobody can block it by hiding.
            monkeypatch.setitem(peers.results, lost[maker_key[0]], b"no results")
            net["validators"].append({"hotkey": OWNER})  # Nobody needs its text, and no node has it any more.
            said, whole = chain.finalized - 5, chain.commitments
            chain.commit_history.append((said, OWNER, [["raw", b"other".hex(), None]]))

            def without_archive(at):
                if at.number == said - 1:
                    raise Refused("I_CHAIN", "state discarded")
                return whole(at)

            monkeypatch.setattr(chain, "commitments", without_archive)
    assert late.catch_up(3) == "published"
    for fname in ("results.json", "evidence.json", "state.json", "records.json", "weights.json"):
        assert (_rdir(store, 3) / fname).read_bytes() == (dir1 / fname).read_bytes(), fname


def test_max_run_bytes_queue_order_rec01_rec04_rec05_and_fet05_glyph_replay(tmp_path: Path, monkeypatch):
    """Queue order under max_run_bytes, REC-01 gain vs copy, REC-04/REC-05 holder changes & UID reuse,
    and FET-05 Glyph 2026-07-16 replay (host dead for a full round never removes record holder)."""
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net = _network(first_cutoff=2000)
    p = load("localnet")
    # Tighten max_run_bytes so only 1 challenger fits per round (queue order tested!),
    # and make margin/threshold prove quickly over 4 rounds for a 20% gain.
    p_tight = p | {"max_run_bytes": 12_000}
    cut0 = cutoff_block(0, 2000, p_tight)
    chain = RecordedChain(net, start_block=cut0)
    chain.default_hotkeys = [OWNER, VAL1_KP.ss58_address, MINER1_KP.ss58_address, MINER2_KP.ss58_address]

    # Miner 1 (earlier commit): 22% smaller patch -> proves record!
    # Miner 2 (later commit): copy (0% gain) -> waits behind Miner 1 due to max_run_bytes, never wins!
    b1_dir, b2_dir = tmp_path / "b1", tmp_path / "b2"
    m1_hash, m1_doc = _make_miner_bundle(b1_dir, MINER1_KP.ss58_address, "n", b"better22")
    m2_hash, m2_doc = _make_miner_bundle(b2_dir, MINER2_KP.ss58_address, "n", b"copy0")
    opens_r = drand_round_at(
        chain.block(cut0).time
        + (p_tight["sealed_rounds"] * p_tight["round_blocks"] + p_tight["reveal_reserve_blocks"]) * net["block_seconds"]
    )
    c1 = write_text("r", "n", m1_hash, MINER1_KP.ss58_address, "https://m1.example.org/b")
    c2 = write_text("r", "n", m2_hash, MINER2_KP.ss58_address, "https://m2.example.org/b")
    chain.set_commitment(cut0 - 4, MINER1_KP.ss58_address, _seal_and_open(chain, c1, opens_r, monkeypatch))
    chain.set_commitment(cut0 - 2, MINER2_KP.ss58_address, _seal_and_open(chain, c2, opens_r, monkeypatch))

    sources = {"https://m1.example.org/b": b1_dir, "https://m2.example.org/b": b2_dir}
    # Give Miner 1 a 25% patch reduction vs start line (75% of size vs 100%) so it proves cleanly!
    scales = {m1_doc["files"]["pack.wasm"]["sha256"]: 50, m2_doc["files"]["pack.wasm"]["sha256"]: 100}
    eng, st, _ = _build_engine(tmp_path, chain, network=net, job_runner=_fake_job_runner(scales), name="v1")
    fq = FakeFetchQueue(eng.cfg.private_bundles, sources)
    _use_rules(eng, p_tight)
    eng.cfg.reviewed.update((m1_hash, m2_hash))
    eng.fetch_queue, eng.codec_checker = fq, _fake_codec_checker()

    # Run rounds 0..3 (opening at round 3; Miner 1 starts first, Miner 2 waits due to max_run_bytes).
    for r in range(4):
        assert _drive_round(eng, chain, r, p_tight)[-1] == "published"

    st3 = json.loads((_rdir(st, 3) / "state.json").read_text())
    entries3 = {e["hotkey"]: e["state"] for e in st3["domains"]["native"]["entries"]}
    assert entries3[MINER2_KP.ss58_address] == "waiting"  # queued behind earlier commitment under max_run_bytes!

    # Run rounds 4..6 so Miner 1 proves record (REC-01) and becomes holder.
    # Relax max_run_bytes slightly after testing queue order? No, Miner 1 proves record in round 3 or 4!
    # Check if Miner 1 already became holder; continue up to round 6.
    holder_round = None
    for r in range(4, 7):
        # FET-05 / Glyph 2026-07-16 replay: kill Miner 1's host completely for the entire round!
        sources["https://m1.example.org/b"] = "F_UNREACHABLE"
        assert _drive_round(eng, chain, r, p_tight)[-1] == "published"
        line = json.loads((_rdir(st, r) / "state.json").read_text())["domains"]["native"]["line"]
        if len(line) > 1 and line[-1]["hotkey"] == MINER1_KP.ss58_address:
            holder_round = r
    assert holder_round is not None, "Miner 1 should prove record and keep it despite dead host (FET-05)"

    # Confirm REC-04: F_UNREACHABLE cannot disqualify a record holder.
    m1_entry = f"{MINER1_KP.ss58_address}:{cut0 - 4}"
    with pytest.raises(ValueError, match="cannot end a record"):
        eng.disqualify_record(m1_entry, "F_UNREACHABLE")

    # Confirm REC-05: Miner 1 deregisters and MINER3 reuses UID 2!
    # Record binds to hotkey -> Miner 1 ends as R_LEFT, MINER3 gets ZERO weight!
    cut7 = cutoff_block(7, 2000, p_tight)
    chain.hotkeys_by_block[cut7 + p_tight["plan_block"]] = [
        OWNER,
        VAL1_KP.ss58_address,
        MINER3_KP.ss58_address,  # took Miner 1's old UID 2!
        MINER2_KP.ss58_address,
    ]
    assert _drive_round(eng, chain, 7, p_tight)[-1] == "published"
    recs7 = json.loads((_rdir(st, 7) / "records.json").read_text())
    assert any(
        rec["kind"] == "end" and rec["reason"] == "R_LEFT" and rec["hotkey"] == MINER1_KP.ss58_address for rec in recs7
    )
    weights7 = json.loads((_rdir(st, 7) / "weights.json").read_text())
    for plan in weights7:
        recipients = {row[0] for row in plan["rows"]}
        assert MINER3_KP.ss58_address not in recipients
        assert MINER1_KP.ss58_address not in recipients

    # INC-01 and INC-02: the publisher finds the same vectors for every past round in the journal alone, with the
    # winner paid while it holds the record, and every vacant share labelled as burned on the owner's key.
    chain.keeps, burned = ARCHIVE, {}
    for r in range(8):
        work = request(st.db_path, eng.cfg, chain, r)
        assert work is not None and work[0] == "weight"
        plans, owner = work[1]
        assert dump("weights", plans) == (_rdir(st, r) / "weights.json").read_bytes()
        for plan in plans:
            assert sum(ppm for _, ppm, _ in plan["rows"]) == PPM
            assert all((key == owner) == (kind == "burned") for key, _, kind in plan["rows"])
            burned[r, plan["mechanism"]] = sum(ppm for _, ppm, kind in plan["rows"] if kind == "burned")
    assert all(0 < burned[holder_round, m] < PPM for m in (0, 1))
    assert all(burned[r, m] == PPM for r in (0, 7) for m in (0, 1))


def test_sbx07_host_failure_retries_alone_start_voids_task_and_never_invents_result(tmp_path: Path, monkeypatch):
    """SBX-07: host failures retry at most twice on clean worker (last time alone); persistent challenger
    failure ends challenger; persistent start-line failure voids task for all; missing result stops round."""
    from nomon.job import CannotStart

    net = _network(first_cutoff=2000)
    p = load("localnet")
    cut = cutoff_block(0, 2000, p)

    # 1) Transient I_TIMEOUT on attempts 1 & 2, succeeds on attempt 3 (alone, holding host_lock, clean workdirs).
    c1 = RecordedChain(net, start_block=cut)
    real = _fake_job_runner()
    attempts_seen: list[tuple[Path, bool]] = []
    eng1, st1, _ = _build_engine(tmp_path / "retry_ok", c1, network=net)

    def flaky_twice(runner, modules, old_f, new_f, work, params, *, without_jail=False):
        if old_f.sha256 == min(t["old_tree_sha256"] for t in st1.tasks_for_round(0)):
            locked = eng1.cfg.host_lock.locked()
            attempts_seen.append((work, locked))
            if len(attempts_seen) < 3:
                fail = {
                    "code": "I_TIMEOUT",
                    "compile_ms": None,
                    "compressed": None,
                    "fuel": None,
                    "machine": "test-machine",
                    "memory": None,
                    "output": None,
                    "run_ms": None,
                    "v": 1,
                    "wasmtime": "48.0.12",
                }
                return fail, None
        return real(runner, modules, old_f, new_f, work, params, without_jail=without_jail)

    eng1.job_runner = flaky_twice
    assert _drive_round(eng1, c1, 0, p)[-1] == "published"
    assert len(attempts_seen) == 3
    assert len({w for w, _ in attempts_seen}) == 3  # 3 distinct clean workdirs!
    assert [locked for _, locked in attempts_seen] == [False, False, True]  # 3rd attempt ran ALONE!
    infra = [e for e in st1.reconstruct_round(0)["events"] if e["process"] == "runner" and e["code"] == "I_TIMEOUT"]
    assert len(infra) == 2

    # 2) Persistent start-line I_HOST (all 3 attempts fail) -> start stays, task is voided for all!
    c2 = RecordedChain(net, start_block=cut)
    eng2, st2, _ = _build_engine(tmp_path / "start_void", c2, network=net)

    def start_fails_task0(runner, modules, old_f, new_f, work, params, *, without_jail=False):
        if old_f.sha256 == st2.tasks_for_round(0)[0]["old_tree_sha256"]:
            fail = {
                "code": "I_HOST",
                "compile_ms": None,
                "compressed": None,
                "fuel": None,
                "machine": "test-machine",
                "memory": None,
                "output": None,
                "run_ms": None,
                "v": 1,
                "wasmtime": "48.0.12",
            }
            return fail, None
        return real(runner, modules, old_f, new_f, work, params, without_jail=without_jail)

    eng2.job_runner = start_fails_task0
    assert _drive_round(eng2, c2, 0, p)[-1] == "published"
    res2 = json.loads((_rdir(st2, 0) / "results.json").read_text())
    assert res2[0]["code"] == "I_HOST" and res2[0]["cost"] is None
    assert sum(1 for r in res2 if r["code"] == "ok") == 23  # other 23 tasks ran normally

    # 3) Job without a result (CannotStart) NEVER invents a result and leaves round stopped in `running`!
    c3 = RecordedChain(net, start_block=cut)
    eng3, st3, _ = _build_engine(tmp_path / "no_invent", c3, network=net)

    def broken_runner(*args, **kwargs):
        raise CannotStart("runner binary missing")

    eng3.job_runner = broken_runner
    with pytest.raises(CannotStart):
        _drive_round(eng3, c3, 0, p)
    row3 = st3.get_round(0)
    assert row3 is not None and row3["state"] == "running" and row3["results_hash"] is None


def test_missing_runner_report_and_retry_budget_across_a_restart(tmp_path):
    from nomon.job import CannotStart

    net, p = _network(), load("localnet")
    chain = RecordedChain(net, start_block=net["first_cutoff"])
    engine, store, outbox = _build_engine(tmp_path, chain)
    engine.job_runner = lambda *_a, **_kw: ({"code": "ok"}, None)
    with pytest.raises(CannotStart):
        _drive_round(engine, chain, 0, p)
    assert not any(j["state"] == "done" for j in store.jobs_for_round(0))
    first = store.tasks_for_round(0)[0]["old_tree_sha256"]
    normal, calls = _fake_job_runner(), 0

    def interrupt(runner, modules, old, new, work, limits, **kw):
        nonlocal calls
        if old.sha256 != first:
            return normal(runner, modules, old, new, work, limits, **kw)
        calls += 1
        if calls == 2:
            raise KeyboardInterrupt
        return {"code": "I_HOST"}, None

    engine.job_runner = interrupt
    with pytest.raises(KeyboardInterrupt):
        _drive_round(engine, chain, 0, p)
    store.close()
    outbox.db.close()
    engine, store, _ = _build_engine(tmp_path, chain, job_runner=interrupt)
    assert _drive_round(engine, chain, 0, p)[-1] == "published"
    events = [e["detail"]["attempt"] for e in store.reconstruct_round(0)["events"] if e["code"] == "I_HOST"]
    assert events == [1, 2, 3]


def test_incomplete_preference_scan_leaves_the_round_open(tmp_path: Path, monkeypatch):
    net = _network()
    cut = net["first_cutoff"]
    chain = RecordedChain(net, start_block=cut)
    eng, store, _ = _build_engine(tmp_path, chain)
    assert eng.step(0) == "open"
    block = chain.block

    def unavailable(n):
        if n == cut - 2:
            raise Refused("I_CHAIN", "missing history")
        return block(n)

    monkeypatch.setattr(chain, "block", unavailable)
    with pytest.raises(Refused, match="I_CHAIN"):
        eng.step(0)
    row = store.get_round(0)
    assert row is not None and row["state"] == "open"
    assert store.get_snapshot(cut - 1) is None and not store.preferences_all()
    monkeypatch.setattr(chain, "block", block)
    assert eng.step(0) == "collecting"


def _reading(tmp_path, monkeypatch, name="one"):
    """An engine before its first cutoff, a staker who leaves three remarks in that round, and the blocks it reads."""
    from nomon.preferences import write

    net, p = _network(), load("localnet")
    cut = net["first_cutoff"]
    chain = RecordedChain(net, start_block=cut - 600)
    chain.keeps = ARCHIVE  # A new validator needs one, as it reads a whole round.
    for block in (cut - 700, cut - 601, cut - 3):
        chain.remarks_by_block[block] = [(MINER2_KP.ss58_address, write(net, p, block, {"native": 1_000_000}))]
    made, store, _ = _build_engine(tmp_path / name, chain)
    read, remarks = [], chain.remarks
    monkeypatch.setattr(chain, "remarks", lambda at: read.append(at.number) or remarks(at))
    return made, store, chain, read, cut


def test_blocks_are_read_as_they_become_final_and_only_once(tmp_path, monkeypatch):
    made, store, chain, read, cut = _reading(tmp_path, monkeypatch)
    start = cut - made.cfg.p["round_blocks"]
    assert made.step(0) == "waiting_cutoff" and read == list(range(start, cut - 599))
    assert [row["block"] for row in store.preferences_all()] == [cut - 700, cut - 601]
    chain.advance_to(cut - 100)
    made.step(0), made.step(0)
    chain.advance_to(cut)
    while made.step(0) != "collecting":
        pass
    assert read == list(range(start, cut))
    late, other, chain, _, _ = _reading(tmp_path, monkeypatch, "late")
    chain.advance_to(cut)
    while late.step(0) != "collecting":
        pass
    assert other.preferences_all() == store.preferences_all() and len(store.preferences_all()) == 3


def test_a_round_reads_nothing_ahead_of_an_unread_one(tmp_path, monkeypatch):
    """A new validator that began with the blocks after a cutoff would never read those before it."""
    made, store, chain, read, cut = _reading(tmp_path, monkeypatch)
    chain.advance_to(cut + 10)
    assert made.step(1) == "waiting_cutoff" and read == []
    while made.step(0) != "collecting":
        pass
    assert made.step(1) == "waiting_cutoff" and read[-1] == cut + 10 and len(store.preferences_all()) == 3


def test_the_next_cutoff_is_read_before_the_draw(tmp_path):
    """Both are at one block. The draw may take an hour, and then no node has the state of that block any more."""
    chain, _, *engines = _two_validators(tmp_path)
    chain.keeps, seen = ARCHIVE, []

    def watched(engine):
        select = engine.task_selector

        def selector(*args):
            seen.append((engine.store.get_round(1) or {}).get("state"))
            return select(*args)

        return selector

    for engine in engines:
        engine.task_selector = watched(engine)
        engine.run(0)
    for block in ("list_block", "list_deadline_block", "round_blocks", "start_block"):
        chain.advance_to(chain.network["first_cutoff"] + engines[0].cfg.p[block])
        for engine in engines:
            engine.run(0)
    assert set(seen) == {"collecting"} and len(seen) >= 2


def test_an_old_block_without_a_remark_is_not_read_as_a_whole(tmp_path, monkeypatch):
    from spec.steering import snapshot_blocks

    monkeypatch.setattr("nomon.round.OLD_BLOCKS", 100)
    made, store, chain, _, cut = _reading(tmp_path, monkeypatch)
    chain.advance_to(cut)
    whole, block = [], chain.block
    monkeypatch.setattr(chain, "block", lambda number, hash=None: whole.append(number) or block(number, hash))
    while made.step(0) == "open":
        pass
    assert len(store.preferences_all()) == 3 and store.remarks_read() >= cut - 1
    old = {number for number in whole if number < cut - 100} - set(snapshot_blocks(0, cut, made.cfg.p))
    assert old == {cut - 700, cut - 601}


def test_a_cold_start_reads_in_parts_and_goes_on_where_it_stopped(tmp_path, monkeypatch):
    """At a second for each block the whole round takes hours. Other work has to go on between the parts."""
    made, store, chain, read, cut = _reading(tmp_path, monkeypatch)
    chain.advance_to(cut)
    monkeypatch.setattr(made, "elapsed", lambda: float(len(read)))
    assert made.step(0) == "open" and made.step(0) == "open" and store.get_round(0)["state"] == "open"
    parts, block = len(read), chain.block

    def unavailable(number):
        if number == cut - 40:
            raise Refused("I_CHAIN", "no answer")
        return block(number)

    monkeypatch.setattr(chain, "block", unavailable)
    with pytest.raises(Refused, match="I_CHAIN"):
        while made.step(0) == "open":
            made.unread = 0, 0  # as each pass of nomon/engine.py does
    stored = store.remarks_read()
    assert 300 <= parts < cut - 40 and stored == cut - 41 and store.get_round(0)["state"] == "open"
    assert made.unread[0] == chain.finalized - stored
    at, more = chain.finalized, cut + 2 * made.cfg.p["round_blocks"]
    chain.advance_to(more)
    assert not made._settle(0) and made.unread[0]  # The round waits for its blocks, and that has an alert of its own.
    assert "catch_up_failed" not in [event["code"] for event in store.reconstruct_round(0)["events"]]
    chain.finalized = at
    monkeypatch.setattr(chain, "block", block)
    del read[:]
    while made.step(0) == "open":
        pass
    assert read == list(range(stored + 1, cut)) and len(store.preferences_all()) == 3


@pytest.mark.parametrize("fails", [0, 1])
def test_a_first_read_that_fails_once_loses_no_remark(tmp_path, monkeypatch, fails):
    """The next round comes first in a pass. It must not begin the log behind the blocks of a round that is still open."""
    made, store, chain, read, cut = _reading(tmp_path, monkeypatch)
    chain.advance_to(cut + 5)
    block, left = chain.block, [fails]

    def once(number):
        if left[0] and number < cut:
            left[0] -= 1
            raise Refused("I_CHAIN", "no answer")
        return block(number)

    monkeypatch.setattr(chain, "block", once)
    for _ in range(3):
        tick(made)
    assert store.get_round(0)["state"] != "open" and len(store.preferences_all()) == 3
    assert read == list(range(cut - made.cfg.p["round_blocks"], cut + 6))


def test_str01_str04_str06_live_preferences_snapshots_and_season_persistence(tmp_path: Path, monkeypatch):
    """STR-01/04/06: live round persists preferences, finalized stake snapshots, and season stakes.json;
    changes during season 0 affect season 1 only and self-dealing staker-miners are marked."""
    from spec.entries import drand_round_at
    from spec.formats import write_text

    staker_kp = Keypair.create_from_uri("//Ferdie")
    net = _network(first_cutoff=2000)
    p = load("localnet")
    cut0 = cutoff_block(0, 2000, p)
    chain = RecordedChain(net, start_block=cut0)
    # Give staker alpha at all 3 snapshot blocks of season 1 (NOT season 0).
    for b in snapshot_blocks(1, 2000, p):
        chain.stakes_by_block[b] = {staker_kp.ss58_address: 500_000_000}
    # Staker also owns MINER1 hotkey (self-dealing mark check!).
    chain.owners_map[MINER1_KP.ss58_address] = staker_kp.ss58_address
    miner = MINER1_KP.ss58_address
    folder = tmp_path / "staker"
    manifest, _ = _make_miner_bundle(folder, miner)
    opens = chain.block(cut0).time + p["sealed_rounds"] * p["round_blocks"] * net["block_seconds"]
    claim = write_text("r", "n", manifest, miner, "https://miner.example.org/b")
    chain.set_commitment(cut0 - 2, miner, _seal_and_open(chain, claim, drand_round_at(opens + 6), monkeypatch))

    # Staker sends a preference in the LAST block of season 0 (cutoff_block(3) - 1) backing `native`!
    last_s0_block = cutoff_block(3, 2000, p) - 1
    pref_text = write(net, p, last_s0_block, {"native": 1_000_000})
    chain.remarks_by_block[last_s0_block] = [(staker_kp.ss58_address, pref_text)]
    # One block later belongs to the next round, and to season 1. Round 3 has read it by then, but does not use it.
    chain.keeps = ARCHIVE
    late = write(net, p, last_s0_block + 1, {"android": 1_000_000})
    chain.remarks_by_block[last_s0_block + 1] = [(staker_kp.ss58_address, late)]

    eng, st, _ = _build_engine(tmp_path / "steer", chain, network=net)
    eng.fetch_queue = FakeFetchQueue(eng.cfg.private_bundles, {"https://miner.example.org/b": folder})

    # Run season 0 (rounds 0, 1, 2) -> season 0 has zero claims (unaffected by changes inside season 0).
    for r in range(3):
        assert _drive_round(eng, chain, r, p)[-1] == "published"
    s0 = st.get_season(0)
    assert s0 is not None and s0["claims"] == {"android": 0, "native": 0, "weights": 0}
    # Round 3 already began collecting during round 2. It cannot change season 0 retroactively.
    assert json.loads((_rdir(st, 2) / "preferences.json").read_bytes()) == []

    # Run round 3 (first round of season 1) -> preference persisted, 3 snapshots persisted, season 1 claims raised!
    assert _drive_round(eng, chain, 3, p)[-1] == "published"
    assert [entry["block"] for entry in st.preferences_all()] == [last_s0_block, last_s0_block + 1]
    for b in snapshot_blocks(1, 2000, p):
        assert st.get_snapshot(b) is not None
    s1 = st.get_season(1)
    assert s1 is not None and s1["claims"]["native"] > 0
    assert s1["stakes"]["rows"] == [
        {"alpha": "500000000", "coldkey": staker_kp.ss58_address, "mines": ["native"], "sequence": 0}
    ]
    r3_dir = _rdir(st, 3)
    assert (r3_dir / "stakes.json").is_file()
    [entry] = json.loads((r3_dir / "preferences.json").read_text())
    assert (entry["coldkey"], entry["block"]) == (staker_kp.ss58_address, last_s0_block)
    # Round 1 & 2 (not first round of season) have no stakes.json!
    assert not (_rdir(st, 1) / "stakes.json").exists()


def test_preferences_of_a_void_round_stand_in_the_next_published_one(tmp_path: Path):
    """The folders alone have to give the complete log and one stake table for each season."""
    net, p = _network(first_cutoff=2000), load("localnet")
    chain = RecordedChain(net, start_block=2000)
    cut = cutoff_block(3, 2000, p)
    text = write(net, p, cut - 1, {"native": 1_000_000})
    chain.remarks_by_block[cut - 1] = [(MINER3_KP.ss58_address, text)]
    eng, st, _ = _build_engine(tmp_path, chain)
    for number in range(3):
        assert _drive_round(eng, chain, number, p)[-1] == "published"
    chain.advance_to(cut + p["list_deadline_block"] + 1)
    assert eng.run(3) == "void"
    chain.advance_to(cutoff_block(4, 2000, p))
    assert _drive_round(eng, chain, 4, p)[-1] == "published"
    folder = _rdir(st, 4)
    assert json.loads((folder / "preferences.json").read_bytes()) == st.preferences_all() != []
    assert json.loads((folder / "stakes.json").read_bytes())["season"] == 1


def test_fet05_canary_failure_protects_miner_and_rec04_disqualify_ends_record(tmp_path: Path, monkeypatch):
    """Validator-side network outage never ends an opening entry; REC-04 listed reason ends a record."""
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net = _network(first_cutoff=2000)
    p = load("localnet")
    cut0 = cutoff_block(0, 2000, p)
    chain = RecordedChain(net, start_block=cut0)
    chain.default_hotkeys = [OWNER, VAL1_KP.ss58_address, MINER1_KP.ss58_address]

    b1_dir = tmp_path / "b1"
    m1_hash, m1_doc = _make_miner_bundle(b1_dir, MINER1_KP.ss58_address, "n", b"rec04")
    opens_r = drand_round_at(
        chain.block(cut0).time
        + (p["sealed_rounds"] * p["round_blocks"] + p["reveal_reserve_blocks"]) * net["block_seconds"]
    )
    c1 = write_text("r", "n", m1_hash, MINER1_KP.ss58_address, "https://m1.example.org/b")
    chain.set_commitment(cut0 - 3, MINER1_KP.ss58_address, _seal_and_open(chain, c1, opens_r, monkeypatch))

    # 1) When our own network canary is unhealthy, opening miner stays readable (not refused F_UNREACHABLE).
    eng_c, st_c, _ = _build_engine(tmp_path / "canary", chain, network=net)
    fq_down = FakeFetchQueue(eng_c.cfg.private_bundles, {}, healthy=False)
    eng_c.fetch_queue = fq_down
    for r in range(3):
        assert _drive_round(eng_c, chain, r, p)[-1] == "published"
    cut3 = cutoff_block(3, 2000, p)
    chain.advance_to(cut3)
    chain.advance_to(cut3 + p["list_block"])
    assert eng_c.step(3) == "collecting"
    chain.advance_to(cut3 + p["list_deadline_block"] + 1)
    assert eng_c.step(3) == "void"
    cm = next(c for c in st_c.all_commitments() if c["hotkey"] == MINER1_KP.ss58_address)
    assert cm["state"] == "readable" and cm["reason"] is None
    assert any(e["code"] == "network_fault" for e in st_c.reconstruct_round(3)["events"])
    fq_down.healthy = True
    fq_down.sources["https://m1.example.org/b"] = b1_dir
    assert _run_at(eng_c, chain, 4, *TO_PUBLISHED) == "published"
    (row,) = json.loads((_rdir(st_c, 4) / "bundles.json").read_bytes())
    assert row["entry"] == f"{MINER1_KP.ss58_address}:{cut0 - 3}"  # The void round has not used it up.

    # 2) REC-04: listed reason R_NOT_REBUILT ends a standing record cleanly through bundles.json -> spec/records.py.
    chain2 = RecordedChain(net, start_block=cut0)
    chain2.default_hotkeys = [kp.ss58_address for kp in (VAL1_KP, MINER1_KP, MINER2_KP)] + [OWNER]
    chain2.set_commitment(cut0 - 3, MINER1_KP.ss58_address, _seal_and_open(chain2, c1, opens_r, monkeypatch))
    b2_dir = tmp_path / "b2"  # Another miner brings the same two modules.
    m2_hash, _ = _make_miner_bundle(b2_dir, MINER2_KP.ss58_address, "n", b"rec04")
    c2 = write_text("r", "n", m2_hash, MINER2_KP.ss58_address, "https://m2.example.org/b")
    chain2.set_commitment(cut0 - 2, MINER2_KP.ss58_address, _seal_and_open(chain2, c2, opens_r, monkeypatch))
    scales = {m1_doc["files"]["pack.wasm"]["sha256"]: 50}
    eng2, st2, _ = _build_engine(tmp_path / "rec04", chain2, network=net, job_runner=_fake_job_runner(scales))
    eng2.fetch_queue = FakeFetchQueue(
        eng2.cfg.private_bundles, {"https://m1.example.org/b": b1_dir, "https://m2.example.org/b": b2_dir}
    )
    eng2.cfg.reviewed |= {m1_hash, m2_hash}
    eng2.codec_checker = _fake_codec_checker()
    p |= {"dry_rounds": 2}
    _use_rules(eng2, p)
    paid = []
    for r in range(6):
        assert _drive_round(eng2, chain2, r, p)[-1] == "published"
        rows = json.loads((_rdir(st2, r) / "weights.json").read_bytes())[0]["rows"]
        paid.append({row[0]: row[1] for row in rows}.get(MINER1_KP.ss58_address, 0))
    # The record of round 3 ends the dry time of its domain in this very round. From round 5 on it is dry again.
    share = base_domains()["native"]
    assert paid == [0, 0, 0, share, share, share // 2]
    assert {c["hotkey"]: c["reason"] for c in st2.all_commitments()}[MINER2_KP.ss58_address] == "B_KNOWN"
    eng2.disqualify_record(f"{MINER1_KP.ss58_address}:{cut0 - 3}", "R_NOT_REBUILT")
    assert _drive_round(eng2, chain2, 6, p)[-1] == "published"
    recs6 = json.loads((_rdir(st2, 6) / "records.json").read_text())
    assert any(rec["kind"] == "end" and rec["reason"] == "R_NOT_REBUILT" for rec in recs6)


@pytest.mark.parametrize("late", [False, True])
def test_a_copy_that_is_approved_first_does_not_push_out_the_entry_it_copies(tmp_path, monkeypatch, late):
    """The seal decides which of two entries is the earlier one: not the person who reads them, nor the faster host."""
    from spec.entries import drand_round_at
    from spec.formats import write_text

    net, p = _network(), load("localnet")
    cut, last = net["first_cutoff"], p["sealed_rounds"]
    chain, sources, hashes = RecordedChain(net, start_block=cut), {}, []
    chain.default_hotkeys = [OWNER, *(key.ss58_address for key in (VAL1_KP, MINER1_KP, MINER2_KP))]
    moment = drand_round_at(chain._time(cutoff_block(last, cut, p)) + 3)
    for block, key in ((cut - 4, MINER1_KP), (cut - 2, MINER2_KP)):  # one opening time, the same modules
        hotkey, url = key.ss58_address, f"https://m{block}.example.org/b"
        sources[url] = tmp_path / str(block)
        hashes.append(_make_miner_bundle(sources[url], hotkey)[0])
        claim = write_text("r", "n", hashes[-1], hotkey, url)
        chain.set_commitment(block, hotkey, _seal_and_open(chain, claim, moment, monkeypatch))
    engine, store, _ = _build_engine(tmp_path, chain)
    engine.codec_checker = _fake_codec_checker()
    engine.fetch_queue = FakeFetchQueue(engine.cfg.private_bundles, dict(sources))
    engine.cfg.reviewed.add(hashes[1])
    for number in range(last - 1):
        assert _run_at(engine, chain, number, *TO_PUBLISHED) == "published"
    assert _run_at(engine, chain, last - 1, *TO_COMPARED) == "compared"
    if late:
        first = next(iter(sources))
        del engine.fetch_queue.sources[first]
        _run_at(engine, chain, last, 0, 1)
        engine.fetch_queue.sources[first] = sources[first]
    _run_at(engine, chain, last, 0, 2)
    engine.cfg.reviewed.add(hashes[0])
    assert _run_at(engine, chain, last - 1, "publish_block") == "published"
    assert _run_at(engine, chain, last, *TO_PUBLISHED) == "published"
    assert [(c["state"], c["reason"]) for c in store.all_commitments()] == [("admitted", None), ("refused", "B_KNOWN")]


def test_a_follower_notes_a_copy_that_the_list_maker_let_in(tmp_path, monkeypatch):
    from spec.entries import drand_round_at
    from spec.formats import write_text

    chain, _, maker, reader = _two_validators(tmp_path)
    cut, p, sources = chain.network["first_cutoff"], maker.cfg.p, {}
    chain.default_hotkeys.append(MINER2_KP.ss58_address)
    moment = drand_round_at(chain._time(cutoff_block(p["sealed_rounds"], cut, p)) + 3)
    for block, key in ((cut - 4, MINER1_KP), (cut - 2, MINER2_KP)):
        hotkey, url = key.ss58_address, f"https://m{block}.example.org/b"
        sources[url] = tmp_path / str(block)
        manifest, _ = _make_miner_bundle(sources[url], hotkey)
        claim = write_text("r", "n", manifest, hotkey, url)
        chain.set_commitment(block, hotkey, _seal_and_open(chain, claim, moment, monkeypatch))
        for engine in (maker, reader):
            engine.cfg.reviewed.add(manifest)
    for engine in (maker, reader):
        engine.fetch_queue = FakeFetchQueue(engine.cfg.private_bundles, sources)
        engine.codec_checker = _fake_codec_checker()
    maker.store.entries_with_modules = lambda *_: []
    for number in range(p["sealed_rounds"] + 1):
        for look in ("open_blocks", "list_block", "list_deadline_block", *TO_PUBLISHED[2:]):
            _advance(chain, number, cutoff_block(number, cut, p) + p[look], maker, reader)
            for engine in (maker, reader, maker):
                state = engine.run(number)
    assert state == "published"
    copy = f"{MINER2_KP.ss58_address}:{cut - 2}: B_KNOWN only by the word of the list maker"
    assert read_status(reader.store.db_path, chain.network, p)["unconfirmed"] == [copy]


@pytest.mark.parametrize("other", ["preferences.json", "nothing", "signature"])
def test_a_round_that_another_validator_signed_with_other_files_is_named(tmp_path, other):
    """Before the scores only the results are compared, so a log of preferences could differ for good, unseen."""
    net, p = _network(), load("localnet")
    net["validators"] = [{"hotkey": key.ss58_address} for key in (VAL1_KP, VAL2_KP)]
    chain, peers = RecordedChain(net, start_block=net["first_cutoff"]), MemoryPeers()
    publish = peers.publish_round

    def both(hotkey, round_, folder):
        publish(hotkey, round_, folder)
        files = dict(peers.published[hotkey, round_])
        if other != "nothing":
            log = Log(net, p)
            log.add(net["first_cutoff"] - 1, MINER3_KP.ss58_address, write(net, p, net["first_cutoff"] - 1, {}), None)
            files["preferences.json"] = dump("preferences", log.entries)
            summary = json.loads(files["round.json"])
            summary["files"]["preferences.json"] = digest("preferences", files["preferences.json"])
            files["round.json"] = dump("round", summary)
        key = VAL1_KP if other == "signature" else VAL2_KP
        files["round.sig"] = key.sign(bytes.fromhex(digest("round", files["round.json"]))).hex().encode()
        peers.published[VAL2_KP.ss58_address, round_] = files

    peers.publish_round = both
    engine, store, _ = _build_engine(tmp_path, chain, network=net, peers=peers)
    assert _finish_trial(engine, chain) == "weighed"
    notes = [f"{VAL2_KP.ss58_address}: round 0 has other preferences.json"] if other == "preferences.json" else []
    assert read_status(store.db_path, net, p)["unconfirmed"] == notes


def test_a_stake_snapshot_is_read_when_its_block_is_final(tmp_path):
    """Also while jobs of the round before still run. A node soon forgets the block."""
    net, p = _network(), load("localnet")
    cut = net["first_cutoff"]
    chain = RecordedChain(net, start_block=cut - 500)
    engine, store, _ = _build_engine(tmp_path, chain)
    for block in snapshot_blocks(1, cut, p):
        chain.stakes_by_block[block] = {OWNER: block}
        chain.advance_to(block - 1)
        engine._read_in_time()
        assert store.get_snapshot(block) is None
        chain.advance_to(block + 1)
        engine._read_in_time()
        chain.advance_to(block + KEPT_BLOCKS + 9)
        engine._read_in_time()
        snapshot = store.get_snapshot(block)
        assert snapshot and snapshot["stakes"] == {OWNER: str(block)}
