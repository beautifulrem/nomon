"""Round state machine: from cutoff to published round files and confirmed weights (docs/engine.md, section 5).

Every arrow is one SQLite transaction in `nomon.store.Store`, and every step is a pure function of stored state and
external reads, so restarting after a kill at any moment finishes with the same round files byte for byte. All rules
are imported directly from `spec/` without duplication (SPEC-01).
"""

import json
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext, suppress
from dataclasses import dataclass, field
from operator import itemgetter
from pathlib import Path
from typing import Any

from spec.codes import Refused
from spec.cost import result_row, unpacker_share
from spec.entries import cutoff_block, drand_time, enter, is_entry, open_claim, round_of, season
from spec.formats import DOMAINS, ORDER, RESULT_NUMBERS, digest, dump, encode, load, read_text, tagged, write_text
from spec.records import ENDS, NO_ENTRY, needed, saving
from spec.records import new as new_contest_state
from spec.records import step as contest_step
from spec.rewards import domain_shares
from spec.steering import snapshot_blocks
from spec.weights import plans as build_plans
from spec.weights import to_u16
from spec.weights import weights as compute_weights

from .chain import OLD_BLOCKS, Block, open_seal
from .fetch import (
    DEFAULT_CANARIES,
    Claim,
    FetchQueue,
    Reply,
    _read_bundle,
    _read_regular,
    download,
    download_name,
    mirror_url,
)
from .fetch import bundle as fetch_bundle
from .fetch import mirror as mirror_bundle
from .job import CannotStart, File, check_codec, run_task
from .journal import ValidatorConfig
from .outbox import Pending, Replies
from .pause import load as read_pauses
from .pause import paused
from .preferences import Log, mining, season_file
from .preferences import snapshot as read_snapshot
from .receipts import ROUND_FILES, verify_round_dir
from .store import Store, atomic_write
from .versions import OldRelease, Version, at, corrected_name, corrections, seasons_left, validators

HOST_CODES = frozenset(("I_TIMEOUT", "I_STACK", "I_HOST"))
READ_SECONDS = 300  # for blocks of the log of preferences, before other work goes on
EXCHANGE_BLOCKS = 25  # 5 minutes after the publish block for the results of the others
# The block at which a text of a round counts, by its letter (docs/engine.md, "States of a round")
TEXT_BLOCK = {"l": "list_deadline_block", "t": "start_block", "s": "publish_block"}
HEARD_BLOCKS = 100  # between two looks at the result texts. Most nodes keep the state of about 300 blocks
MAX_COMMITMENTS = 16  # of one validator between the draw and the publish block; an honest one needs three
MANY_STUMBLES = 3  # of our reader at one place in a round. One or two strange packages are nobody's alarm
MAX_HOST_ATTEMPTS = 3  # initial attempt + at most 2 retries on a clean worker, the last time alone (SBX-07)
JOB_KEY = itemgetter(*ORDER["results"])
JOB_OUTPUT = itemgetter("code", *RESULT_NUMBERS)


class MemoryPeers:
    """In-memory static peer store for lists, validator results and published rounds."""

    def __init__(self) -> None:
        self.lists: dict[tuple[int, str], bytes] = {}
        self.results: dict[tuple[str, int, str], bytes] = {}
        self.reruns: dict[tuple[str, int, tuple], dict] = {}
        self.published: dict[tuple[str, int | str], dict[str, bytes]] = {}
        self.bundles: dict[str, Path] = {}

    def put_rerun(self, hotkey: str, round_: int, key: tuple, row: dict) -> None:
        self.reruns[hotkey, round_, key] = dict(row)

    def get_rerun(self, hotkey: str, round_: int, key: tuple) -> dict | None:
        row = self.reruns.get((hotkey, round_, key))
        return None if row is None else dict(row)

    def put_list(self, round_: int, kind: str, data: bytes) -> None:
        self.lists[round_, kind] = data

    def get_list(self, round_: int, kind: str, expected_hash: str) -> bytes:
        data = self.lists.get((round_, kind))
        for (_, number), files in self.published.items():
            if data is None and number == round_ and digest(kind, files.get(f"{kind}.json", b"")) == expected_hash:
                data = files[f"{kind}.json"]
        if data is None:
            raise Refused("F_UNREACHABLE", f"missing {kind}.json for round {round_}")
        if digest(kind, data) != expected_hash:
            raise Refused("F_HASH", f"{kind}.json hash mismatch for round {round_}")
        return data

    def put_results(self, hotkey: str, round_: int, results_hash: str, data: bytes) -> None:
        self.results[hotkey, round_, tagged("seen", hotkey, results_hash)] = data

    def get_results(self, hotkey: str, round_: int, seen_hash: str) -> bytes | None:
        """The results behind the hash that this validator committed, or None while it has not served them."""
        data = self.results.get((hotkey, round_, seen_hash))
        if data is None:
            return None
        if tagged("seen", hotkey, digest("results", data)) != seen_hash:
            raise Refused("F_HASH", f"results.json hash mismatch for {hotkey} round {round_}")
        return data

    def publish_round(self, hotkey: str, round_: int | str, folder: Path) -> None:
        self.published[hotkey, round_] = {p.name: p.read_bytes() for p in sorted(folder.iterdir()) if p.is_file()}

    def get_published_round(self, hotkey: str, round_: int | str) -> dict[str, bytes]:
        if (hotkey, round_) not in self.published:
            raise Refused("F_UNREACHABLE", f"published round {round_} of {hotkey} not available")
        return dict(self.published[hotkey, round_])


@dataclass(kw_only=True)
class RoundConfig(ValidatorConfig):
    start_bundles: dict[str, dict[str, Any]]
    results_dir: Path
    private_bundles: Path
    public_mirror: Path
    without_jail: bool = False
    runner_hash: str | None = None
    reviewed: set[str] = field(default_factory=set)
    canaries: tuple[str, ...] = DEFAULT_CANARIES
    host_lock: threading.Lock = field(default_factory=threading.Lock)
    pauses: Callable[[], list[dict]] = read_pauses  # read each time, so a new row counts without a restart

    @property
    def rules_by_hash(self) -> dict[str, dict[str, int]]:
        return {version.rules: version.p for version in self.versions}


def _differences(ours: dict, theirs: dict) -> list[str]:
    """What two signed rounds do not have in common. Each validator signs its own measurements and links to its own
    history, also to the round that it corrects."""
    own = {"corrects", "files", "own", "previous", "previous_chain", "runner", "wasmtime"}
    names = [key for key in ours.keys() - own if ours[key] != theirs[key]]
    names += [name for name, _ in ours["files"].items() ^ theirs["files"].items()]
    return sorted(set(names))


class Unfinished(Refused):
    """An earlier round still has to be judged, signed or caught up before this one can go on."""

    def __init__(self, number: int):
        super().__init__("I_CHAIN", f"round {number} is not over")
        self.number = number


class RoundEngine:
    """Drives rounds through `open -> collecting -> listed -> selected -> running -> compared -> scored -> published -> weighed`."""

    def __init__(
        self,
        config: RoundConfig,
        store: Store,
        chain: Any,
        outbox: Any,
        runner: Any,
        *,
        source_feed: Callable[..., list[dict]] | None = None,
        task_selector: Callable[..., dict] | None = None,
        peer_reader: Any = None,
        fetch_queue: Any = None,
        job_runner: Callable[..., tuple[dict, dict | None]] = run_task,
        codec_checker: Callable[..., dict] = check_codec,
        clock: Callable[[], float] = time.time,
    ):
        if not all(p["time_lock"] for p in config.rules_by_hash.values()):
            raise ValueError("this engine reads time-locked entries only, but some rules turn time_lock off")
        self.cfg, self.store, self.chain, self.outbox, self.runner = config, store, chain, outbox, runner
        self.source_feed = source_feed or (lambda *_: [])
        self.task_selector = task_selector or self._default_selector
        self.task_restorer: Callable[..., None] = self._default_restorer
        self.peers = peer_reader or MemoryPeers()
        self.fetch_queue = fetch_queue
        self.job_runner, self.codec_checker, self.clock = job_runner, codec_checker, clock
        self.elapsed: Callable[[], float] = time.monotonic  # for durations: nobody sets this clock
        self.next_try: dict[int, int] = {}  # round -> block
        self.unread = 0, 0  # blocks up to now that this pass of nomon/engine.py left unread, and the seconds for them
        self.next_look = 0.0  # when `_read_in_time` is due again during the jobs
        self.downloads = config.private_bundles.with_name("downloads") / "0"  # one folder for each round
        self.reported: set[int] = set()  # rounds that a person was told about
        self.before_job: Callable[[], None] = lambda: None  # what may not wait until all jobs of a round are over
        for row in store.rounds_all():
            if row["rules_hash"] != at(config.versions, row["number"]).rules:
                raise ValueError(
                    f"round {row['number']} began under other rules than this release has for it. "
                    'docs/versions.md says what to do, under "An upgrade that came too late"'
                )

    def _rules(self, round_: int) -> Version:
        return at(self.cfg.versions, round_)

    def _default_selector(
        self, candidates: list[dict], block_hash: str, cutoff_time: int, work: Path, p: dict[str, int]
    ) -> dict:
        from .sources.tasks import select_tasks

        return select_tasks(candidates, block_hash, cutoff_time, work, p=p, get=self._download_once, keep_trees=True)

    def _default_restorer(self, candidates: list[dict], block_hash: str, task: dict, work: Path, p: dict) -> None:
        from .sources.tasks import restore_task

        restore_task(candidates, block_hash, task, work, p)

    def _download_once(self, address: str, path: Path, *args: Any, **kwargs: Any) -> Reply:
        """Keep each finished file, so another try of the draw fetches only what is missing.

        An answer that tells whether a host is up holds for this moment only. Kept, it would hide a later outage.
        """
        from .sources.record import canaries

        if address in canaries():
            return download(address, path, *args, **kwargs)
        name = download_name(address, kwargs.get("headers"))
        kept, about = self.downloads / name, self.downloads / f"{name}.json"
        if about.is_file():
            shutil.copyfile(kept, path)
            return Reply(*json.loads(about.read_bytes()))
        reply = download(address, path, *args, **kwargs)
        self.downloads.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, kept)
        atomic_write(about, encode(list(reply)))
        return reply

    def _get_fetch_queue(self) -> Any:
        if self.fetch_queue is None:
            self.fetch_queue = FetchQueue(
                self.store.db_path.with_name("fetch.db"),
                self.cfg.private_bundles,
                self.cfg.p,
                canaries=self.cfg.canaries,
            )
        return self.fetch_queue

    # --- Blob manifest per round ---

    def _manifest(self, round_: int) -> dict[str, str]:
        row = self.store.get_round(round_)
        if row is None or not row["state_blob"]:
            return {}
        return json.loads(self.store.get_blob(row["state_blob"]).decode())

    def _put_round_docs(self, round_: int, docs: dict[str, bytes]) -> str:
        manifest = self._manifest(round_)
        for name, data in docs.items():
            manifest[name] = self.store.put_blob(data)
        return self.store.put_blob(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode())

    def _get_round_doc(self, round_: int, name: str) -> bytes:
        manifest = self._manifest(round_)
        if name not in manifest:
            raise KeyError(f"round {round_} has no stored {name}")
        return self.store.get_blob(manifest[name])

    def _freeze(self, round_: int, state: str, docs: dict[str, bytes]) -> None:
        # The outbox may have committed when we restart. Never reconstruct its text from a changing feed.
        frozen = self._put_round_docs(round_, docs)
        with self.store.tx():
            self.store.save_round(round_, state, state_blob=frozen)

    # --- Public state machine entry points ---

    def step(self, round_: int) -> str:
        """Advance `round_` by at most one state arrow (one DB transaction) and return its current state.

        The state stays the same while the chain or an earlier round is not ready. An earlier round that we do not
        have is caught up first.
        """
        row = self.store.get_round(round_)
        if row is None:
            return self._to_open(round_)
        handlers: dict[str, Callable[[int], str]] = {
            "open": self._to_collecting,
            "collecting": self._to_listed,
            "listed": self._to_selected,
            "selected": self._to_running,
            "running": self._to_compared,
            "compared": self._to_scored,
            "scored": self._publish,
            "published": self._to_weighed,
            "missed": self._after_missed,
        }
        handler = handlers.get(row["state"])
        while handler:
            try:
                return handler(round_)
            except Pending:
                break
            except Unfinished as earlier:
                if not self._settle(earlier.number):
                    break
        return row["state"]

    def run(self, round_: int, *, max_steps: int = 32) -> str:
        """Step `round_` until terminal (`published`, `weighed`, `void`, `missed`) or waiting on chain."""
        self._read_in_time()
        state = ""
        for _ in range(max_steps):
            nxt = self.step(round_)
            if nxt in ("published", "weighed", "void", "missed") or nxt == state:
                return nxt
            state = nxt
        return state

    # --- Arrow 1: none -> open ---

    def _to_open(self, round_: int) -> str:
        first = self.cfg.network["first_cutoff"]
        if snapshot_blocks(0, first, self.cfg.p)[0] < 1:
            raise Refused("I_CHAIN", "first cutoff lacks the required snapshot history")
        cut = cutoff_block(round_, first, self.cfg.p)
        head = self.chain.head()
        if head.number < cut:
            if self._follows(round_):
                self._read_preferences(round_, cut, head.number + 1)
            return "waiting_cutoff"
        rules, left = self._rules(round_), seasons_left(self.cfg.network, round_, self.cfg.p)
        with self.store.tx():
            self.store.save_round(
                round_,
                "open",
                cutoff_block=cut,
                rules_hash=rules.rules,
                spec_hash=rules.spec,
            )
            self.store.log_event(round_, "engine", "round_open", {"cutoff_block": cut})
            if left <= 1:
                said = {"last_season": self.cfg.network["last_season"]}
                self.store.log_event(round_, "engine", "release_ends", said)
        return "open"

    def _follows(self, round_: int) -> bool:
        """Whether an entry is the first of its hotkey, and what stands in the log, depends on all cutoffs before."""
        return not round_ or bool((self.store.get_round(round_ - 1) or {}).get("cutoff_hash"))

    # --- Arrow 2: open -> collecting ---

    def _to_collecting(self, round_: int) -> str:
        row = self.store.get_round(round_)
        assert row is not None
        cut = int(row["cutoff_block"])
        if not self._follows(round_):
            raise Unfinished(round_ - 1)
        if self._read_preferences(round_, cut, cut):
            return "open"
        cutoff, before = self._block(cut), self._block(cut - 1)
        registered = set(self.chain.hotkeys(before))
        entries = self.chain.entries(cutoff, self.cfg.p)
        prior_season = self._season_entered_hotkeys(season(round_, self.cfg.p))
        team_set = set(self.cfg.team_hotkeys)
        judged = self._judge_cutoff_entries(entries, round_, cutoff, registered, prior_season, team_set)
        snaps = [read_snapshot(self.chain, number) for number in self._missing_snapshots(round_, cutoff.number)]
        if round_ % self.cfg.p["season_rounds"] == 0:  # This is the block that decides who owns what in the season.
            hotkeys = sorted(registered | {c["hotkey"] for c in (*self.store.all_commitments(), *judged)})
            owners = dict.fromkeys(hotkeys) | self.chain.owners(before, hotkeys)
            self._freeze(round_, "open", {"owners": encode(owners)})
        with self.store.tx():
            for item in judged:
                self.store.save_commitment(**item)
            for snap in snaps:
                self.store.save_snapshot(*snap["block"], snap["stakes"])
            self.store.save_round(round_, "collecting", cutoff_hash=cutoff.hash)
            self.store.log_event(round_, "chain", "cutoff_final", {"block": cutoff.number, "hash": cutoff.hash})
            self.store.log_event(round_, "engine", "state_collecting", {"commitments": len(judged)})
        return "collecting"

    def _season_entered_hotkeys(self, cur_season: int) -> set[str]:
        out = set()
        for c in self.store.all_commitments():
            if season(c["cutoff_round"], self.cfg.p) == cur_season and c["reason"] not in NO_ENTRY:
                out.add(c["hotkey"])
        return out

    def _judge_cutoff_entries(
        self,
        entries: list[dict],
        round_: int,
        cutoff: Any,
        registered: set[str],
        prior_season: set[str],
        team_set: set[str],
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        rules = self._rules(round_)
        for row in entries:
            if not is_entry(row["fields"]):
                continue
            blk = self._block(row["block"])
            hk = row["hotkey"]
            state, reason = "committed", None
            try:
                enter(
                    row["fields"],
                    hk in registered,
                    hk in prior_season,
                    cutoff.time,
                    self.cfg.network["block_seconds"],
                    rules.p,
                )
            except Refused as err:
                state, reason = "refused", err.code
            if reason not in NO_ENTRY:
                prior_season.add(hk)
            out.append(
                {
                    "hotkey": hk,
                    "block": row["block"],
                    "block_hash": blk.hash,
                    "cutoff_round": round_,
                    "fields": row["fields"],
                    "state": state,
                    "rules": rules.rules,
                    "reason": reason,
                    "team": int(hk in team_set),
                }
            )
        return out

    def _missing_snapshots(self, round_: int, head: int) -> list[int]:
        """The final blocks whose stake counts in the season of a round or in the next one, and that nobody has read."""
        first, current = self.cfg.network["first_cutoff"], season(round_, self.cfg.p)
        due = {n for s in (current, current + 1) for n in snapshot_blocks(s, first, self.cfg.p) if 0 < n <= head}
        return sorted(number for number in due if self.store.get_snapshot(number) is None)

    # --- Arrow 3: collecting -> listed | void ---

    def _to_listed(self, round_: int) -> str:
        row = self.store.get_round(round_)
        assert row is not None
        cut = int(row["cutoff_block"])
        head = self.chain.head()
        p = self._rules(round_).p
        list_blk, deadline = cut + p["list_block"], cut + p["list_deadline_block"]
        if self.cfg.is_list_maker:
            if head.number <= deadline:
                self._process_openings(round_, head.number)
            return self._list_maker_lists(round_, cut, list_blk, deadline, head.number)
        return self._follower_lists(round_, deadline, head.number)

    def _read_preferences(self, round_: int, cut: int, end: int) -> int:
        """Enter what the final blocks before `end` say, in the round that ends at `cut`. How many are still missing?

        A public endpoint answers once in a second, so a whole round takes two hours. Therefore blocks are read as they
        become final, a call ends after READ_SECONDS, and what is stored is the log up to the end of some block: a gap
        would drop remarks, and a later start goes on behind it.
        """
        existing, read = self.store.preferences_all(), self.store.remarks_read()
        if read is None:  # a new validator, or one whose database is from before this progress was kept
            read = max(cut - self.cfg.p["round_blocks"], existing[-1]["block"] + 1 if existing else 1) - 1
        log = Log(self.cfg.network, self.cfg.p, existing)
        began, start, head = self.elapsed(), read, self.chain.head().number
        try:
            while read + 1 < end and self.elapsed() < began + READ_SECONDS:
                quiet = read + 1 < head - OLD_BLOCKS and not self.chain.has_remark(read + 1)
                rows = [] if quiet else log.take_remarks(self.chain, self._block(read + 1))
                with self.store.tx():
                    for row in rows:
                        self.store.append_preference(row)
                    if rows:
                        self.store.log_event(round_, "engine", "preferences_logged", {"count": len(rows)})
                    self.store.save_remarks_read(read + 1)
                read += 1
        finally:  # The alert has to name them above all when the endpoints refuse to go on.
            missing = max(end - read - 1, 0)
            if missing:  # The rounds after this one, up to now, have to be read as well.
                seconds = (head - read) * (self.elapsed() - began) / max(read - start, 1)
                self.unread = max(self.unread, (head - read, int(seconds)))
        return missing

    def _opens(self, row: dict) -> int:
        return row["cutoff_round"] + self.cfg.rules_by_hash[row["rules"]]["sealed_rounds"]

    def _paused(self, round_: int) -> dict[str, dict]:
        """The domains that run no code from outside in a round. The block in which its lists close decides."""
        closes = self._next_lists(round_ - 1)
        return paused(self.cfg.pauses(), self.cfg.network_name, closes)

    def _held(self, round_: int, c: dict) -> bool:
        """Whether a pause keeps the code of an entry from running. The entry waits, as one that nobody has read.

        A domain with candidates went on: a correction may ask after a pause that came when the lists had closed."""
        went_on = set()
        if "candidates" in self._manifest(round_):
            went_on = {row["domain"] for row in json.loads(self._get_round_doc(round_, "candidates"))}
        return any(name[0] in c["domains"] for name in self._paused(round_).keys() - went_on)

    def _review_openings(self, round_: int) -> bool:
        for c in self._listed_entries(round_).values():
            if self._opens(c) > round_:
                continue
            if c["state"] in ("committed", "readable"):
                # Our own network or the drand relay failed. No miner is blamed for that.
                return False
            if c["state"] == "fetched" and c["manifest"] in self.cfg.reviewed:
                self._admit_fetched(round_, c)
            if c["state"] == "admitted" and c["charged_bytes"] is None:  # We caught up the round of its admission.
                if self._held(round_, c):
                    c.update(state="fetched")
                    self.store.save_commitment(**c)
                    continue
                modules = self._modules(self._bundle_folder(self._bundle_of(c)), c["manifest"])
                if not self._measure_charge(round_, c, modules):
                    return False
        return True

    def _bundle_of(self, c: dict) -> dict:
        """What `_bundle_folder` needs to find the files of an entry."""
        bundle = self.store.get_bundle(c["manifest"]) or {}
        return c | {"entry": f"{c['hotkey']}:{c['block']}", "mirror": bundle.get("mirror_url")}

    def _list_maker_lists(self, round_: int, cut: int, list_blk: int, deadline: int, head_num: int) -> str:
        if head_num < list_blk:
            return "collecting"
        if "candidates" not in self._manifest(round_):
            if head_num > deadline:  # Too late for a list. If ours is on chain, then our database is new or old.
                return self._follower_lists(round_, deadline, head_num)
            if not self._review_openings(round_):
                return "collecting"
            from .sources.tasks import Stumbles

            stumbles = Stumbles()
            feed = self.source_feed(self._block(cut).time, self._block(list_blk).time, stumbles)
            self._note_stumbles(round_, "list", stumbles.rows())
            held = self._paused(round_)
            if held:
                with self.store.tx():
                    self.store.log_event(round_, "engine", "paused", held)
            # A domain without candidates gets no task, so no code runs for it and its state stays as it is.
            cands = sorted(
                (row for row in feed if row["domain"] not in held),
                key=lambda r: tuple(r[k] for k in ORDER["candidates"]),
            )
            bundles = self._build_bundles_list(round_)
            self._publish_bundles(bundles)  # The publisher signs what is frozen, and that has to be served.
            self._freeze(
                round_,
                "collecting",
                {"candidates": dump("candidates", cands), "bundles": dump("bundles", bundles)},
            )
        cands_raw = self._get_round_doc(round_, "candidates")
        bundles_raw = self._get_round_doc(round_, "bundles")
        c_hash, b_hash = digest("candidates", cands_raw), digest("bundles", bundles_raw)
        self._publish_bundles(json.loads(bundles_raw))  # Nothing is promised on chain that cannot be served.
        text = write_text("l", round_, c_hash, b_hash)
        landed = self.outbox.commit(text, deadline)
        if landed is None or landed > deadline or landed >= cut + self.cfg.p["round_blocks"]:
            return self._follower_lists(round_, deadline, self.chain.head().number)
        self.peers.put_list(round_, "candidates", cands_raw)
        self.peers.put_list(round_, "bundles", bundles_raw)
        with self.store.tx():
            for cand in json.loads(cands_raw):
                self.store.save_candidate(cand)
            self.store.save_round(round_, "listed", candidates_hash=c_hash, bundles_hash=b_hash)
            self.store.log_event(
                round_, "engine", "lists_committed", {"block": landed, "candidates": c_hash, "bundles": b_hash}
            )
        return "listed"

    def _follower_lists(self, round_: int, deadline: int, head_num: int, *, judge: bool = True) -> str:
        if head_num < deadline:
            return "collecting"
        found = self._standing("l", round_)
        if found is None:
            return self._publish(round_, "I_LIST")
        blk, c_hash, b_hash = found
        cands_raw, cands = self._maker_list(round_, "candidates", c_hash)
        bundles_raw, bundles = self._maker_list(round_, "bundles", b_hash)
        if judge and (wrong := self._paused(round_).keys() & {row["domain"] for row in cands}):
            raise Refused("C_MISMATCH", f"{', '.join(sorted(wrong))} is paused, and the list has candidates of it")
        unseen = self._verify_bundles_cover_chain(round_, bundles, judge)
        state_blob = self._put_round_docs(round_, {"candidates": cands_raw, "bundles": bundles_raw})
        with self.store.tx():
            for cand in cands:
                self.store.save_candidate(cand)
            self._sync_bundles_from_list(bundles)
            for entry, code in unseen.items():  # A person has to look at each of these.
                self.store.log_event(round_, "engine", "unconfirmed", {"code": code, "entry": entry})
            self.store.save_round(round_, "listed", candidates_hash=c_hash, bundles_hash=b_hash, state_blob=state_blob)
            self.store.log_event(
                round_,
                "engine",
                "lists_verified",
                {"block": blk, "candidates": c_hash, "bundles": b_hash, "refused_by_maker": unseen},
            )
        return "listed"

    def _block(self, number: int) -> Block:
        """A final block. Its hash and time are state too, so they are kept."""
        if kept := self.store.get_block(number):
            return Block(*kept)
        found = self.chain.block(number)
        with self.store.tx():
            self.store.save_block(found.number, found.hash, found.time)
        return found

    def _row_at(self, hotkey: str, at: int) -> dict | None:
        """The commitment of a hotkey as it stood at the end of a final block.

        The newest one stood there already if it is old enough, and every node can say that. Otherwise it takes a node
        that still has the state. One that has thrown it away says so (I_CHAIN), which is not the same as no commitment.
        """
        head = self.chain.head()
        if head.number < at:  # An endpoint that is behind would leave the answer to the other one.
            raise Refused("I_CHAIN", f"block {at} is not final on every endpoint")
        row = next((row for row in self.chain.commitments(head) if row["hotkey"] == hotkey), None)
        if head.number == at or (row and row["block"] <= at):
            return row
        return next((row for row in self.chain.commitments(self._block(at)) if row["hotkey"] == hotkey), None)

    def _standing(self, letter: str, round_: int) -> list | None:
        """[block, *hashes] of the text of the list maker that counts: the one that stands at the block which the
        rules name for it (TEXT_BLOCK). Read once, then kept.

        Until then its signer can replace it, and two validators that look at different blocks would judge different
        rounds. So no other read decides anything. An earlier one may start work, which is lost if this one differs.
        """
        if self.cfg.list_maker_hotkey not in self._listed(round_):
            return None
        name, row = f"text_{letter}", self.store.get_round(round_)
        if name not in self._manifest(round_):
            assert row is not None
            at = row["cutoff_block"] + self._rules(round_).p[TEXT_BLOCK[letter]]
            found = self._find_validator_text(self.cfg.list_maker_hotkey, letter, round_, at)
            self._freeze(round_, row["state"], {name: encode(found)})
        return json.loads(self._get_round_doc(round_, name))

    def _read_in_time(self) -> None:
        """Keep what the chain shows at the blocks that decide, as soon as they are final.

        Jobs take hours, and so may a source. Most nodes forget the state after about an hour. What cannot be read
        here is asked again by the step that needs it, and that one says so.
        """
        head = self.chain.head().number
        now = round_of(head, self.cfg.network["first_cutoff"], self.cfg.p)
        for number in self._missing_snapshots(now, head):
            with suppress(Refused):
                snap = read_snapshot(self.chain, number)
                with self.store.tx():
                    self.store.save_snapshot(*snap["block"], snap["stakes"])
                    self.store.log_event(now, "chain", "stake_snapshot", {"block": number, "hash": snap["block"][1]})
        for row in self.store.rounds_all()[-3:]:
            waits = row["state"] in ("collecting", "listed", "selected", "running", "compared")
            if waits or (row["own_judged"] and row["state"] in ("scored", "published", "weighed")):
                self._keep_what_decides(row, head)
            if row["state"] == "published":
                with suppress(Refused):
                    self._to_weighed(row["number"])

    def _keep_what_decides(self, row: dict, head: int) -> None:
        number, p = row["number"], self._rules(row["number"]).p
        reads = {
            "open_blocks": lambda: self._block(row["cutoff_block"] + p["open_blocks"]),
            "list_block": lambda: self._block(row["cutoff_block"] + p["list_block"]),
            "list_deadline_block": lambda: self._standing("l", number),
            "round_blocks": lambda: self._block(row["cutoff_block"] + p["round_blocks"]),
            "start_block": lambda: self._standing("t", number),
            "plan_block": lambda: self._at_plan(number),
            "publish_block": lambda: self._final_texts(number),
        }
        with suppress(Refused):
            self._hear(number, head)
        for name, read in reads.items():
            if head >= row["cutoff_block"] + p[name]:
                with suppress(Refused):
                    read()

    def _counted_tasks(self, round_: int) -> str | None:
        found = self._standing("t", round_)
        return found[1] if found else None

    def _without_tasks(self, round_: int) -> str:
        """Without a text that counts the round is void for everybody. With one, only we do not have its tasks."""
        if self._counted_tasks(round_) is None:
            return self._publish(round_, "I_LIST")
        return self._missed(round_, "I_LIST")

    def _maker_list(self, round_: int, kind: str, stated: str) -> tuple[bytes, Any]:
        raw = self.peers.get_list(round_, kind, stated)
        try:
            return raw, load(kind, raw, self.cfg.p["max_round_file_bytes"])
        except ValueError as error:
            raise Refused("F_HASH", f"{kind}.json of the list maker: {error}") from error

    def _find_validator_text(self, hotkey: str, letter: str, round_: int, at: int) -> list | None:
        """[block, *hashes] of a text that stands at a block."""
        if (row := self._row_at(hotkey, at)) is None or (text := self._text_in(row, letter, round_)) is None:
            return None
        return [row["block"], *text[2:]]

    @staticmethod
    def _text_in(row: dict, letter: str, round_: int) -> tuple | None:
        for kind, data, _ in row["fields"]:
            if kind != "raw":
                continue
            try:
                parsed = read_text(bytes.fromhex(data).decode())
            except ValueError, Refused:
                continue
            if parsed[0] == letter and parsed[1] == round_:
                return parsed
        return None

    def _listed_entries(self, round_: int) -> dict[str, dict]:
        """A void round does not consume entries. Keep them until their first counted opening."""
        previous = self._previous_contest_state(round_)
        counted = -1 if previous["round"] is None else previous["round"]
        active = self._active_entries_in_state(previous)
        entries = {}
        for c in self.store.all_commitments():
            entry = f"{c['hotkey']}:{c['block']}"
            if c["cutoff_round"] <= round_ and (self._opens(c) > counted or entry in active):
                entries[entry] = c
        return entries

    def _verify_bundles_cover_chain(self, round_: int, bundles: list[dict], judge: bool = True) -> dict[str, str]:
        """Rebuild all that the chain shows. Returns {entry: code} for what rests on the word of the list maker: its own
        refusals, and an entry that has opened and still waits for its approval (`fetched`).

        Whoever catches up does not `judge` the round and runs no code of a miner, so it checks no module either.
        """
        expected = self._listed_entries(round_)
        if sorted(expected) != sorted(row["entry"] for row in bundles):
            raise Refused("C_MISMATCH", "bundle list omits or adds a commitment")
        identity = itemgetter("block", "block_hash", "cutoff_round", "hotkey", "rules", "team")
        status = itemgetter("domains", "manifest", "reason", "state")
        unseen = {}
        for row in bundles:
            c = expected[row["entry"]]
            if identity(row) != identity(c):
                raise Refused("C_MISMATCH", "commitment changed")
            if row["state"] != "admitted" and (row["charged_bytes"], row["mirror"]) != (None, None):
                raise Refused("C_MISMATCH", "charge or mirror of a bundle that is not admitted")
            if self._opens(c) > round_ or c["state"] == "refused":
                if status(row) != status(c):
                    raise Refused("C_MISMATCH", "sealed or refused commitment changed")
            elif self._check_opened(round_ if judge else None, c, row):
                unseen[row["entry"]] = row["reason"] or row["state"]
        return unseen

    def _check_opened(self, round_: int | None, c: dict, row: dict) -> bool:
        """Whether the row rests on the word of the list maker."""
        code, opened = self._reopen(c)
        if opened != (row["domains"], row["manifest"]):
            raise Refused("C_MISMATCH", "list differs from opened claim")
        if code:
            if (row["state"], row["reason"]) != ("refused", code):
                raise Refused("C_MISMATCH", f"the chain gives {code}, the list {row['reason']}")
            return False
        if row["state"] == "refused":
            if (row["reason"] or "")[:2] not in ("F_", "B_") and row["reason"] not in {*HOST_CODES, *ENDS}:
                raise Refused("C_MISMATCH", f"{row['reason']} ends no entry")
            return True
        if row["state"] not in ("fetched", "admitted") or row["reason"] is not None:
            raise Refused("C_MISMATCH", "entry did not open")
        if row["state"] == "admitted":
            self._check_admission(round_, c, row)
        return row["state"] == "fetched"

    def _reopen(self, c: dict) -> tuple[str | None, tuple]:
        """The code against an opened entry, if any, with its domains and manifest."""
        if c["state"] != "committed":
            return None, (c["domains"], c["manifest"])
        try:
            opened = self._claim(c, self.chain.head().number)
        except Refused as error:
            if error.code == "I_CHAIN":
                raise
            return error.code, (None, None)
        if opened is None:
            raise Refused("I_CHAIN", "the pulse of a seal is not there yet")
        return None, opened[:2]

    def _check_admission(self, round_: int | None, c: dict, row: dict) -> None:
        net, manifest = self.cfg.network, row["manifest"]
        expected = mirror_url(net, manifest) if "mirror" in net else None
        if row["mirror"] != expected or row["charged_bytes"] is None:
            raise Refused("C_MISMATCH", "invalid mirror or missing unpacker charge")
        if round_ is None or self._held(round_, row):
            return
        modules, charge = self._bundle_files(row)
        c.update(domains=row["domains"], manifest=manifest)
        if not self._measure_charge(round_, c, modules):
            return  # The jobs decide, as for any result that differs.
        if c["charged_bytes"] != charge:
            raise Refused("C_MISMATCH", "wrong unpacker charge")

    def _measure_charge(self, round_: int, c: dict, modules: dict[str, File]) -> bool:
        """Measure what an admitted entry pays for its unpacker, once. False if only this machine cannot do it."""
        if c["charged_bytes"] is not None:
            return True
        p, entry = self.cfg.rules_by_hash[c["rules"]], f"{c['hotkey']}:{c['block']}"
        check = self._check_bundle(round_, entry, modules, p)
        if check["code"] in HOST_CODES:
            with self.store.tx():
                self.store.log_event(round_, "engine", "check_differs", {"code": check["code"], "entry": entry})
            return False
        if check["code"] != "ok":
            raise Refused(check["code"], "admitted bundle failed local checks")
        c.update(charged_bytes=unpacker_share(check["compressed"], p))
        pack, unpack = modules["pack.wasm"].sha256, modules["unpack.wasm"].sha256
        with self.store.tx():
            self.store.save_commitment(**c)
            row = c["manifest"], c["hotkey"], c["domains"], {}, {}, check, "admitted"
            self.store.save_bundle(*row, pack_sha256=pack, unpack_sha256=unpack)
            same = [(other["block"], other["hotkey"]) for other in self.store.entries_with_modules(pack, unpack)]
            if len({hotkey for _, hotkey in same}) > 1:
                # No refusal: a list maker that caught up may lack the modules of the first entry through no fault.
                block, copier = max(same)
                self.store.log_event(round_, "engine", "unconfirmed", {"code": "B_KNOWN", "entry": f"{copier}:{block}"})
        return True

    def _sync_bundles_from_list(self, bundles: list[dict]) -> None:
        """Keep all but the charge. The word of the list maker is no measurement, and would later be compared with itself."""
        for row in bundles:
            self.store.save_commitment(
                row["hotkey"],
                row["block"],
                row["block_hash"],
                row["cutoff_round"],
                [],
                row["state"],
                row["rules"],
                reason=row["reason"],
                domains=row["domains"],
                manifest=row["manifest"],
                base=row["mirror"],
                team=row["team"],
            )
            if row["manifest"] and row["domains"] and row["state"] in ("fetched", "admitted"):
                self.store.save_bundle(
                    row["manifest"],
                    row["hotkey"],
                    row["domains"],
                    {},
                    {},
                    {},
                    row["state"],
                    mirror_url=row["mirror"],
                    reason=row["reason"],
                )

    def _process_openings(self, round_: int, head_num: int) -> None:
        """Judge every opening by the block of its deadline, however late we look, until the list is due.

        No miner is charged for our own network failing.
        """
        due = [
            c
            for c in self.store.all_commitments()
            if c["state"] in ("committed", "readable") and self._opens(c) <= round_
        ]
        if not due:
            return
        fq = self._get_fetch_queue()
        # If the pulse of one claim cannot be had, the others do not wait for it.
        unknown = [e for c in due if c["state"] == "committed" and (e := self._open_one(c, round_, head_num, fq))]
        result = fq.step(head_num, now=self.clock())
        if result.network_fault:
            with self.store.tx():
                self.store.log_event(round_, "fetch", "network_fault", {"block": head_num})
        for c in due:
            if c["state"] != "readable":
                continue
            status = result.states.get(f"{c['hotkey']}:{c['block']}")
            if status is None:
                continue
            if status.state == "fetched":
                self._admit_fetched(round_, c)
            elif status.state in ("unreachable", "invalid"):
                self._refuse(round_, c, status.reason)
        if unknown:
            raise unknown[0]

    def _claim(self, c: dict, head: int) -> tuple | None:
        p = self.cfg.rules_by_hash[c["rules"]]
        cut = cutoff_block(self._opens(c), self.cfg.network["first_cutoff"], self.cfg.p)
        deadline = cut + p["open_blocks"]
        at = self.chain.block(head) if head < deadline else self._block(deadline)
        content = None
        drand_round = c["fields"][0][2]
        if drand_time(drand_round) <= at.time:
            sig = self.chain.signature(drand_round)
            if sig is None:
                return
            content = open_seal(c["fields"][0][1], drand_round, sig)
        elif at.number < deadline:
            return
        _, domains, manifest, _, base = open_claim(content, drand_round, at.time, c["hotkey"], p)
        return domains, manifest, base, deadline

    def _open_one(self, c: dict, round_: int, head: int, fq: Any) -> Refused | None:
        """Read one claim, or return why nobody can tell yet what it says."""
        entry = f"{c['hotkey']}:{c['block']}"
        try:
            claim = self._claim(c, head)
        except Refused as err:
            if err.code == "I_CHAIN":
                return err
            self._refuse(round_, c, err.code)
            return None
        if claim is None:
            return None
        domains, manifest, base, deadline = claim
        fq.add(Claim(entry, domains, manifest, c["hotkey"], base, deadline))
        opening = cutoff_block(self._opens(c), self.cfg.network["first_cutoff"], self.cfg.p)
        pulse = c["fields"][0][2]
        actual = self._block(opening).time
        observed = {
            "drand_round": pulse,
            "early_seconds": max(0, actual - drand_time(pulse)),
            "entry": entry,
            "manifest": manifest,
            "opening_block": opening,
            "opening_time": actual,
        }
        with self.store.tx():
            c.update(state="readable", domains=domains, manifest=manifest, base=base)
            self.store.save_commitment(**c)
            self.store.log_event(round_, "engine", "claim_opened", observed)

    def _refuse(self, round_: int | None, c: dict, code: str) -> None:
        with self.store.tx():
            c.update(state="refused", reason=code)
            self.store.save_commitment(**c)
            self.store.log_event(round_, "engine", code, {"entry": f"{c['hotkey']}:{c['block']}"})

    def _check_modules(self, modules: dict, p: dict) -> dict:
        with tempfile.TemporaryDirectory(prefix="nomon-check-") as work:
            return self.codec_checker(self.runner, modules, Path(work), p, without_jail=self.cfg.without_jail)

    def _check_bundle(self, round_: int, entry: str, modules: dict, p: dict) -> dict:
        """The host may fail as often as in a job (SBX-07). Then it is the module, if our own start line still passes."""
        for attempt in range(1, MAX_HOST_ATTEMPTS + 1):
            with self.cfg.host_lock if attempt == MAX_HOST_ATTEMPTS else nullcontext():
                checked = self._check_modules(modules, p)
            if checked["code"] not in HOST_CODES:
                return checked
            with self.store.tx():
                detail = {"attempt": attempt, "entry": entry, "kind": "check"}
                self.store.log_event(round_, "runner", checked["code"], detail)
        ours, _ = self._bundle_files(next(iter(self.cfg.start_bundles.values())))
        if self._check_modules(ours, self.cfg.p)["code"] != "ok":
            raise Refused(checked["code"], "this machine cannot check our own start line either")
        return checked

    def _admit_fetched(self, round_: int, c: dict) -> None:
        manifest, hotkey = c["manifest"], c["hotkey"]
        p = self.cfg.rules_by_hash[c["rules"]]
        folder = self.cfg.private_bundles / manifest
        doc, _ = _read_bundle(folder, c["domains"], manifest, hotkey, p)
        files = doc["files"]
        modules = {name: File(folder / name, **files[name]) for name in ("pack.wasm", "unpack.wasm")}
        pack, unpack = modules["pack.wasm"].sha256, modules["unpack.wasm"].sha256
        # The seal decides which entry is the copy, and neither the order in which a person reads them nor the faster
        # host. Entries that open together are all here before the list of their round is fixed.
        for other in self.store.entries_with_modules(pack, unpack):
            if other["hotkey"] == hotkey:
                continue
            if (other["block"], other["hotkey"]) < (c["block"], hotkey):
                self._refuse(round_, c, "B_KNOWN")
                return
            self._refuse(round_, other, "B_KNOWN")
        state, checked, charged, url = "fetched", {}, None, None
        if manifest in self.cfg.reviewed and not self._held(round_, c):
            checked = self._check_bundle(round_, f"{hotkey}:{c['block']}", modules, p)
            if checked["code"] != "ok":
                self._refuse(round_, c, checked["code"])
                return
            charged = unpacker_share(checked["compressed"], p)
            state = "admitted"
            if "mirror" in self.cfg.network:
                url = mirror_url(self.cfg.network, manifest)
        with self.store.tx():
            self.store.save_bundle(
                manifest,
                hotkey,
                c["domains"],
                files,
                {k: v["size"] for k, v in files.items()},
                checked,
                state,
                mirror_url=url,
                pack_sha256=pack,
                unpack_sha256=unpack,
                terms=doc["terms"],
            )
            c.update(state=state, charged_bytes=charged)
            self.store.save_commitment(**c)
            self.store.log_event(
                round_, "engine", f"bundle_{state}", {"entry": f"{hotkey}:{c['block']}", "charged_bytes": charged}
            )

    def _publish_bundles(self, rows: list[dict]) -> None:
        for row in rows:
            if row["state"] != "admitted":
                continue
            manifest = row["manifest"]
            dest = self.cfg.public_mirror / "bundles" / manifest
            if not dest.is_dir():
                dest = mirror_bundle(
                    self._bundle_folder(row).parent,  # If our disk has lost it, another validator still serves it.
                    self.cfg.public_mirror,
                    manifest,
                    row["domains"],
                    row["hotkey"],
                    self.cfg.p,
                )
            self.peers.bundles[manifest] = dest

    def disqualify_record(self, entry_id: str, reason: str) -> None:
        """Only listed reasons can take a record out of service."""
        if reason not in ENDS:
            raise ValueError(f"{reason!r} cannot end a record; allowed: {ENDS}")
        for c in self.store.all_commitments():
            if f"{c['hotkey']}:{c['block']}" == entry_id:
                self._refuse(None, c, reason)
                return
        raise KeyError(f"unknown entry {entry_id!r}")

    def _active_entries_in_state(self, state: dict) -> set[str]:
        active: set[str] = set()
        for dom in state.get("domains", {}).values():
            for e in dom.get("entries", ()):
                active.add(e["entry"])
            for codec in dom.get("line", ())[1:]:
                active.add(codec["entry"])
        return active

    def _build_bundles_list(self, round_: int) -> list[dict]:
        rows = []
        for entry, c in self._listed_entries(round_).items():
            bundle = self.store.get_bundle(c["manifest"]) if c["state"] == "admitted" else None
            fields = {
                k: c[k]
                for k in (
                    "block",
                    "block_hash",
                    "cutoff_round",
                    "domains",
                    "hotkey",
                    "manifest",
                    "reason",
                    "rules",
                    "state",
                    "team",
                )
            }
            rows.append(
                fields
                | {
                    "entry": entry,
                    "charged_bytes": c["charged_bytes"] if bundle else None,
                    "mirror": bundle["mirror_url"] if bundle else None,
                    "v": 1,
                }
            )
        return sorted(rows, key=lambda r: tuple(r[k] for k in ORDER["bundles"]))

    # --- Arrow 4: listed -> selected | missed ---

    def _to_selected(self, round_: int) -> str:
        row = self.store.get_round(round_)
        assert row is not None
        cut = int(row["cutoff_block"])
        sel_blk = cut + self.cfg.p["round_blocks"]
        start_blk = cut + self._rules(round_).p["start_block"]
        if self.chain.head().number < sel_blk:
            return "listed"
        # A draw may take an hour. The next round has its cutoff at this block, and most nodes forget that state by then.
        with suppress(Refused, Unfinished, OldRelease):
            if (self.store.get_round(round_ + 1) or {"state": self._to_open(round_ + 1)})["state"] == "open":
                self._to_collecting(round_ + 1)
        sel, cutoff = self._block(sel_blk), self._block(cut)
        if self.cfg.is_list_maker:
            return self._list_maker_select(round_, sel, cutoff, start_blk)
        if self.cfg.validator_hotkey not in self._listed(round_):  # We do not count yet, and catch this round up.
            return self._missed(round_, "I_CHAIN")
        return self._follower_select(round_, sel, cutoff, start_blk)

    def _list_maker_select(self, round_: int, sel: Any, cutoff: Any, start_blk: int) -> str:
        if "tasks" not in self._manifest(round_):
            head, row = self.chain.head().number, self.store.get_round(round_) or {}
            if head > start_blk:
                return self._without_tasks(round_)
            found = self._standing("l", round_)
            if found is None or found[1:] != [row["candidates_hash"], row["bundles_hash"]]:
                deadline = int(row["cutoff_block"]) + self._rules(round_).p["list_deadline_block"]
                return self._follower_lists(round_, deadline, head)  # Another program with our key wrote that text.
            try:
                drawn = self._draw(round_, sel, cutoff, start_blk)
            except Refused:
                return "listed"
            if drawn is None:
                return "listed"
            self._freeze(round_, "listed", {"tasks": drawn})
        tasks_raw = self._get_round_doc(round_, "tasks")
        tasks_doc = load("tasks", tasks_raw, self.cfg.p["max_round_file_bytes"])
        t_hash = digest("tasks", tasks_raw)
        landed = self.outbox.commit(write_text("t", round_, t_hash), start_blk)
        if landed is None or landed > start_blk:
            return self._without_tasks(round_)
        self.peers.put_list(round_, "tasks", tasks_raw)
        with self.store.tx():
            for t in tasks_doc["tasks"]:
                self.store.save_task(round_, t)
            self.store.save_round(
                round_,
                "selected",
                selection_block=sel.number,
                selection_hash=sel.hash,
                tasks_hash=t_hash,
            )
            self.store.log_event(
                round_, "engine", "tasks_selected", {"block": landed, "count": len(tasks_doc["tasks"]), "hash": t_hash}
            )
        return "selected"

    def _follower_select(self, round_: int, sel: Any, cutoff: Any, start_blk: int) -> str:
        head_num = self.chain.head().number
        if head_num < start_blk:
            found = self._find_validator_text(self.cfg.list_maker_hotkey, "t", round_, head_num)
        else:
            found = self._standing("t", round_)
        if found is None:
            return self._publish(round_, "I_LIST") if head_num > start_blk else "listed"
        blk, t_hash = found
        end = self._end(round_)  # After this block no result would count any more.
        try:
            tasks_raw, tasks_doc = self._maker_list(round_, "tasks", t_hash)
            if self._draw(round_, sel, cutoff, end, tasks_raw) is None:
                return "listed"
        except Refused as err:
            if head_num < end:
                return "listed"
            return self._missed(round_, err.code)
        state_blob = self._put_round_docs(round_, {"tasks": tasks_raw})
        with self.store.tx():
            for t in tasks_doc["tasks"]:
                self.store.save_task(round_, t)
            self.store.save_round(
                round_,
                "selected",
                selection_block=sel.number,
                selection_hash=sel.hash,
                tasks_hash=t_hash,
                state_blob=state_blob,
            )
            self.store.log_event(
                round_, "engine", "tasks_verified", {"block": blk, "count": len(tasks_doc["tasks"]), "hash": t_hash}
            )
        return "selected"

    def _end(self, round_: int) -> int:
        """The block after which no result of a round counts any more."""
        p = self._rules(round_).p
        return cutoff_block(round_, self.cfg.network["first_cutoff"], p) + p["publish_block"]

    def _next_lists(self, round_: int) -> int:
        """The block at which the lists of the next round need this one. A slow host may repeat its jobs until then."""
        p = self._rules(round_ + 1).p
        return cutoff_block(round_ + 1, self.cfg.network["first_cutoff"], p) + p["list_block"]

    def _may_try(self, round_: int, end: int) -> bool:
        """Leave the sources some time between two tries for a round, but make the last one at the block `end`."""
        head = self.chain.head().number
        if head < min(self.next_try.get(round_, 0), end):
            return False
        p = self._rules(round_).p
        self.next_try[round_] = head + (p["start_block"] - p["round_blocks"]) // 10
        return True

    def _draw(self, round_: int, sel: Any, cutoff: Any, end: int, stated: bytes | None = None) -> bytes | None:
        """Make the tasks from the sources and store their trees. None if it is too early for another try.

        A file may come back, and a source or our own network too, so only the block `end` ends the draw.
        """
        if not self._may_try(round_, end):
            return None
        self.downloads = self.downloads.with_name(str(round_))
        for kept in self.downloads.parent.glob("*"):  # The round before may still be waiting for its publication.
            if kept.name not in (str(round_), str(round_ - 1)):
                shutil.rmtree(kept, ignore_errors=True)
        cands = json.loads(self._get_round_doc(round_, "candidates"))
        try:
            with tempfile.TemporaryDirectory(prefix="nomon-sel-") as work_str:
                work = Path(work_str) / "draw"
                selected = self.task_selector(cands, sel.hash, cutoff.time, work, self._rules(round_).p)
                self._note_stumbles(round_, "draw", selected["stumbles"])
                if stated not in (None, selected["bytes"]):
                    # Our line may be slow. What has come is right, so the next try goes on from it.
                    for late in (one for one in selected["gone"] if not one["answered"]):
                        raise Refused("F_UNREACHABLE", f"no answer in time for {late['project']}: {late['why']}")
                    for odd in selected["stumbles"]:
                        raise Refused("T_FORMAT", f"the list maker's tasks are others, and here {odd['example']}")
                    raise Refused("T_GONE", "a file that the list maker had cannot be had here")
                self._store_task_trees(selected["tasks"]["tasks"], work)
        except Refused as err:
            if err.code != "F_UNREACHABLE":  # One of the kept files may be the wrong one.
                shutil.rmtree(self.downloads, ignore_errors=True)
            with self.store.tx():
                self.store.log_event(round_, "engine", err.code, {"state": "listed", "why": str(err)[:200]})
            raise
        return selected["bytes"]

    def _note_stumbles(self, round_: int, step: str, rows: list[dict]) -> None:
        """One event for each place in our code that stumbled, once in a round however often it is tried.

        A fault of ours looks like a poor day in the tasks. Here it has a name, and the metrics count it.
        """
        known = [(event["code"], event["detail"]) for event in self.store.reconstruct_round(round_)["events"]]
        with self.store.tx():
            for row in rows:
                code = "strange" if row["count"] < MANY_STUMBLES else "not_understood"
                event = "nothing_understood" if row["all"] else code, row | {"step": step}
                if event not in known:
                    self.store.log_event(round_, "sources", *event)

    def _store_task_trees(self, tasks: list[dict], work: Path) -> None:
        for t in tasks:
            slot = work / t["domain"] / f"{t['position']:04d}"
            for side in ("old", "new"):
                tree_file = slot / f"{side}.tree"
                sha, size = self.store.put_blob_file(tree_file)
                if sha != t[f"{side}_tree_sha256"] or size != t[f"{side}_tree_bytes"]:
                    raise Refused("F_HASH", f"task {t['domain']}:{t['index']} {side} tree hash mismatch")

    # --- Arrow 5: selected -> running ---

    def _to_running(self, round_: int) -> str:
        prev_state = self._previous_contest_state(round_)
        facts = self._facts(round_, [], [])
        todo = needed(prev_state, facts, self.cfg.rules_by_hash)
        scoring = self._rules(round_).scoring
        with self.store.tx():
            for job in todo:
                self.store.save_job(
                    round_, job["domain"], job["round"], job["index"], job["entry"], "task", "pending", 0, scoring
                )
            self.store.save_round(round_, "running")
            self.store.log_event(round_, "engine", "state_running", {"initial_jobs": len(todo)})
        return "running"

    # --- Arrow 6: running -> compared ---

    def _restore_trees(self, round_: int, tasks: list[tuple[int, dict]]) -> bool:
        """Fetch the files of earlier tasks, as (their round, task), that we lack because we only caught that round up.

        True if all are there. One that cannot be had does not keep the others from being stored.
        """
        lacking = [
            (number, task)
            for number, task in tasks
            if not all(self.store.blob_path(task[f"{side}_tree_sha256"]).is_file() for side in ("old", "new"))
        ]
        if not lacking:
            return True
        if not self._may_try(round_, self._end(round_)):
            return False
        whole = True
        for number, task in lacking:
            past = self.store.get_round(number)
            assert past is not None
            candidates = json.loads(self._get_round_doc(number, "candidates"))
            try:
                with tempfile.TemporaryDirectory(prefix="nomon-sel-") as work:
                    self.task_restorer(candidates, past["selection_hash"], task, Path(work), self._rules(number).p)
                    self._store_task_trees([task], Path(work))
            except Refused as error:
                whole = False
                detail = {"task": f"{number}:{task['domain']}:{task['index']}", "why": str(error)[:200]}
                with self.store.tx():
                    self.store.log_event(round_, "engine", error.code, detail)
        return whole

    def _without_files(self, round_: int, state: str) -> str:
        """A source may come back, so go on trying. After `publish_block` the round is caught up instead."""
        return state if self.chain.head().number < self._end(round_) else self._missed(round_, "F_UNREACHABLE")

    def _run_jobs(
        self, round_: int, repeated: dict, kept: dict[tuple, dict] | None = None
    ) -> tuple[list[dict], list[dict]] | None:
        """Ask the rule again after a repeat. A failed screening job can cancel all later batches.

        None while the files of a task are missing. A result in `kept` stands: a correction does not run it again.
        """
        kept = kept or {}
        prev_state = self._previous_contest_state(round_)
        facts = self._facts(round_, [], [])
        bundles, rows = facts["bundles"], facts["results"]
        entered = {row["entry"]: self.cfg.rules_by_hash[row["rules"]] for row in bundles}
        charges = {row["entry"]: row["charged_bytes"] for row in bundles}
        charges.update({f"start:{d}": row["charged_bytes"] for d, row in self.cfg.start_bundles.items()})
        task_lookup = self._task_lookup(round_)
        costs, done = {}, {}
        while todo := needed(prev_state, facts, self.cfg.rules_by_hash):
            wanted = {(job["round"], job["domain"]) for job in todo if JOB_KEY(job) not in kept}
            if not self._restore_trees(round_, [(key[0], t) for key, t in task_lookup.items() if key[:2] in wanted]):
                return None
            # Settle the rival's cost before calculating the challenger's saving.
            todo.sort(key=lambda j: (j["role"] == "challenger", JOB_KEY(j)))
            for job in todo:
                if self.elapsed() >= self.next_look:
                    self._read_in_time()
                    self.next_look = self.elapsed() + 10 * self.cfg.network["block_seconds"]
                key = JOB_KEY(job)
                rival = None if job["rival"] is None else costs[*key[:3], job["rival"]]
                # What a task can count for is part of the bet, so an entry keeps the cap of its cutoff.
                p = entered.get(job["entry"], self._rules(round_).p)
                if key in kept:
                    costs[key] = own = kept[key]["cost"]
                    rows.append(kept[key] | {"role": job["role"], "saving_ppm": saving(own, rival, p["cap_ppm"])})
                    continue
                task = task_lookup[key[:3]]
                kind = "rerun" if key in repeated else "task"
                report = self._execute_job(round_, job, task, bundles, kind)
                done[key] = report
                row = result_row(
                    job,
                    task["new_tree_sha256"],
                    charges[job["entry"]],
                    report["pack"],
                    report["unpack"],
                    p,
                    rival,
                )
                if repeated.get(key) == "X_UNSTABLE":
                    loss = saving(None, rival, p["cap_ppm"])
                    row |= dict.fromkeys(RESULT_NUMBERS) | {"code": "X_UNSTABLE", "saving_ppm": loss}
                costs[key] = row["cost"]
                rows.append(row)
        return sorted(rows, key=JOB_KEY), self._build_measured_rows(done)

    def _to_compared(self, round_: int) -> str:
        row, p = self.store.get_round(round_) or {}, self._rules(round_).p
        cut = int(row["cutoff_block"])
        early = self.chain.head().number < cut + p["start_block"]
        if not early and self._counted_tasks(round_) != row["tasks_hash"]:
            return self._without_tasks(round_)
        if "results" not in self._manifest(round_):
            done = self._run_jobs(round_, {})
            if done is None:
                return self._without_files(round_, "running")
            if early:
                return "running"  # The jobs are stored. The list maker could still replace its text.
            results, measured = done
            self._freeze(
                round_, "running", {"results": dump("results", results), "measured": dump("measured", measured)}
            )
        results_raw = self._get_round_doc(round_, "results")
        r_hash = digest("results", results_raw)
        seen_hash = tagged("seen", self.cfg.validator_hotkey, r_hash)
        landed = self.outbox.commit(write_text("s", round_, seen_hash), cut + p["publish_block"])
        if landed is None:
            return self._missed(round_, "I_CHAIN")
        with self.store.tx():
            self.store.save_round(round_, "compared", results_hash=r_hash)
            self.store.log_event(
                round_, "engine", "result_committed", {"block": landed, "results_hash": r_hash, "seen_hash": seen_hash}
            )
        return "compared"

    def _execute_job(self, round_: int, job: dict, task: dict, bundles: list[dict], kind: str) -> dict:
        """Resume at the first attempt that has no durable report. Rechecks use their own row."""
        key = (round_, job["domain"], job["round"], job["index"], job["entry"], kind)
        attempts, known = self.store.job_progress(key)
        codec = self._bundle_row(job["domain"], job["entry"], bundles)
        if known is not None:
            if known.get("manifest") == codec["manifest"]:
                return known
            attempts = 0
        rules = self._rules(round_)
        asked = {"manifest": codec["manifest"], "role": job["role"], "rival": job.get("rival")}
        if kind == "task" and (report := self._earlier_report(key, rules.scoring, codec["manifest"])):
            report |= asked
            with self.store.tx():
                self.store.save_job(*key, "done", 0, rules.scoring, result=report)
                self.store.log_event(round_, "runner", "result_kept", job)
            return report
        self.before_job()
        modules, charged = self._bundle_files(codec)
        old_f = File(self.store.blob_path(task["old_tree_sha256"]), task["old_tree_bytes"], task["old_tree_sha256"])
        new_f = File(self.store.blob_path(task["new_tree_sha256"]), task["new_tree_bytes"], task["new_tree_sha256"])
        for attempt in range(attempts + 1, MAX_HOST_ATTEMPTS + 1):
            alone = attempt == MAX_HOST_ATTEMPTS
            with (
                self.cfg.host_lock if alone else nullcontext(),
                tempfile.TemporaryDirectory(prefix="nomon-job-") as work,
            ):
                pack, unpack = self.job_runner(
                    self.runner,
                    modules,
                    old_f,
                    new_f,
                    Path(work),
                    rules.p,
                    without_jail=self.cfg.without_jail,
                )
            try:
                code = result_row(job, new_f.sha256, charged, pack, unpack, rules.p)["code"]
            except (ValueError, KeyError, TypeError) as error:
                raise CannotStart(f"job {job['entry']} has an invalid runner report") from error
            done = code not in HOST_CODES or alone
            report = {"pack": pack, "unpack": unpack} | asked
            with self.store.tx():
                self.store.save_job(
                    *key,
                    "done" if done else "retry",
                    attempt,
                    rules.scoring,
                    result=report if done else None,
                    fuel=pack.get("fuel"),
                    machine=pack.get("machine"),
                )
                self.store.log_event(round_, "runner", code, job | {"alone": alone, "attempt": attempt, "kind": kind})
            if done:
                return report
        raise RuntimeError("exhausted job has no stored result")

    def _earlier_report(self, key: tuple, scoring: int, manifest: str) -> dict | None:
        """A codec does the same whenever it runs, so what an earlier round found counts, if it was the codec's doing.
        The start line keeps its name when a release brings another one, so the hash of the manifest has to be the same."""
        for report in self.store.earlier_results(key, scoring):
            if (
                report.get("manifest") == manifest
                and not {(report[side] or {}).get("code") for side in ("pack", "unpack")} & HOST_CODES
            ):
                return report
        return None

    def _bundle_folder(self, row: dict) -> Path:
        manifest = row["manifest"]
        if manifest not in self.cfg.reviewed:
            raise Refused("I_LIST", f"review missing for {row['entry']}")
        public = self.cfg.public_mirror / "bundles" / manifest
        private = self.cfg.private_bundles / manifest
        for path in (public, private, self.peers.bundles.get(manifest)):
            if path and path.is_dir():
                return path
        if not row["mirror"]:
            raise Refused("F_UNREACHABLE", f"no copy of {manifest}")
        try:
            fetch_bundle(row["domains"], manifest, row["hotkey"], row["mirror"], self.cfg.private_bundles, self.cfg.p)
        except Refused as error:
            raise Refused(error.code, f"bundle {manifest} of {row['entry']}: {error}") from error
        return private

    def _bundle_row(self, domain: str, entry: str, bundles: list[dict]) -> dict:
        if entry == f"start:{domain}":
            return self.cfg.start_bundles[domain]
        return next(r for r in bundles if r["entry"] == entry)

    def _bundle_files(self, row: dict) -> tuple[dict[str, File], int]:
        folder = Path(row["dir"]) if "dir" in row else self._bundle_folder(row)
        return self._modules(folder, row["manifest"]), int(row["charged_bytes"])

    def _modules(self, folder: Path, manifest: str) -> dict[str, File]:
        limit = self.cfg.p["max_manifest_bytes"]
        raw = _read_regular(folder / "manifest.json", limit, "F_SIZE")
        if digest("manifest", raw) != manifest:
            raise Refused("F_HASH", "bundle changed after admission")
        files = load("manifest", raw, limit)["files"]
        return {n: File(folder / n, **files[n]) for n in ("pack.wasm", "unpack.wasm")}

    def _build_measured_rows(self, done: dict[tuple, dict]) -> list[dict]:
        rows = []
        for (tr, dom, ti, entry), rec in sorted(done.items()):
            pack, unpack = rec["pack"], rec["unpack"] or {}
            rows.append(
                {
                    "domain": dom,
                    "entry": entry,
                    "fuel_pack": pack.get("fuel"),
                    "fuel_unpack": unpack.get("fuel"),
                    "index": ti,
                    "machine": pack.get("machine") or self.runner.target,
                    "pack_ms": pack.get("run_ms"),
                    "pack_peak_bytes": pack.get("memory"),
                    "round": tr,
                    "unpack_ms": unpack.get("run_ms"),
                    "unpack_peak_bytes": unpack.get("memory"),
                    "v": 1,
                }
            )
        return rows

    # --- Arrow 7: compared -> scored ---

    def _to_scored(self, round_: int) -> str:
        row = self.store.get_round(round_)
        assert row is not None
        cut = int(row["cutoff_block"])
        plan_blk = cut + self._rules(round_).p["plan_block"]
        head = self.chain.head()
        if head.number < plan_blk:
            return "compared"
        texts = self._exchange(round_, row["results_hash"], head.number)
        if texts is None:
            return "compared"
        results_rows = json.loads(self._get_round_doc(round_, "results").decode())
        repeated = self._compare_peers(round_, results_rows, texts, head.number)
        if repeated is None:
            return "compared"
        measured = None
        if repeated:
            done = self._run_jobs(round_, repeated)
            if done is None:
                return self._without_files(round_, "compared")
            results_rows, measured = done
        facts = self._facts(round_, results_rows, self._at_plan(round_)["hotkeys"])
        docs = self._judge(facts, plan_blk)
        if measured is not None:
            docs["measured"] = measured
        self._store_judgement(round_, plan_blk, docs)
        return "scored"

    def _at_plan(self, round_: int) -> dict:
        """Who is registered at the plan block, and the owner of the subnet. Read once, then kept."""
        if "at_plan" not in self._manifest(round_):
            row = self.store.get_round(round_)
            assert row is not None
            at = self._block(row["cutoff_block"] + self._rules(round_).p["plan_block"])
            found = {"hotkeys": self.chain.hotkeys(at), "owner": self.chain.owner_hotkey(at)}
            self._freeze(round_, row["state"], {"at_plan": encode(found)})
        return json.loads(self._get_round_doc(round_, "at_plan"))

    def _judge(self, facts: dict, plan_blk: int) -> dict:
        """The same decision for a judged round and a checked replay."""
        number = facts["round"]
        state, rows = contest_step(self._previous_contest_state(number), facts, self.cfg.rules_by_hash)
        stakes, claims = self._resolve_season(number, season(number, self.cfg.p), facts["bundles"])
        plans = self._build_weight_plans(number, plan_blk, state, rows, facts["tasks"], claims, facts["registered"])
        docs = {
            "results": sorted(facts["results"], key=JOB_KEY),
            "evidence": state.pop("evidence"),
            "state": state,
            "records": rows,
            "weights": plans,
            "preferences": self._round_preferences(number),
        }
        if stakes is not None:
            docs["stakes"] = stakes
        return docs

    def _store_judgement(self, number: int, plan_blk: int, docs: dict, **extra: Any) -> None:
        raw = {name: dump(name, value) for name, value in docs.items()}
        state_blob = self._put_round_docs(number, raw)
        with self.store.tx():
            if "stakes" in docs:
                self.store.save_season(docs["stakes"]["season"], digest("stakes", raw["stakes"]), docs["stakes"])
            if "tasks" in docs:
                for task in docs["tasks"]["tasks"]:
                    self.store.save_task(number, task)
            self.store.save_evidence(number, docs["evidence"])
            for row in docs["records"]:
                self.store.append_record(row)
            weight_hash = digest("weights", raw["weights"])
            for plan in docs["weights"]:
                self.store.save_plan(number, plan["mechanism"], plan_blk, plan["version_key"], plan, weight_hash)
            self.store.save_round(
                number,
                "scored",
                plan_block=plan_blk,
                results_hash=digest("results", raw["results"]),
                state_blob=state_blob,
                **extra,
            )
            self.store.log_event(
                number, "engine", "state_scored", {"records": len(docs["records"]), "plan_block": plan_blk}
            )

    def _exchange(self, round_: int, own_hash: str, head: int) -> dict[str, str] | None:
        """The result texts of the others, once each has one or the time for it is over. None before that.

        Our results lie at a public address, so they are served only then (WGT-11). Whoever replaces its text after
        that is found by `_final_texts`.
        """
        end, me, texts = self._end(round_), self.cfg.validator_hotkey, {}
        for hotkey in (me, *others) if (others := self._others(round_)) else ():
            found = self._find_validator_text(hotkey, "s", round_, min(head, end))
            if found is not None:
                texts[hotkey] = found[1]
        if others and texts.pop(me, None) != tagged("seen", me, own_hash):
            raise Refused("I_CHAIN", "own result hash must be on chain before reading peer results")
        if head >= end:
            texts = self._final_texts(round_)
        elif len(texts) < len(others):
            return None
        served = self.cfg.results_dir / str(round_) / f"{own_hash}.json"
        if not served.is_file():
            raw = self._get_round_doc(round_, "results")
            self.peers.put_results(me, round_, own_hash, raw)
            atomic_write(served, raw)
        return texts

    def _others(self, round_: int) -> list[str]:
        return [hotkey for hotkey in self._listed(round_) if hotkey != self.cfg.validator_hotkey]

    def _final_texts(self, round_: int) -> dict[str, str]:
        """The result texts of the others that count. Read once after the end of their time, then kept.

        A validator that has replaced its text may have copied what the others had served by then. It counts as late.
        """
        if "texts" not in self._manifest(round_):
            row = self.store.get_round(round_)
            assert row is not None
            found = {hotkey: self._result_text(hotkey, round_) for hotkey in self._others(round_)}
            self._note_unclear(round_, found)
            self._freeze(
                round_, row["state"], {"texts": encode({hotkey: text for hotkey, text in found.items() if text})}
            )
        return json.loads(self._get_round_doc(round_, "texts"))

    def _note_unclear(self, round_: int, found: dict[str, str | None]) -> None:
        for hotkey in (hotkey for hotkey, text in found.items() if text == ""):
            with self.store.tx():
                self.store.log_event(round_, "engine", "unclear_results", {"validator": hotkey})

    def _compare_peers(self, round_: int, own_rows: list[dict], texts: dict[str, str], head: int) -> dict | None:
        own = {JOB_KEY(r): r for r in own_rows}
        repeated, ready = {}, True
        bundles = json.loads(self._get_round_doc(round_, "bundles").decode())
        task_lookup = self._task_lookup(round_)
        past_deadline = head >= self._end(round_) + EXCHANGE_BLOCKS
        for hk, seen_hash in texts.items():
            peer_rows = self._peer_results(hk, round_, seen_hash, past_deadline)
            if peer_rows is None:
                ready &= past_deadline
                continue
            for prow in peer_rows:
                mine = own.get(JOB_KEY(prow))
                if mine is None or JOB_OUTPUT(mine) == JOB_OUTPUT(prow):
                    continue
                # Offer all repeats before waiting for the peer to post theirs.
                ready &= self._resolve_disagreement(round_, hk, mine, prow, repeated, bundles, task_lookup, head)
        return repeated if ready else None

    def _peer_results(self, hotkey: str, round_: int, seen_hash: str, past_deadline: bool) -> list[dict] | None:
        """A file that is not what it should be counts as none. Otherwise one peer could stop every other validator."""
        try:
            raw = self.peers.get_results(hotkey, round_, seen_hash)
            return None if raw is None else load("results", raw, self.cfg.p["max_round_file_bytes"])
        except ValueError as error:
            if past_deadline:
                with self.store.tx():
                    detail = {"peer": hotkey, "why": str(error)[:200]}
                    self.store.log_event(round_, "engine", "peer_unreadable", detail)
            return None

    def _peer_rerun(self, hotkey: str, round_: int, key: tuple) -> dict | None:
        try:
            row = self.peers.get_rerun(hotkey, round_, key)
            if row is None:
                return None
            dump("results", [row])
        except ValueError:
            return None
        return row if JOB_KEY(row) == key else None

    def _resolve_disagreement(
        self,
        round_: int,
        peer_hotkey: str,
        mine: dict,
        peer: dict,
        decisions: dict[tuple, str],
        bundles: list[dict],
        task_lookup: dict,
        head: int,
    ) -> bool:
        task_key = mine["round"], mine["domain"], mine["index"]
        task = task_lookup[task_key]
        job = {k: mine[k] for k in ("domain", "entry", "index", "role", "round")}
        repeated = self._execute_job(round_, job, task, bundles, "rerun")
        charged = int(self._bundle_row(mine["domain"], mine["entry"], bundles)["charged_bytes"])
        # Compare only the codec's own output. Its saving follows from the resolved rival.
        rebuilt = result_row(
            job, task["new_tree_sha256"], charged, repeated["pack"], repeated["unpack"], self._rules(round_).p
        )
        key = JOB_KEY(mine)
        self.peers.put_rerun(self.cfg.validator_hotkey, round_, key, rebuilt)
        if head < self._end(round_):
            return False  # The peer can still replace the text behind this difference.
        peer_rerun = self._peer_rerun(peer_hotkey, round_, key)
        if JOB_OUTPUT(rebuilt) == JOB_OUTPUT(peer_rerun or peer):
            code = "I_DISAGREE"
            decisions.setdefault(key, code)
        elif peer_rerun is None:
            if head < self._next_lists(round_):
                return False
            if JOB_OUTPUT(rebuilt) != JOB_OUTPUT(mine):
                raise Refused("I_HOST", "local rerun changed without a confirmed peer result")
            # A peer that never repeated its claim cannot invalidate an otherwise stable result.
            code = "missing_repeat"
        else:
            if mine["role"] == "start":
                raise Refused("I_HOST", f"start line {mine['entry']} differs across validators")
            code = "X_UNSTABLE"
            decisions[key] = code
        with self.store.tx():
            self.store.log_event(round_, "engine", code, job | {"peer": peer_hotkey})
        return True

    def _resolve_season(self, round_: int, cur_season: int, bundles: list[dict]) -> tuple[dict | None, dict[str, int]]:
        stored = self.store.get_season(cur_season)
        is_first = round_ % self.cfg.p["season_rounds"] == 0
        if stored is not None:
            return (stored["stakes"] if is_first else None), stored["claims"]
        first = self.cfg.network["first_cutoff"]
        blocks = snapshot_blocks(cur_season, first, self.cfg.p)
        snaps = []
        for bnum in blocks:
            snap = self.store.get_snapshot(bnum)
            if snap is None:
                raise Refused("I_CHAIN", f"missing finalized snapshot at {bnum}")
            snaps.append(snap)
        log = Log(self.cfg.network, self.cfg.p, self.store.preferences_all())
        hotkeys = sorted({r["hotkey"] for r in bundles if r["domains"]})
        begins = cur_season * self.cfg.p["season_rounds"]
        known = json.loads(self._get_round_doc(begins, "owners")) if "owners" in self._manifest(begins) else {}
        if lacking := [hotkey for hotkey in hotkeys if hotkey not in known]:
            known |= dict.fromkeys(lacking) | self.chain.owners(self._block(blocks[-1]), lacking)
        owners = {hotkey: known[hotkey] for hotkey in hotkeys if known[hotkey]}
        prev = self.store.get_season(cur_season - 1) if cur_season > 0 else None
        prev_claims = {} if prev is None else prev["claims"]
        # The claims of a season hold until it ends, so they follow the rules of its first round.
        log.p = self._rules(begins).p
        doc = season_file(log, cur_season, snaps, mining(bundles, owners), prev_claims)
        return doc, doc["claims"]

    def _build_weight_plans(
        self,
        round_: int,
        plan_blk: int,
        new_state: dict,
        new_records: list[dict],
        tasks: list[dict],
        claims: dict[str, int],
        registered: list[str],
    ) -> list[dict]:
        book = self.store.records_all() + new_records
        ran_domains = {t["domain"] for t in tasks}
        paid: dict[str, dict[str, int]] = {}
        rules = self._rules(round_)
        for dom in DOMAINS:
            line = new_state["domains"].get(dom, {}).get("line", [])
            paid[dom], _ = domain_shares(line, book, dom, round_, dom in ran_domains, rules.p)
        owner = self._at_plan(round_)["owner"]
        vectors = compute_weights(paid, rules.base, claims, registered, owner, rules.p)
        return build_plans(vectors, owner, self.cfg.team_hotkeys, round_, plan_blk, self.cfg.version_key)

    def _round_preferences(self, round_: int) -> list[dict]:
        """New entries of the log since the last scored round. A void or missed round publishes none of its own."""
        first = self.cfg.network["first_cutoff"]
        past = self._previous(round_)
        after = -1 if past is None else past["number"]
        return [p for p in self.store.preferences_all() if after < round_of(p["block"], first, self.cfg.p) <= round_]

    # --- Arrow 8: publish the scored files or the reason for a void round ---

    def _publish(self, round_: int, reason: str | None = None) -> str:
        row = self.store.get_round(round_)
        assert row is not None
        manifest, replaced = self._manifest(round_), self._replaced(round_)
        place = corrected_name(round_, replaced[-1]) if replaced else round_
        folder = self.cfg.rounds_dir / self.cfg.network_name / str(place)
        if replaced and "results" not in manifest:
            reason = row["reason"]  # The correction makes this round void.
        elif replaced:
            self._publish_bundles(json.loads(self._get_round_doc(round_, "bundles")))
        files = {}
        if reason:
            # Every folder carries its record-book delta, even when nothing could be scored.
            state, runner, wasmtime = "void", None, None
            names = {"records"}
        else:
            state, runner, wasmtime = "published", self.cfg.runner_hash, self.runner.wasmtime
            names = ROUND_FILES | ({"stakes"} & manifest.keys())
        for name in sorted(names):
            raw = dump("records", []) if reason else self.store.get_blob(manifest[name])
            atomic_write(folder / f"{name}.json", raw)
            files[f"{name}.json"] = digest(name, raw)
        own = None
        if not reason and "measured" in manifest:
            raw = self.store.get_blob(manifest["measured"])
            atomic_write(folder / "measured.json", raw)
            own = digest("measured", raw)
        previous, previous_chain = self._previous_round_links(round_)
        summary = {
            "corrects": replaced[-1] if replaced else None,
            "cutoff_block": row["cutoff_block"],
            "cutoff_hash": row["cutoff_hash"],
            "files": files,
            "netuid": self.cfg.network["netuid"],
            "network": self.cfg.network_name,
            "own": own,
            "plan_block": row["plan_block"],
            "previous": previous,
            "previous_chain": previous_chain,
            "reason": reason,
            "round": round_,
            "rules": row["rules_hash"],
            "runner": runner,
            # One validator finds a round void before the draw, another one after it. Both have to sign the same.
            "selection_block": None if reason else row["selection_block"],
            "selection_hash": None if reason else row["selection_hash"],
            "spec": row["spec_hash"],
            "state": state,
            "v": 1,
            "wasmtime": wasmtime,
        }
        # A previous round may receive its weights while this signature is in flight.
        # Retry exactly what the publisher first saw, including the link as it stood then.
        if "round" in manifest:
            raw = self.store.get_blob(manifest["round"])
        else:
            known = {} if replaced else self._signed_before(summary)
            if "measured" in known:
                atomic_write(folder / "measured.json", known["measured"])
            raw = known.get("round") or dump("round", summary)
            self._freeze(round_, row["state"], known | {"round": raw})
        signature = self.outbox.sign(raw)
        atomic_write(folder / "round.sig", signature.encode("ascii"))
        atomic_write(folder / "round.json", raw)
        if replaced and "chain" in manifest:  # The weights of a corrected round are never sent. These were paid.
            atomic_write(folder / "chain.json", self.store.get_blob(manifest["chain"]))
            state = "weighed"
        self.peers.publish_round(self.cfg.validator_hotkey, place, folder)
        head = digest("round", raw)
        with self.store.tx():
            judged = 0 if state == "void" else row["own_judged"]
            self.store.save_round(
                round_, state, reason=reason, round_hash=head, round_dir=str(folder), own_judged=judged
            )
            self.store.log_event(round_, "engine", reason or "round_published", {"round_hash": head, "state": state})
        return state

    def _signed_before(self, summary: dict) -> dict[str, bytes]:
        """The version of a round that this hotkey has signed already, if its database was lost or is an old copy.

        There is never a second one. If ours says something else, a person has to look.
        """
        me, number = self.cfg.validator_hotkey, summary["round"]
        try:
            files = self.peers.get_published_round(me, number)
            known = verify_round_dir(files, validator_hotkey=me, max_bytes=self.cfg.p["max_round_file_bytes"])["round"]
        except ValueError:  # Refused is one too: the usual case, nothing is there.
            return {}
        machine = {"own", "previous", "previous_chain", "runner", "wasmtime"}
        if differs := sorted(key for key in summary.keys() - machine if summary[key] != known[key]):
            raise Refused("F_HASH", f"this hotkey has signed round {number} with another {', '.join(differs)}")
        names = ("round",) if known["own"] is None else ("round", "measured")
        return {name: files[f"{name}.json"] for name in names}

    # --- Arrow 9: published -> weighed ---

    def _to_weighed(self, round_: int) -> str:
        row = self.store.get_round(round_)
        assert row is not None and row["round_dir"]
        if self._replaced(round_):  # A late reading would be that of the weights before the correction.
            return "published"
        chain_file = Path(row["round_dir"]) / "chain.json"
        limit = self.cfg.p["max_round_file_bytes"]
        source = self.outbox.folder / str(round_) / "chain.json" if isinstance(self.outbox, Replies) else chain_file
        if not source.is_file():
            return "published"
        raw = _read_regular(source, limit, "F_SIZE")
        rows = load("chain", raw, limit)
        mechanisms = {r["mechanism"] for r in rows}
        if mechanisms < {0, 1}:
            return "published"
        if mechanisms != {0, 1}:
            raise Refused("W_CHECK", "unexpected mechanism")
        plans = load("weights", self._get_round_doc(round_, "weights"), limit)
        confirmed = min(
            self._check_reading(plan, [r for r in rows if r["mechanism"] == plan["mechanism"]]) for plan in plans
        )
        if source != chain_file:
            atomic_write(chain_file, raw)
        c_hash = digest("chain", raw)
        self._compare_rounds(round_)
        checked = self._put_round_docs(round_, {"chain": raw})
        with self.store.tx():
            self.store.save_round(round_, "weighed", state_blob=checked)
            detail = {"chain_hash": c_hash, "readings": rows, "confirmed_at": confirmed}
            self.store.log_event(round_, "publisher", "round_weighed", detail)
        return "weighed"

    def _compare_rounds(self, round_: int) -> None:
        """Before the scores only results.json is compared. Say it if anything else of a signed round differs."""
        ours = json.loads(self._get_round_doc(round_, "round"))
        for hotkey in self._others(round_):
            try:
                theirs = verify_round_dir(
                    self.peers.get_published_round(hotkey, round_),
                    validator_hotkey=hotkey,
                    max_bytes=self.cfg.p["max_round_file_bytes"],
                )["round"]
            except ValueError:
                continue  # It has not published the round, or not yet.
            if names := _differences(ours, theirs):
                with self.store.tx():
                    self.store.log_event(round_, "engine", "round_differs", {"differs": names, "validator": hotkey})

    def _check_reading(self, plan: dict, rows: list[dict]) -> int:
        blocks = {r["block"] for r in rows}
        if len(blocks) != 1 or rows[0]["block"] < plan["block"]:
            raise Refused("W_CHECK", "invalid confirmation block")
        at = self.chain.block(rows[0]["block"])
        keys = self.chain.hotkeys(at)
        vector = {hotkey: ppm for hotkey, ppm, _ in plan["rows"]}
        expected = to_u16(vector, keys, self.chain.owner_hotkey(at))
        observed = [(r["uid"], r["hotkey"], r["planned"], r["returned"]) for r in rows]
        if observed != [(uid, keys[uid], value, value) for uid, value in expected.items()]:
            raise Refused("W_CHECK", f"confirmation differs from plan for mechanism {plan['mechanism']}")
        return at.time

    # --- Void & Missed / Catch-up ---

    def _missed(self, round_: int, reason: str) -> str:
        with self.store.tx():
            self.store.save_round(round_, "missed", reason=reason, own_judged=0)
            self.store.log_event(round_, "engine", reason, {"state": "missed"})
        return self._after_missed(round_)

    def _after_missed(self, round_: int) -> str:
        with suppress(Unfinished):
            self._holders(round_)  # while every node still has this state
        return "missed"

    def _holders(self, round_: int) -> dict[str, str]:
        """{validator: its text} for each that had a result of a round on chain in time. Read once, then kept.

        If nobody has one, there is nothing to catch up from and the round is over for everybody.
        """
        if "holders" not in self._manifest(round_):
            row = self.store.get_round(round_)
            maker = self.cfg.list_maker_hotkey
            try:
                found = {maker: self._result_text(maker, round_)}
                if found[maker] is None:  # Only then do the others matter.
                    found = {hotkey: self._result_text(hotkey, round_) for hotkey in self._listed(round_)}
            except Refused as error:
                raise Unfinished(round_) from error
            assert row is not None
            self._note_unclear(round_, found)
            found = {hotkey: text for hotkey, text in found.items() if text or (text == "" and hotkey == maker)}
            self._freeze(round_, row["state"], {"holders": encode(found)})
        return json.loads(self._get_round_doc(round_, "holders"))

    def _listed(self, round_: int) -> list[str]:
        """The validators that count in a round. The network of a test may list none, and then we are the only one."""
        network = self.cfg.network
        return validators(network, round_) if network.get("validators") else [self.cfg.validator_hotkey]

    def _result_text(self, hotkey: str, round_: int) -> str | None:
        """What a validator said about its results, also if it replaced that text before the time was over.

        "" if it said two things, or has more commitments after the draw than any honest validator. Such a validator
        is no source. If the list maker is one, nobody can go on without a person.
        """
        heard = self._heard(round_)
        said = heard["said"].get(hotkey, []) + self._said(hotkey, round_, heard["block"], self._end(round_))
        texts = {text for text in said if text}
        if len(texts) > 1 or len(said) >= MAX_COMMITMENTS:
            return ""
        return next(iter(texts), None)

    def _said(self, hotkey: str, round_: int, after: int, until: int) -> list[str | None]:
        """One item for each commitment in these blocks: the hash in a result text, or None for anything else.

        The chain keeps one commitment. The one before it stood until the block before.
        """
        said: list[str | None] = []
        while until > after and len(said) < MAX_COMMITMENTS:
            row = self._row_at(hotkey, until)
            if row is None or row["block"] <= after:
                break
            text = self._text_in(row, "s", round_)
            said.append(text[2] if text else None)
            until = row["block"] - 1
        return said

    def _heard(self, round_: int) -> dict:
        """What the validators have said until a block. Nobody has a result before the draw."""
        if "heard" in self._manifest(round_):
            return json.loads(self._get_round_doc(round_, "heard"))
        first, p = self.cfg.network["first_cutoff"], self._rules(round_).p
        return {"block": cutoff_block(round_, first, p) + p["round_blocks"], "said": {}}

    def _hear(self, round_: int, head: int) -> None:
        """Listen piece by piece, while the nodes still have the state that shows a replaced text."""
        heard, end, row = self._heard(round_), self._end(round_), self.store.get_round(round_)
        until = min(head, end)
        if row is None or until <= heard["block"] or (until < end and until < heard["block"] + HEARD_BLOCKS):
            return
        for hotkey in self._listed(round_):
            new = self._said(hotkey, round_, heard["block"], until)
            heard["said"][hotkey] = (heard["said"].get(hotkey, []) + new)[:MAX_COMMITMENTS]
        self._freeze(round_, row["state"], {"heard": encode(heard | {"block": until})})

    def _settle(self, number: int) -> bool:
        """Catch up an earlier round. If nobody serves it we stay where we are, and tell a person once."""
        if self._replaced(number):  # We have worked it out again, and it waits for its signature.
            return False
        try:
            self.catch_up(number)
            return True
        except Refused as error:
            if isinstance(error, Unfinished) and error.number != number:
                return self._settle(error.number)
            error = error.__cause__ or error
            due = self.chain.head().number >= self._next_lists(number)
            if due and number not in self.reported and not self.unread[0]:  # `blocks_missing` tells of those first
                self.reported.add(number)
                with self.store.tx():
                    self.store.log_event(number, "engine", "catch_up_failed", {"why": str(error)[:200]})
            return False

    def _check_results(self, round_: int, results: list[dict], results_hash: str) -> None:
        """The word of the list maker counts. Without one, all others have to agree, or a person has to look.

        After a disagreement a validator publishes other results than it had on chain. Then its signed round has to
        name these, and each run has to be one that somebody had on chain, or `X_UNSTABLE` where two of them differ.
        """
        holders, maker = self._holders(round_), self.cfg.list_maker_hotkey
        if holders.get(maker) == "":
            raise Refused("F_HASH", "nobody can tell which results the list maker stands for")
        judges = [maker] if maker in holders else holders
        changed = [hotkey for hotkey in judges if tagged("seen", hotkey, results_hash) != holders[hotkey]]
        for hotkey in changed:
            signed = verify_round_dir(
                self.peers.get_published_round(hotkey, round_),
                validator_hotkey=hotkey,
                max_bytes=self.cfg.p["max_round_file_bytes"],
            )
            if signed["round"]["files"]["results.json"] != results_hash:
                raise Refused("F_HASH", "not the results that the validators had on chain")
        if changed:
            self._check_changes(round_, results, holders)

    def _check_changes(self, round_: int, results: list[dict], holders: dict[str, str]) -> None:
        """Compare corrected results with the ones behind each text. `spec.records.step` works out the savings again.

        A missing original matters only if a result stays unexplained without it: one more can only explain more.
        """
        known: dict[tuple, set[tuple]] = {}
        missing = []
        for hotkey in self._listed(round_):
            try:
                seen = holders.get(hotkey) or self._result_text(hotkey, round_)
            except Refused:  # The node has dropped the state that would show its text.
                missing.append(hotkey)
                continue
            if not seen:
                continue
            rows = self._peer_results(hotkey, round_, seen, past_deadline=False)
            missing += [hotkey] if rows is None else []
            for row in rows or []:
                known.setdefault(JOB_KEY(row), set()).add(JOB_OUTPUT(row))
        for row in results:
            outputs = known.get(JOB_KEY(row), set())
            unstable = row["code"] == "X_UNSTABLE" and row["role"] != "start" and len(outputs) > 1
            if JOB_OUTPUT(row) not in outputs and not unstable:
                if missing:
                    raise Refused("F_UNREACHABLE", f"no copy of the results that {', '.join(missing)} had on chain")
                raise Refused("F_HASH", f"nobody had this result of {row['entry']} on chain")

    def _check_replay(self, row: dict, summary: dict, results: list[dict], archive_checked: bool, source: str) -> None:
        cut, n = row["cutoff_block"], row["number"]
        p = self._rules(n).p
        expected = {
            "network": self.cfg.network_name,
            "netuid": self.cfg.network["netuid"],
            "round": n,
            "cutoff_block": cut,
            "cutoff_hash": row["cutoff_hash"],
            "selection_block": cut + p["round_blocks"],
            "plan_block": cut + p["plan_block"],
            "rules": row["rules_hash"],
            "spec": row["spec_hash"],
            "state": "published",
        }
        if any(summary[key] != value for key, value in expected.items()):
            raise Refused("F_HASH", "published metadata differs from the missed round")
        files = summary["files"]
        for name in ("candidates", "bundles"):
            if files[f"{name}.json"] != row[f"{name}_hash"]:
                raise Refused("F_HASH", f"{name} differs from the committed list")
        self._check_results(n, results, files["results.json"])
        if self._previous_hash_of(source, summary, archive_checked) != summary["previous"]:
            raise Refused("F_HASH", "published rounds do not form a chain")
        if not archive_checked:
            return
        if self._block(summary["selection_block"]).hash != summary["selection_hash"]:
            raise Refused("F_HASH", "selection block differs")
        if self._counted_tasks(n) != files["tasks.json"]:
            raise Refused("F_HASH", "tasks differ from the commitment")

    def _missed_round(self, round_: int) -> dict | None:
        """Recover the cutoff and list checkpoints when we were offline for the entire round."""
        row = self.store.get_round(round_)
        state = row["state"] if row else None
        if state == "missed":
            return row
        p = self._rules(round_).p
        cut = cutoff_block(round_, self.cfg.network["first_cutoff"], p)
        head = self.chain.head().number
        if head < cut + p["publish_block"]:
            raise Refused("I_CHAIN", "result exchange has not closed")
        if state is None:
            state = self._to_open(round_)
        if state == "open":
            state = self._to_collecting(round_)
        if state not in ("collecting", "listed"):
            raise Refused("I_CHAIN", "no missed round with a verified cutoff")
        # An absent task commitment makes the round void even if the maker once
        # committed the lists. No copies of those files need have survived.
        if self._counted_tasks(round_) is None:
            self._publish(round_, "I_LIST")
            return None
        if state == "collecting":
            state = self._follower_lists(round_, cut + p["list_deadline_block"], head, judge=False)
        if state == "void":
            return None
        self._missed(round_, "I_CHAIN")
        missed = self.store.get_round(round_)
        assert missed is not None
        return missed

    def catch_up(self, round_: int, *, archive_checked: bool = True) -> str:
        """Rebuild a missed round without executing the codecs or accepting unsigned peer data."""
        row = self._missed_round(round_)
        if row is None:
            return "void"
        problem = Refused("F_UNREACHABLE", f"nobody has published round {round_}")
        # Our own copy first: without our database we may still have signed the round.
        for source in (self.cfg.validator_hotkey, *self._others(round_)) if self._holders(round_) else ():
            try:
                return self._replay(row, source, archive_checked)
            except Unfinished:
                raise
            except Refused as err:
                problem = err if problem.code == "F_UNREACHABLE" else problem  # the first one that says more
        raise problem

    def _replay(self, row: dict, source: str, archive_checked: bool) -> str:
        round_ = row["number"]
        previous = self._previous_contest_state(round_)
        published = self.peers.get_published_round(source, round_)
        try:
            checked = verify_round_dir(
                published,
                validator_hotkey=source,
                previous_record_hash=previous["previous"],
                next_record_sequence=previous["sequence"],
                max_bytes=self.cfg.p["max_round_file_bytes"],
            )
            summary, files = checked["round"], checked["files"]
            if summary["state"] != "published":
                raise Refused("F_HASH", f"{source} signed round {round_} as {summary['state']}")
            self._check_replay(row, summary, files["results"], archive_checked, source)
            plan = summary["plan_block"]
            facts = self._facts(round_, files["results"], self._at_plan(round_)["hotkeys"], tasks_doc=files["tasks"])
            rebuilt = self._judge(facts, plan)
        except Refused:
            raise
        except (KeyError, ValueError) as error:
            raise Refused("F_HASH", f"invalid published round: {error!r}") from error
        if any(files.get(name) != rebuilt.get(name) for name in rebuilt.keys() | {"stakes"}):
            raise Refused("F_HASH", f"recomputed files differ for round {round_}")
        rebuilt["tasks"] = files["tasks"]
        self._store_judgement(
            round_,
            plan,
            rebuilt,
            selection_block=summary["selection_block"],
            selection_hash=summary["selection_hash"],
            tasks_hash=summary["files"]["tasks.json"],
            own_judged=0,
            archive_checked=int(archive_checked),
        )
        state = self._publish(round_)
        # An entry that was sealed during this round is tested on its tasks when it opens. By then a source may have
        # dropped them, so fetch them now. What is missing is tried again when it is needed.
        if archive_checked and self.chain.head().number < self._end(round_ + self.cfg.p["sealed_rounds"]):
            self._restore_trees(round_, [(round_, task) for task in self.store.tasks_for_round(round_)])
        return state

    # --- Helpers ---

    def _previous(self, round_: int, *, signed: bool = False) -> dict | None:
        """The round whose book this one continues, or whose signature it links to.

        Only a void round, and one of which nobody had a result in time, may lie between them.
        """
        for number in range(round_ - 1, -1, -1):
            past = self.store.get_round(number)
            state = past["state"] if past else None
            if state == "scored" and "results" not in self._manifest(number) and not signed:
                state = "void"  # by a correction that still waits for its signature
            if past and (past["round_hash"] if signed else state in ("scored", "published", "weighed")):
                if len(self._replaced(number)) < len(corrections(self.cfg.network, number, round_)):
                    raise Refused("I_LIST", f"round {number} was wrong, and round {round_} builds on its correction")
                return past
            if state != "void" and not (state == "missed" and not self._holders(number)):
                raise Unfinished(number)
        return None

    def _replaced(self, round_: int) -> list[str]:
        """The hashes of all round.json that the one of this round corrects, the newest last (nomon/correct.py)."""
        return json.loads(self._get_round_doc(round_, "corrects")) if "corrects" in self._manifest(round_) else []

    def _previous_contest_state(self, round_: int) -> dict:
        past = self._previous(round_)
        if past is None:
            return new_contest_state()
        manifest = json.loads(self.store.get_blob(past["state_blob"]).decode())
        st = json.loads(self.store.get_blob(manifest["state"]).decode())
        ev = json.loads(self.store.get_blob(manifest["evidence"]).decode())
        return st | {"evidence": ev}

    def _previous_hash_of(self, source: str, summary: dict, archive_checked: bool) -> str | None:
        round_ = summary["round"]
        past = self._previous(round_, signed=True)
        if past is None:
            if round_:
                raise Refused("F_HASH", "no previous source publication")
            return None
        number = past["number"]
        files = self.peers.get_published_round(source, number)
        for _ in self._replaced(number):
            name = corrected_name(number, digest("round", files["round.json"]))
            files = self.peers.get_published_round(source, name)
        prior = verify_round_dir(
            files,
            validator_hotkey=source,
            max_bytes=self.cfg.p["max_round_file_bytes"],
        )
        local = json.loads(self._get_round_doc(number, "round"))
        if _differences(local, prior["round"]):
            raise Refused("F_HASH", "previous publication differs from the local checkpoint")
        if number + 1 != round_:
            if not archive_checked:
                raise Refused("I_CHAIN", "a publication gap needs finalized history")
            self.store.missed_cutoffs(local, summary, self.cfg.p)
        return prior["round_hash"]

    def _previous_round_links(self, round_: int) -> tuple[str | None, str | None]:
        past = self._previous(round_, signed=True)
        if past is None:
            return None, None
        prev_chain = None
        if past["state"] == "weighed":
            prev_chain = digest("chain", self._get_round_doc(past["number"], "chain"))
        return past["round_hash"], prev_chain

    def _cutoff_hashes(self, round_: int, current_cutoff_hash: str) -> dict[str, str]:
        out = {str(r["number"]): r["cutoff_hash"] for r in self.store.rounds_all() if r["cutoff_hash"]}
        out[str(round_)] = current_cutoff_hash
        return out

    def _task_lookup(self, round_: int) -> dict[tuple[int, str, int], dict]:
        out: dict[tuple[int, str, int], dict] = {}
        for past in self.store.rounds_all():
            if past["number"] <= round_:
                for t in self.store.tasks_for_round(past["number"]):
                    out[past["number"], t["domain"], t["index"]] = t
        return out

    def _facts(self, round_: int, results: list[dict], registered: list[str], *, tasks_doc: dict | None = None) -> dict:
        row = self.store.get_round(round_)
        assert row is not None
        if tasks_doc is None:
            tasks_doc = json.loads(self._get_round_doc(round_, "tasks"))
        bundles_doc = json.loads(self._get_round_doc(round_, "bundles").decode())
        return {
            "bundles": bundles_doc,
            "cutoff_hashes": self._cutoff_hashes(round_, row["cutoff_hash"]),
            "registered": registered,
            "results": results,
            "round": round_,
            "rules": row["rules_hash"],
            "start": {d: info["manifest"] for d, info in self.cfg.start_bundles.items()},
            "tasks": tasks_doc["tasks"],
            "team": self.cfg.team_hotkeys,
            "void": 0,
        }
