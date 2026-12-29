"""From recorded daily candidate feeds to `candidates.json` and `tasks.json` (docs/engine.md, section 6).

WP-17 (`round.py`, `receipts.py`) and WP-16 call `read_recorded`, `read_subnet_lists`, `candidates_of`, `select_tasks`,
`check_task`, `check_receipt_law` and `may_include_file`.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import sys
from collections import Counter
from collections.abc import Callable, Iterable
from compression import zstd
from functools import cache
from importlib import import_module
from pathlib import Path
from tomllib import TOMLDecodeError
from urllib.parse import unquote, urlsplit

from nomon import tree
from nomon.fetch import download
from nomon.foreign import loads
from spec.codes import Refused
from spec.formats import HASH, TASK_ROW, check, dump, fits, load
from spec.params import names, subnet
from spec.tasks import SOURCES, SUBNETS, eligible, fix, order, project

from . import record
from .memory import Gone, P, number, place, why
from .package import in_origins, inspect_tree_licence, may_pass_on, may_store, open_licence
from .weights import HUB, files_from_tree_items, files_signature, parse_resolve_side

DEFERRED_LICENCE = "see package"
UNSTATED_AT_SOURCE = {None, "", "NOASSERTION", "DFSG-free (Debian main)"}
WEIGHTS_LICENCES = frozenset(names("weights_licences"))
HTTP_OK = 200
CHANGE_PAIR_LEN = 2
TREE_URL_RE = re.compile(r"^/api/models/([^/]+/[^/]+)/tree/([0-9a-f]{40})$")


class NotUnderstood(Refused):
    """A reader of ours stumbled over something that a stranger wrote. `where` has only words of ours."""

    def __init__(self, odd: Exception):
        super().__init__("T_FORMAT", why(odd))
        self.where = f"{type(odd).__name__} {place(odd)}"


class Stumbles:
    """What was not understood, by source and place.

    One strange package is a matter of its author. Many at one place, or all of a source, are a fault of ours, and
    without this count they would look like a poor day.
    """

    def __init__(self) -> None:
        self.tried: Counter[str] = Counter()
        self.found: dict[tuple[str, str], dict] = {}

    def try_row(self, raw: dict, cutoff_time: int) -> str | None:
        """Count a recorded row and return its source in words of ours, or None if it was seen before this round.

        Rows are kept for ever. Three strange ones in a year may not raise an alert in every round after them.
        """
        if type(seen := raw.get("first_seen")) is int and seen <= cutoff_time:
            return None
        source = next((name for some in SOURCES.values() for name in some if name == raw.get("source")), "unknown")
        self.tried[source] += 1
        return source

    def note(self, source: str | None, refused: Refused, *, whole: bool = False) -> None:
        """`whole` if the source has nothing else to give, as a subnet without its list."""
        if source is not None and isinstance(refused, NotUnderstood):
            new = {"all": whole, "count": 0, "example": str(refused)}
            self.found.setdefault((source, refused.where), new)["count"] += 1

    def rows(self) -> list[dict]:
        """`all` says that nothing else came of the source. One package alone proves nothing, so it takes two."""
        return [
            {**row, "all": row["all"] or 1 < row["count"] == self.tried[source], "source": source}
            | {"tried": self.tried[source], "where": where}
            for (source, where), row in sorted(self.found.items())
        ]


def _foreign(read: Callable, *args, **options):
    """What `read` makes of something that a stranger wrote: a reply, a row of a recorder, a package.

    Whatever it stumbles over there refuses this one thing, and never the round. The journal says what and where, so
    that a fault of ours shows. A full disk or a lack of memory is no fault of the stranger and goes on up.
    """
    try:
        return read(*args, **options)
    except Refused, record.NoTerms, TOMLDecodeError:  # the last two are about our own terms file
        raise
    except (AttributeError, LookupError, RecursionError, TypeError, ValueError) as odd:
        refused = NotUnderstood(odd)
        # In ASCII, because a line break of the stranger could begin another line of the journal.
        print(f"<4>refused, not understood: {refused.where}: {why(odd)!a}", file=sys.stderr)
        raise refused from odd


def tree_tool_hash() -> str:
    """Plain SHA-256 of `nomon/tree.py`, recorded as `tree_tool` in every task row."""
    return hashlib.sha256(Path(tree.__file__).read_bytes()).hexdigest()


def upstream_version(source: str, version: str) -> tuple[int, ...]:
    """Numeric version tuple stripped of Debian epoch, revision and repackaging suffix for cross-source matching."""
    clean = version
    if source == "debian":
        clean = clean.split(":", 1)[-1]
        if "-" in clean:
            clean = clean.rsplit("-", 1)[0]
        clean = re.split(r"[+~](?:dfsg|ds)(?:\.?\d+)*\b", clean, flags=re.IGNORECASE)[0]
    return number(clean)


def read_recorded(day_folders: Iterable[Path], sources_only: Iterable[str] | None = None) -> list[dict]:
    """Read `<source>.candidates.jsonl` rows from one or more recorded UTC day folders in deterministic order."""
    wanted = None if sources_only is None else set(sources_only)
    rows: list[dict] = []
    for day_dir in sorted(day_folders):
        for file in sorted(day_dir.glob("*.candidates.jsonl")):
            source = file.name.removesuffix(".candidates.jsonl")
            if wanted is not None and source not in wanted:
                continue
            for line in file.read_text().splitlines():
                if line.strip():
                    rows.append(json.loads(line))
    return rows


def _known_since(row: dict) -> tuple[tuple[str, str, tuple[int, ...]], int] | None:
    """The version of a row, and the first moment at which it was public or seen."""
    source, name, ver_new = row.get("source", ""), row.get("name", ""), row.get("version_new", "")
    domain = row.get("domain", "")
    if not (source and name and domain in SOURCES and fits("text", ver_new)):
        return None
    ver = upstream_version(source, ver_new)
    moments = [t for t in (row.get("published"), row.get("first_seen"), row.get("trace")) if type(t) is int]
    if not (ver and moments):
        return None
    return (domain, project(source, name, row.get("addresses") or []), ver), min(moments)


def _earliest_known(
    rows: Iterable[tuple[str | None, dict]], stumbles: Stumbles
) -> tuple[dict[tuple[str, str, tuple[int, ...]], int], dict[int, str]]:
    """The first moment of each version, and where the reader stumbled, by the number of the row."""
    earliest: dict[tuple[str, str, tuple[int, ...]], int] = {}
    stumbled: dict[int, str] = {}
    for number_, (source, row) in enumerate(rows):
        try:
            known = _foreign(_known_since, row)
        except NotUnderstood as refused:
            stumbles.note(source, refused)
            stumbled[number_] = refused.where
            continue
        if known:
            key, moment = known
            earliest[key] = min(earliest.get(key, moment), moment)
    return earliest, stumbled


def _read_bounded_regular(path: Path, max_bytes: int) -> bytes | None:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        chunks, total = [], 0
        while piece := os.read(fd, min(65_536, max_bytes + 1 - total)):
            chunks.append(piece)
            total += len(piece)
            if total > max_bytes:
                return None
        return b"".join(chunks)
    except OSError:
        return None
    finally:
        os.close(fd)


def _reply_path(row: dict, accepted_url: str, snapshots: list[dict]) -> str | None:
    size = row.get("bytes")
    if size is not None and type(size) is not int:
        return None
    raw = row.get("raw", "")
    # Memory.look records an unchanged HTTP 200 without storing the body twice.
    if raw is None and row["url"] == accepted_url and snapshots and size is not None:
        return snapshots[-1]["raw"]
    return raw if isinstance(raw, str) else None


def _verify_raw_reply(days_root: Path, rel: str, stated_bytes: int | None, max_bytes: int) -> tuple[bytes, str] | None:
    """Decompress and hash-check one stored `.zst` reply file under `max_bytes`."""
    if stated_bytes is not None and not (0 <= stated_bytes <= max_bytes):
        return None
    root = days_root.resolve()
    target = (root / rel).resolve()
    if root not in target.parents or target.suffix != ".zst" or not re.fullmatch(HASH, target.stem):
        return None
    comp = _read_bounded_regular(target, max_bytes)
    if comp is None:
        return None
    try:
        dec = zstd.ZstdDecompressor()
        raw = dec.decompress(comp, max_length=max_bytes + 1)
    except OSError, EOFError, zstd.ZstdError:
        return None
    if len(raw) > max_bytes or not dec.eof or dec.unused_data:
        return None
    digest = hashlib.sha256(raw).hexdigest()
    if digest != target.stem or (stated_bytes is not None and len(raw) != stated_bytes):
        return None
    return raw, digest


def _parse_accepted_doc(raw: bytes, fixed: dict) -> dict[str, set[str]]:
    """`TypeError` if it has another form. The subnet has changed it then, and a person has to hear of that."""
    doc = loads(raw)
    if not isinstance(doc, dict) or not isinstance(doc.get("tiers"), list):
        raise TypeError("no list of tiers")
    tiers: dict[str, set[str]] = {}
    for tier in doc["tiers"]:
        if not isinstance(tier, dict) or not isinstance(tier.get("pool"), str):
            raise TypeError("another form of a tier")
        intake = tier.get("intake")
        graded = intake.get("graded") if isinstance(intake, dict) else None
        if not isinstance(graded, list) or not all(isinstance(h, str) and re.fullmatch(HASH, h) for h in graded):
            raise TypeError("another form of a tier")
        if tier["pool"] in fixed["parents"]:
            tiers[tier["pool"]] = set(graded)
    return tiers


def _parse_chain_doc(raw: bytes, adapter) -> list[tuple[int, str, str, str]] | None:
    """None if the node says no, and `TypeError` as for the accepted list."""
    doc = loads(raw)
    if isinstance(doc, dict) and "error" in doc:
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("result"), list) or not doc["result"]:
        raise TypeError("no list of changes")
    first = doc["result"][0]
    changes = first.get("changes") if isinstance(first, dict) else None
    if not isinstance(changes, list):
        raise TypeError("no list of changes")
    entries: list[tuple[int, str, str, str]] = []
    for pair in changes:
        if not isinstance(pair, list) or len(pair) != CHANGE_PAIR_LEN:
            raise TypeError("another form of a change")
        key, value = pair
        if not isinstance(key, str) or (value is not None and not isinstance(value, str)):
            raise TypeError("another form of a change")
        if not value or not key.startswith(adapter.COMMITMENTS):
            continue
        try:
            block, text = adapter._read(value)
        except ValueError, IndexError:
            continue
        match = re.fullmatch(adapter.COMMITMENT, text)
        if match:
            entries.append((block, text, match[1], f"{match[3]}@{match[2]}"))
    entries.sort(key=lambda item: (item[0], item[1]))
    return entries


def _load_pinned_parents(subnet_name: str, fixed: dict, origins: tuple[str, ...]) -> dict[str, list[list]]:
    pin_file = record.SOURCES / f"{subnet_name}.parents.json"
    if not pin_file.is_file():
        return {}
    raw = json.loads(pin_file.read_text())
    out: dict[str, list[list]] = {}
    for pool, (parent_repo, parent_rev) in fixed["parents"].items():
        entries = raw.get(f"{parent_repo}@{parent_rev}")
        if entries and parse_resolve_side(entries, origins)[0] == parent_repo.lower():
            out[pool] = [list(item) for item in entries]
    return out


def _collect_parent_files(
    cands_file: Path,
    fixed: dict,
    origins: tuple[str, ...],
    parent_files: dict[str, list[list]],
    subnet_name: str,
    stumbles: Stumbles,
) -> None:
    if not cands_file.is_file():
        return
    for line in cands_file.read_text().splitlines():
        if not line.strip():
            continue
        try:
            cand = json.loads(line)
        except ValueError:
            continue
        if not isinstance(cand, dict):
            continue
        for pool, (parent_repo, parent_rev) in fixed["parents"].items():
            if pool in parent_files or cand.get("version_old") != parent_rev or not cand.get("old_files"):
                continue
            try:
                repo_lower, _, _ = _foreign(parse_resolve_side, cand["old_files"], origins)
            except Refused as refused:
                stumbles.note(subnet_name, refused)
                continue
            if repo_lower == parent_repo.lower():
                parent_files[pool] = [list(item) for item in cand["old_files"]]


def _read_day_reply_rows(
    day_folders: Iterable[Path], subnet_name: str, close_time: int | None
) -> list[tuple[int, int, Path, dict]] | None:
    observations: list[tuple[int, int, Path, dict]] = []
    seq = 0
    for day_dir in sorted(day_folders):
        replies_file = day_dir / f"{subnet_name}.replies.jsonl"
        if not replies_file.is_file():
            continue
        for line in replies_file.read_text().splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                return None
            if not isinstance(row, dict) or type(row.get("status")) is not int or type(row.get("at")) is not int:
                return None
            if not isinstance(row.get("url"), str):
                return None
            if row["status"] != HTTP_OK or (close_time is not None and row["at"] > close_time):
                continue
            seq += 1
            observations.append((row["at"], seq, day_dir.parent, row))
    observations.sort(key=lambda item: (item[0], item[1]))
    return observations


def _empty_subnet_lists(subnet_name: str, parent_files: dict[str, list[list]]) -> dict:
    return {
        "accepted_hashes": [],
        "close_list": None,
        "cutoff_list": None,
        "has_accepted_list": False,
        "models": {},
        "parents": parent_files,
        "subnet": subnet_name,
    }


def _record_tree_reply(raw: bytes, url: str, tree_items: dict[tuple[str, str], list[dict]]) -> None:
    parts = urlsplit(url)
    match = TREE_URL_RE.fullmatch(unquote(parts.path)) if url.startswith(f"{HUB}/") else None
    if match is None:
        return
    items = loads(raw)
    if isinstance(items, list):
        tree_items.setdefault((match[1].lower(), match[2].lower()), []).extend(items)


def _resolve_tree_map(
    tree_items: dict[tuple[str, str], list[dict]], subnet_name: str, stumbles: Stumbles
) -> dict[tuple[str, str], list[list]]:
    resolved: dict[tuple[str, str], list[list]] = {}
    for (repo_lower, rev_lower), items in tree_items.items():
        try:
            files, _, _ = _foreign(files_from_tree_items, repo_lower, items)
        except Gone:
            continue
        except Refused as refused:
            stumbles.note(subnet_name, refused)
            continue
        resolved[(repo_lower, rev_lower)] = [list(item) for item in files]
    return resolved


def _snapshot_meta(snap: dict | None) -> dict | None:
    return None if snap is None else {"at": snap["at"], "raw": snap["raw"], "sha256": snap["sha256"]}


def _replay_subnet_observations(
    observations: list[tuple[int, int, Path, dict]],
    adapter,
    fixed: dict,
    max_bytes: int,
    subnet_name: str,
    stumbles: Stumbles,
) -> tuple[list[dict], dict[str, dict], dict[tuple[str, str], list[list]]] | None:
    verify = cache(_verify_raw_reply)
    snapshots: list[dict] = []
    commitments: dict[str, dict] = {}
    tree_items: dict[tuple[str, str], list[dict]] = {}
    for at, seq, days_root, row in observations:
        if not (raw := _reply_path(row, adapter.ACCEPTED, snapshots)):
            return None
        checked = verify(days_root, raw, row.get("bytes"), max_bytes)
        url = row["url"]
        if url == adapter.ACCEPTED:
            if checked is None:
                return None
            tiers = _foreign(_parse_accepted_doc, checked[0], fixed)
            snapshots.append({"at": at, "raw": raw, "seq": seq, "sha256": checked[1], "tiers": tiers})
        elif url == adapter.CHAIN:
            if checked is None or (entries := _foreign(_parse_chain_doc, checked[0], adapter)) is None:
                return None
            for block, _, digest, repo_at_rev in entries:
                repo, rev = repo_at_rev.split("@", 1)
                commitments.setdefault(
                    digest,
                    {"at": at, "block": block, "raw": row["raw"], "repo": repo, "revision": rev, "sha256": checked[1]},
                )
        elif checked is not None:
            try:
                _foreign(_record_tree_reply, checked[0], url, tree_items)
            except Refused as refused:
                stumbles.note(subnet_name, refused)
    return snapshots, commitments, _resolve_tree_map(tree_items, subnet_name, stumbles)


def read_subnet_lists(
    day_folders: Iterable[Path],
    subnet_name: str,
    *,
    cutoff_time: int | None = None,
    close_time: int | None = None,
    stumbles: Stumbles | None = None,
) -> dict:
    """Verify stored accepted-list and commitment replies for a listed subnet (TSK-10).

    Selects cutoff and close boundary snapshots by timestamp, verifies compressed/decompressed bounds and SHA-256
    digests on every observation up to `close_time`, replays chain commitments in first-sight order, and fails closed
    (`has_accepted_list == False`) whenever either boundary proof is missing or any required reply is invalid.
    `stumbles` gets what was not understood, as in `candidates_of`.
    """
    stumbles = stumbles or Stumbles()
    if subnet_name not in SUBNETS:
        raise ValueError(f"{subnet_name!r} is not a listed subnet")
    adapter = import_module(f"nomon.sources.{subnet_name}")
    fixed = subnet(subnet_name)
    terms = record.terms_of(subnet_name)
    max_bytes = int(terms["ask"]["most_bytes"])
    origins = tuple(terms["files"].get("origins") or terms["ask"]["origins"])
    folders = sorted(day_folders)
    parent_files = _load_pinned_parents(subnet_name, fixed, origins)
    for day_dir in folders:
        lines = day_dir / f"{subnet_name}.candidates.jsonl"
        _collect_parent_files(lines, fixed, origins, parent_files, subnet_name, stumbles)

    if cutoff_time is None or (observations := _read_day_reply_rows(folders, subnet_name, close_time)) is None:
        return _empty_subnet_lists(subnet_name, parent_files)
    acc_rows = [obs for obs in observations if obs[3]["url"] == adapter.ACCEPTED]
    cutoff_key = max(((o[0], o[1]) for o in acc_rows if o[0] <= cutoff_time), default=None)
    close_key = max(((o[0], o[1]) for o in acc_rows), default=None)
    if cutoff_key is None or close_key is None:
        return _empty_subnet_lists(subnet_name, parent_files)

    try:
        replayed = _replay_subnet_observations(observations, adapter, fixed, max_bytes, subnet_name, stumbles)
    except Refused as refused:
        stumbles.note(subnet_name, refused, whole=True)
        replayed = None
    if replayed is None:
        return _empty_subnet_lists(subnet_name, parent_files)
    snapshots, commitments, tree_map = replayed
    for pool, (p_repo, p_rev) in fixed["parents"].items():
        if (from_tree := tree_map.get((p_repo.lower(), p_rev.lower()))) is not None:
            parent_files[pool] = from_tree

    cutoff_snap = next(s for s in snapshots if (s["at"], s["seq"]) == cutoff_key)
    close_snap = next(s for s in snapshots if (s["at"], s["seq"]) == close_key)
    seen_by_cutoff = {
        h for s in snapshots if (s["at"], s["seq"]) <= cutoff_key for digests in s["tiers"].values() for h in digests
    }

    models: dict[tuple[str, str], dict] = {}
    accepted_hashes: set[str] = set()
    for pool, digests in close_snap["tiers"].items():
        accepted_hashes.update(digests)
        for digest in sorted(digests):
            if digest in seen_by_cutoff or digest not in commitments:
                continue
            c = commitments[digest]
            key = (c["repo"].lower(), c["revision"].lower())
            models[key] = {
                "chain_at": c["at"],
                "chain_raw": c["raw"],
                "chain_sha256": c["sha256"],
                "files": tree_map.get(key),
                "hash": digest,
                "list_sha256": close_snap["sha256"],
                "parent": list(fixed["parents"][pool]),
                "pool": pool,
            }

    return {
        "accepted_hashes": sorted(accepted_hashes),
        "close_list": _snapshot_meta(close_snap),
        "cutoff_list": _snapshot_meta(cutoff_snap),
        "has_accepted_list": True,
        "models": models,
        "parents": parent_files,
        "subnet": subnet_name,
    }


def _weights_licence(raw_lic: str | None) -> str | None:
    if not raw_lic or raw_lic in UNSTATED_AT_SOURCE:
        return None
    parts = [part.strip().lower() for part in raw_lic.split(" AND ")]
    if not parts or not all(part in WEIGHTS_LICENCES for part in parts):
        return None
    return open_licence(raw_lic)


def _check_file_origins(domain: str, source: str, row: dict, origins: tuple[str, ...]) -> None:
    for side in ("old_files", "new_files"):
        for entry in row[side]:
            if not in_origins(entry[0], origins):
                raise Refused("T_TERMS", f"{entry[0]}: outside official origins of {source}")
            if domain == "weights" and (
                len(entry) != 4
                or not isinstance(entry[2], str)
                or not re.fullmatch(HASH, entry[2])
                or entry[3] != "stated"
            ):
                raise Refused("T_FORMAT", f"{source}:{row['name']} lacks stated whole-file SHA-256")
    if domain == "weights":
        old_repo, old_rev, _ = parse_resolve_side(row["old_files"], origins)
        new_repo, new_rev, _ = parse_resolve_side(row["new_files"], origins)
        if new_repo != row["name"].lower():
            raise Refused("T_FORMAT", f"{source}:{row['name']} new_files belong to {new_repo}")
        if source not in SUBNETS and (
            new_rev != row["version_new"].lower() or old_rev != row["version_old"].lower() or not old_repo
        ):
            raise Refused("T_FORMAT", f"{source}:{row['name']} file resolve revision mismatch")


def _check_subnet_acceptance(source: str, row: dict, accepted_models: dict[str, dict] | None) -> None:
    if source not in SUBNETS:
        return
    state = (accepted_models or {}).get(source)
    if not state or not state.get("has_accepted_list"):
        raise Refused("T_TERMS", f"{source}: missing stored hashed list of accepted models")
    match = state.get("models", {}).get((row["name"].lower(), row["version_new"].lower()))
    if match is None:
        raise Refused("T_TERMS", f"{source}:{row['name']} is not in the accepted model list")
    if row["version_old"] != match["parent"][1]:
        raise Refused("T_FORMAT", f"{source}:{row['name']} old side is not the fixed parent")
    terms = record.terms_of(source)
    origins = tuple(terms["files"].get("origins") or terms["ask"]["origins"])
    old_side = parse_resolve_side(row["old_files"], origins)
    if old_side[0] != match["parent"][0].lower():
        raise Refused("T_FORMAT", f"{source}:{row['name']} old_files repository is not {match['parent'][0]}")
    expected_parent = state.get("parents", {}).get(match["pool"])
    if expected_parent and parse_resolve_side(expected_parent, origins) != old_side:
        raise Refused("T_FORMAT", f"{source}:{row['name']} old_files revision or digests differ from pinned parent")
    expected_new = match.get("files")
    if expected_new and files_signature(expected_new) != files_signature(row["new_files"]):
        raise Refused("T_FORMAT", f"{source}:{row['name']} new_files digests differ from committed tree")


def _check_candidate_licence(domain: str, source: str, row: dict) -> str:
    raw_lic = row.get("licence")
    if not isinstance(raw_lic, str | None):
        raise Refused("T_FORMAT", f"{source}:{row['name']} licence is no text")
    if domain == "weights":
        canon = _weights_licence(raw_lic)
        if canon is None:
            raise Refused("T_TERMS", f"{source}:{row['name']} licence not on weights open list")
        return canon
    if raw_lic in UNSTATED_AT_SOURCE:
        return DEFERRED_LICENCE
    canon = open_licence(raw_lic)
    if canon is None:
        raise Refused("T_TERMS", f"{source}:{row['name']} closed or unknown licence")
    return canon


def judge_candidate(
    row: dict,
    cutoff_time: int,
    *,
    earlier: dict[tuple[str, str, tuple[int, ...]], int] | None = None,
    close_time: int | None = None,
    accepted_models: dict[str, dict] | None = None,
    p: dict[str, int] = P,
) -> dict:
    """Turn one raw recorder line into a canonical `candidates.json` row, or raise `Refused`."""
    domain, source = row["domain"], row["source"]
    if source not in SOURCES.get(domain, ()):
        raise Refused("T_TERMS", source)
    terms = record.terms_of(source)
    if not may_store(terms):
        raise Refused("T_TERMS", f"{source}: storing files is forbidden")
    if close_time is not None and row["first_seen"] > close_time:
        raise Refused("T_EARLY", f"{source}:{row['name']} seen after list close")
    if not (row.get("version_old") and row.get("version_new") and row.get("old_files") and row.get("new_files")):
        raise Refused("T_FORMAT", f"{source}:{row['name']} lacks an old side")
    if row.get("project_since") is None:
        raise Refused("T_PROJECT", f"{source}:{row['name']} has no known age")

    origins = tuple(terms["files"].get("origins") or terms["ask"]["origins"])
    _check_file_origins(domain, source, row, origins)
    _check_subnet_acceptance(source, row, accepted_models)
    licence = _check_candidate_licence(domain, source, row)

    proj = project(source, row["name"], row.get("addresses") or [])
    candidate = {
        "domain": domain,
        "first_seen": row["first_seen"],
        "licence": licence,
        "new_files": [list(item) for item in row["new_files"]],
        "old_files": [list(item) for item in row["old_files"]],
        "platform": row["platform"],
        "project": proj,
        "project_since": row["project_since"],
        "published": row["published"],
        "published_from": row["published_from"],
        "source": source,
        "v": 1,
        "version_new": row["version_new"],
        "version_old": row["version_old"],
    }
    try:
        dump("candidates", [candidate])
    except ValueError as error:
        raise Refused("T_FORMAT", str(error)[:200]) from error
    trace = row.get("trace")
    if trace is not None and trace <= cutoff_time:
        raise Refused("T_EARLY", f"{proj}: trace {trace} <= {cutoff_time}")
    ver = upstream_version(source, candidate["version_new"])
    if domain != "weights" and earlier and ver and earlier.get((domain, proj, ver), cutoff_time + 1) <= cutoff_time:
        raise Refused("T_EARLY", f"{proj}: version {row['version_new']} was public earlier")
    eligible(candidate, cutoff_time, p)
    return candidate


def _committed_subnet_evidence(
    items: list[dict],
    cutoff_time: int,
    close_time: int | None,
    accepted_models: dict[str, dict] | None,
    p: dict[str, int],
) -> dict[tuple[str, str, str], dict]:
    if not accepted_models:
        return {}
    evidence: dict[tuple[str, str, str], dict] = {}
    for sn, state in accepted_models.items():
        if not state or not state.get("has_accepted_list"):
            continue
        for (repo, rev), match in state.get("models", {}).items():
            if match.get("files") and (sig := files_signature(match["files"])) is not None:
                evidence[(sn, repo, rev)] = {"sig": sig}
    for item in items:
        sn = item.get("source", "")
        if sn not in SUBNETS:
            continue
        try:
            _foreign(judge_candidate, item, cutoff_time, close_time=close_time, accepted_models=accepted_models, p=p)
        except Refused:
            continue
        sig = files_signature(item["new_files"])
        if sig is not None:
            evidence[(sn, item["name"].lower(), item["version_new"].lower())] = {"recorded": True, "sig": sig}
    return evidence


def _find_subnet_match(
    sn: str,
    state: dict,
    repo_lower: str,
    ver_lower: str,
    row_sig: tuple[tuple[str, int, str], ...] | None,
    evidence: dict[tuple[str, str, str], dict],
) -> tuple[tuple[str, str], dict, dict] | None:
    models = state.get("models", {})
    key = (repo_lower, ver_lower)
    if (direct := models.get(key)) is not None:
        return key, direct, evidence.get((sn, *key), {})
    if row_sig is None:
        return None
    for key, info in sorted(models.items()):
        ev = evidence.get((sn, *key))
        if ev is not None and ev["sig"] == row_sig:
            return key, info, ev
    return None


def _reassign_accepted(
    row: dict,
    accepted_models: dict[str, dict] | None,
    evidence: dict[tuple[str, str, str], dict],
) -> dict | None:
    """Reassign accepted models and skip mirrors of an already eligible subnet candidate."""
    if not accepted_models or row.get("domain") != "weights" or row.get("source") in SUBNETS:
        return row
    repo_lower, ver_lower = row["name"].lower(), row["version_new"].lower()
    row_sig = files_signature(row.get("new_files") or ())
    for sn in SUBNETS:
        state = accepted_models.get(sn)
        if not state or not state.get("has_accepted_list"):
            continue
        found = _find_subnet_match(sn, state, repo_lower, ver_lower, row_sig, evidence)
        if found is None:
            continue
        (repo, commit_rev), match, ev = found
        parent_files = state.get("parents", {}).get(match["pool"])
        if ev.get("recorded") or not parent_files:
            return None
        return {
            **row,
            "name": repo,
            "new_files": row["new_files"] if repo == repo_lower else match["files"],
            "old_files": [list(item) for item in parent_files],
            "project_since": subnet(sn)["since"],
            "source": sn,
            "version_new": commit_rev,
            "version_old": match["parent"][1],
        }
    return row


def candidates_of(
    raw_rows: Iterable[dict],
    cutoff_time: int,
    *,
    close_time: int | None = None,
    accepted_models: dict[str, dict] | None = None,
    p: dict[str, int] = P,
    stumbles: Stumbles | None = None,
) -> list[dict]:
    """Build sorted, deduplicated `candidates.json` rows from raw recorded candidate lines.

    `stumbles` gets what was not understood. Whoever calls has to look at it: a fault of ours only makes this shorter.
    """
    stumbles = stumbles or Stumbles()
    items = list(raw_rows)
    tried = [(stumbles.try_row(raw, cutoff_time), raw) for raw in items]
    earlier, stumbled = _earliest_known(tried, stumbles)
    evidence = _committed_subnet_evidence(items, cutoff_time, close_time, accepted_models, p)
    kept: dict[tuple[str, str, str, str], dict] = {}
    for number_, (source, raw) in enumerate(tried):
        try:
            row = _foreign(_reassign_accepted, raw, accepted_models, evidence)
            if row is None:
                continue
            cand = _foreign(
                judge_candidate,
                row,
                cutoff_time,
                earlier=earlier,
                close_time=close_time,
                accepted_models=accepted_models,
                p=p,
            )
        except Refused as refused:
            # Both steps read a row with the same helpers. It counts once for each place.
            if not (isinstance(refused, NotUnderstood) and stumbled.get(number_) == refused.where):
                stumbles.note(source, refused)
            continue
        key = (cand["domain"], cand["source"], cand["project"], cand["version_new"])
        if key not in kept or (cand["first_seen"], cand["published"]) < (
            kept[key]["first_seen"],
            kept[key]["published"],
        ):
            kept[key] = cand
    ordered = [kept[key] for key in sorted(kept)]
    dump("candidates", ordered)
    return ordered


def _resolve_licence(
    row: dict,
    old_tree: Path,
    new_tree: Path,
    old_lic: str | None,
    new_lic: str | None,
    p: dict[str, int],
) -> str:
    source = row["source"]
    if source in SOURCES["weights"]:
        canon = _weights_licence(row["licence"])
        if canon is None:
            raise Refused("T_TERMS", f"{row['project']}: licence not on weights open list")
        return canon
    if source == "debian":
        if not (old_lic and new_lic):
            raise Refused("T_TERMS", f"{row['project']}: missing or non-open Debian copyright")
        old_eff, new_eff = old_lic, new_lic
    else:
        for tree_path, extracted in ((old_tree, old_lic), (new_tree, new_lic)):
            if extracted is None and inspect_tree_licence(tree_path, source, p)[1]:
                raise Refused("T_TERMS", f"{row['project']}: package declares non-open licence")
        stated = None if row["licence"] == DEFERRED_LICENCE else open_licence(row["licence"])
        if source == "fdroid":
            new_eff = stated or new_lic
            old_eff = stated or old_lic or new_lic
        else:
            new_eff = new_lic or stated
            old_eff = old_lic or stated
            if old_eff is None and source not in ("firefox", "containers"):
                old_eff = new_lic
        if not (old_eff and new_eff):
            raise Refused("T_TERMS", f"{row['project']}: no open licence in source or package")
    if old_eff == new_eff:
        return new_eff
    combined = open_licence(f"({old_eff}) AND ({new_eff})")
    if not combined:
        raise Refused("T_TERMS", f"{row['project']}: combined licence is not open")
    return combined


def _prepare_candidate(
    row: dict,
    slot: Path,
    p: dict[str, int],
    get: Callable,
    keep_trees: bool,
    *,
    block_hash: str | None = None,
) -> dict:
    source = row["source"]
    # The list maker wrote this name. Of a planned source nothing can be fetched yet.
    if source not in SOURCES.get(row["domain"], ()) or not hasattr(
        adapter := import_module(f"nomon.sources.{source}"), "fetch"
    ):
        raise Refused("T_TERMS", f"{source!r} is no source of {row['domain']}")
    weights = source in SOURCES["weights"]
    target = row | {"block_hash": block_hash} if weights and block_hash is not None else row
    fetched = adapter.fetch(target, slot / "pkg", p=p, get=get)
    # Only a sample of weights has a size of the rules, and it has to be that of the round.
    verified = adapter.verify(fetched, p=p) if weights else adapter.verify(fetched)
    old_ans = _foreign(adapter.normalise, fetched["old"], slot / "old.tree", limit=p["max_task_bytes"], p=p)
    left = p["max_task_bytes"] - old_ans["bytes"]
    new_ans = _foreign(adapter.normalise, fetched["new"], slot / "new.tree", limit=left, p=p)
    shutil.rmtree(slot / "pkg", ignore_errors=True)
    if old_ans["sha256"] == new_ans["sha256"]:
        raise Refused("T_SAME", row["project"])
    licence = _foreign(
        _resolve_licence, row, slot / "old.tree", slot / "new.tree", old_ans["licence"], new_ans["licence"], p
    )
    if not keep_trees:
        shutil.rmtree(slot, ignore_errors=True)
    return {
        "licence": licence,
        "links_left_out": old_ans["links_left_out"] + new_ans["links_left_out"],
        "new_files": verified["new_files"],
        "new_tree_bytes": new_ans["bytes"],
        "new_tree_sha256": new_ans["sha256"],
        "old_files": verified["old_files"],
        "old_tree_bytes": old_ans["bytes"],
        "old_tree_sha256": old_ans["sha256"],
        "sample_offset": verified.get("sample_offset"),
    }


def restore_task(
    candidates: list[dict], block_hash: str, task: dict, work: Path, p: dict[str, int] = P, get: Callable = download
) -> None:
    """Fetch one task of an earlier draw again and leave its two trees where `select_tasks` does."""
    slot = work / task["domain"] / f"{task['position']:04d}"
    slot.mkdir(parents=True)
    row = order(candidates, block_hash)[task["domain"]][task["position"]]
    _prepare_candidate(row, slot, p, get, keep_trees=True, block_hash=block_hash)


def _assemble_tasks(
    drawn: dict[str, list[dict]],
    state: dict,
    prepared: dict[tuple[str, int], dict],
    found_hashes: dict[tuple[str, int], str | None],
    work: Path,
    keep_trees: bool,
) -> dict:
    tool_hash = tree_tool_hash()
    tasks_rows: list[dict] = []
    passed_rows: list[dict] = []
    for domain in sorted(drawn):
        chosen_positions = set(state["tasks"][domain])
        if keep_trees:
            for pos in range(len(drawn[domain])):
                if pos not in chosen_positions and (domain, pos) in prepared:
                    shutil.rmtree(work / domain / f"{pos:04d}", ignore_errors=True)
        for index, position in enumerate(state["tasks"][domain]):
            row, info = drawn[domain][position], prepared[domain, position]
            task_row = {
                "domain": domain,
                "first_seen": row["first_seen"],
                "index": index,
                "licence": info["licence"],
                "links_left_out": info["links_left_out"],
                "new_files": info["new_files"],
                "new_tree_bytes": info["new_tree_bytes"],
                "new_tree_sha256": info["new_tree_sha256"],
                "old_files": info["old_files"],
                "old_tree_bytes": info["old_tree_bytes"],
                "old_tree_sha256": info["old_tree_sha256"],
                "platform": row["platform"],
                "position": position,
                "project": row["project"],
                "published": row["published"],
                "published_from": row["published_from"],
                "sample_offset": info.get("sample_offset"),
                "source": row["source"],
                "tree_tool": tool_hash,
                "version_new": row["version_new"],
                "version_old": row["version_old"],
            }
            check_task(task_row)
            tasks_rows.append(task_row)
        for position, code in sorted(state["passed"][domain].items()):
            row = drawn[domain][position]
            passed_rows.append(
                {
                    "code": code,
                    "domain": domain,
                    "found_sha256": found_hashes.get((domain, position)),
                    "new_files": row["new_files"],
                    "old_files": row["old_files"],
                    "position": position,
                    "project": row["project"],
                    "source": row["source"],
                    "version_new": row["version_new"],
                    "version_old": row["version_old"],
                }
            )
    return {"passed": passed_rows, "tasks": tasks_rows, "v": 1}


def select_tasks(
    candidates: list[dict],
    block_hash: str,
    cutoff_time: int,
    work: Path,
    *,
    domains_only: Iterable[str] | None = None,
    p: dict[str, int] = P,
    get: Callable = download,
    keep_trees: bool = False,
) -> dict:
    """Draw, fetch, verify and normalise tasks for a round, returning `{tasks, bytes, few, gone, stumbles}`.

    `gone` says for each project passed over with T_GONE why, and whether its host answered. It is for the log, and so
    is `stumbles`, the rows of `Stumbles`.

    `Refused` with F_UNREACHABLE: a source did not answer for minutes. Call again later for the same draw.
    """
    drawn = order(candidates, block_hash)
    if domains_only is not None:
        allowed = set(domains_only)
        drawn = {domain: rows for domain, rows in drawn.items() if domain in allowed}
    outcomes: dict[tuple[str, int], tuple[str, int | None]] = {}
    prepared: dict[tuple[str, int], dict] = {}
    found_hashes: dict[tuple[str, int], str | None] = {}
    gone: list[dict] = []
    stumbles = Stumbles()

    while (state := fix(drawn, outcomes, cutoff_time, p))["needed"] is not None:
        domain, position = state["needed"]
        slot = work / domain / f"{position:04d}"
        slot.mkdir(parents=True)
        source = drawn[domain][position]["source"]
        stumbles.tried[source] += 1
        try:
            info = _prepare_candidate(drawn[domain][position], slot, p, get, keep_trees, block_hash=block_hash)
            prepared[domain, position] = info
            outcomes[domain, position] = ("ok", info["old_tree_bytes"] + info["new_tree_bytes"])
        except Refused as refused:
            shutil.rmtree(slot, ignore_errors=True)
            if refused.code == "F_UNREACHABLE":
                raise  # not now. Another project in this place would make the draw depend on who was busy
            stumbles.note(source, refused)
            outcomes[domain, position] = (refused.code, None)
            found_hashes[domain, position] = getattr(refused, "found_sha256", None)
            if refused.code == "T_GONE":
                about = {"domain": domain, "position": position, "project": drawn[domain][position]["project"]}
                gone.append(about | {"answered": getattr(refused, "answered", True), "why": str(refused)})

    doc = _assemble_tasks(drawn, state, prepared, found_hashes, work, keep_trees)
    encoded = dump("tasks", doc)
    return {"bytes": encoded, "few": state["few"], "gone": gone, "stumbles": stumbles.rows(), "tasks": doc}


def check_task(row: dict) -> None:
    """Refuse a task record that lacks any required provenance field, official source URL or open licence."""
    check(TASK_ROW, row, "task")
    if not (row["old_files"] and row["new_files"]):
        raise ValueError("task needs non-empty old_files and new_files")
    source, domain = row["source"], row["domain"]
    if source not in SOURCES.get(domain, ()):
        raise Refused("T_TERMS", source)
    terms = record.terms_of(source)
    if not may_store(terms):
        raise Refused("T_TERMS", f"{source}: storing files is forbidden")
    origins = tuple(terms["files"].get("origins") or terms["ask"]["origins"])
    for side in ("old_files", "new_files"):
        for url, *_ in row[side]:
            if not in_origins(url, origins):
                raise Refused("T_TERMS", f"{url}: not an official link of {source}")
    lic_check = _weights_licence if domain == "weights" else open_licence
    if lic_check(row["licence"]) is None:
        raise Refused("T_TERMS", f"{row['licence']!r}: not on the open licence list")


def check_receipt_law(receipt: dict) -> None:
    """Verify a receipt holds canonical hashes, official links and an open-licensed task (TSK-02, LAW-02)."""
    load("receipt", dump("receipt", receipt), P["max_round_file_bytes"])
    check_task(receipt["task"])


def may_include_file(source: str, licence: str | None) -> bool:
    """Whether our source terms and the package's licence allow passing the file itself on (LAW-02)."""
    lic_check = _weights_licence if source in SOURCES["weights"] else open_licence
    return may_pass_on(record.terms_of(source)) and lic_check(licence) is not None
