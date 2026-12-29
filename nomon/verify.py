"""Recompute signed rounds, using the same jobs as a miner and no wallet.

A localnet archive includes observations from the disposable chain. Public
networks also require a fresh reading of every referenced finalized block.
"""

import hashlib
import json
import shutil
import stat
import sys
import tempfile
import traceback
from functools import cached_property
from operator import itemgetter
from pathlib import Path
from types import SimpleNamespace

from spec import records, weights
from spec.codes import Refused
from spec.cost import saving, unpacker_share
from spec.entries import cutoff_block, season
from spec.formats import (
    DOMAINS,
    RESULT_NUMBERS,
    check,
    digest,
    encode,
    fits,
    load,
    read_preference,
    read_text,
    tagged,
    write_text,
)
from spec.rewards import domain_shares
from spec.steering import snapshot_blocks, steer, support
from spec.tasks import eligible

from .chain import Block, Chain
from .fetch import Reply, _read_regular, download, download_name, local
from .job import File, check_codec, find_runner
from .listing import Listing
from .preferences import Log, confirm, mining, owners_then, season_file, snapshot
from .receipts import (
    ReceiptMismatch,
    build_receipts,
    load_foreign,
    missed_rounds,
    refuse_crowd,
    verify_receipt,
    verify_round_dir,
)
from .round import HOST_CODES, TEXT_BLOCK, RoundConfig
from .score import is_ours, jail_line
from .sources.package import GoneFile, _digest_file, fetch_file
from .sources.snapshot import old as old_package
from .sources.tasks import select_tasks
from .sources.web import Failed
from .verdict import NotChecked, verdict
from .versions import at, corrections, line, signers, validators, versions

# context.json is not signed, so its form is checked here before anything reads it.
NOTED = {"block": "int", "hash": "hash", "text": "text"}
REPORT = {"commits": [{"<text>": NOTED}], "owner": "account", "plan_hash": "hash", "registered": ["account"]}
SOURCE_BLOCK = {"hash": "hash", "number": "int", "time": "int"}


def check_text(row, who, text, first, last, chain):
    """Require the original text in its inclusion block, even after a later commitment replaced it."""
    height = row["block"]
    if type(height) is not int or not first <= height <= last or row["text"] != text or not fits("hash", row["hash"]):
        raise ReceiptMismatch("wrong commitment text, block or hash")
    if chain is not None:
        at = chain.block(height, row["hash"])
        field = ["raw", text.encode().hex(), None]
        if not any(
            item["hotkey"] == who and item["block"] == height and field in item["fields"]
            for item in chain.commitments(at)
        ):
            raise ReceiptMismatch(f"missing commitment at {height}")


def _commitments(header, report, validators, unjudged, p, chain):
    """Returns {validator: hash} of what each said about its own results."""
    n, files, cut = header["round"], header["files"], header["cutoff_block"]
    commits = report["commits"]
    maker = commits[0] if commits else {}
    needed = [(maker, "lists_committed"), (maker, "tasks_selected")]
    needed += [(row, "result_committed") for who, row in zip(validators, commits, strict=True) if who not in unjudged]
    for row, event in needed:
        if event not in row:
            raise ReceiptMismatch(f"missing commitment {event} of round {n}")
    check_text(
        maker["lists_committed"],
        validators[0],
        write_text("l", n, files["candidates.json"], files["bundles.json"]),
        cut + p["list_block"],
        cut + p["list_deadline_block"],
        chain,
    )
    check_text(
        maker["tasks_selected"],
        validators[0],
        write_text("t", n, files["tasks.json"]),
        header["selection_block"],
        cut + p["start_block"],
        chain,
    )
    said = {}
    for who, row in zip(validators, commits, strict=True):
        if who in unjudged and "result_committed" not in row:
            continue
        _, _, said[who], *_ = (*read_text(row["result_committed"]["text"]), "", "")
        seen = write_text("s", n, said[who])
        check_text(
            row["result_committed"], who, seen, maker["tasks_selected"]["block"], cut + p["publish_block"], chain
        )
    return said


def _read(path, p):
    return _read_regular(path, p["max_round_file_bytes"], "F_SIZE")


def _notes(raw, name):
    """Nobody signs these files, so they may hold anything."""
    refuse_crowd(name, raw)
    try:
        found = json.loads(raw)
    except RecursionError:
        raise ReceiptMismatch(f"{name} is nested too deeply") from None
    if not isinstance(found, dict):
        raise ReceiptMismatch(f"{name} is no object")
    return found


def _source_clock(root, ctx, p):
    """A localnet trial can use the timestamps of an earlier recorded feed."""
    raw = _read(root / "inputs.json", p)
    blocks = ctx.get("source_blocks")
    check([SOURCE_BLOCK, SOURCE_BLOCK], blocks, "source_blocks")
    cut, close = blocks
    if (
        hashlib.sha256(raw).hexdigest() != ctx.get("inputs_sha256")
        or _notes(raw, "inputs.json").get("blocks") != blocks
    ):
        raise ReceiptMismatch("source window differs from recorded inputs")
    if not cut["time"] < close["time"] or not cut["number"] < close["number"]:
        raise ReceiptMismatch("invalid source window")
    return cut["time"], close["time"]


def _from_host(rows, url, path, *more, **headers):
    """From the address in the list. The archive of Debian drops an old package within days, and then
    snapshot.debian.org still has it, at the pace of sources/debian.toml. Never run this on our server, nor as a job
    there: that host refuses it."""
    debs = {
        address: (row[f"version_{side}"], size, sha)
        for row in rows
        if row["source"] == "debian"
        for side in ("old", "new")
        for address, size, sha, _ in row[f"{side}_files"]
    }
    try:
        fetch_file(download, {"waits_seconds": (5, 30)}, url, path, *more, **headers)
    except GoneFile as gone:
        if url not in debs or "status 404" not in str(gone):
            raise
        try:
            path.write_bytes(old_package(url, *debs[url]))
        except (Failed, ValueError) as error:  # ValueError: a strange name or a strange reply
            raise Refused("T_GONE", f"{gone}, and {error}") from None


def _draw(cache, work, files, header, window, p, fetch=None):
    """Re-run selection, including rejected pairs. Returns the projects that were passed over because a file had
    vanished. Nobody can show that later, so the draw goes on as if it were true and the caller cannot say `match`.
    `fetch` is the reader's folder for what the archive lacks. A host that does something wrong accuses no validator."""
    rows = files["candidates"]
    gone = [row for row in files["tasks"]["passed"] if row["code"] == "T_GONE"]
    lost = {url for row in gone for url, *_ in row["old_files"] + row["new_files"]}
    objects = {url: sha for row in rows for url, _, sha, _ in row["old_files"] + row["new_files"]}
    for task in files["tasks"]["tasks"]:
        for url, _, sha, _ in task["old_files"] + task["new_files"]:
            if objects.get(url) is None:
                objects[url] = sha

    fetched = {}  # each new range, with the name that it gets once the draw agrees with it
    doubtful = set()  # the addresses of all ranges that are not from the archive

    def cached(url, dest, size, *more, headers=None):
        if url in lost:
            raise Refused("T_GONE", f"{url}: status 404")
        # A range has no hash of its own. The tree hashes in tasks.json decide whether the sample is right.
        part = headers and headers["Range"]
        sha = download_name(url, headers) if part else objects.get(url) or ""
        if not fits("hash", sha):
            raise NotChecked(f"missing source digest for {url}")
        src = cache / "source-cache" / sha
        missing = None if src.exists() else f"missing {part or f'source file {sha}'} of {url}"
        if missing:
            if fetch is None:
                raise NotChecked(missing)
            src = fetch / sha
            doubtful.update([url] if part else [])
            # A file that was spoiled on the reader's own disk is fetched again.
            good = src.is_file() and (src.stat().st_size == size if part else _digest_file(src)[1] == sha)
        if missing and fetch and not good:
            fetch.mkdir(parents=True, exist_ok=True)
            new = src.with_name(f"{sha}.new")
            try:
                _from_host(rows, url, new, size, *more, headers=headers or {})
            except Refused as refused:
                why = str(refused).split(f"{url}: ")[-1]
                if " leads to " in why:
                    why += ": a proxy on this computer may answer for the name service"
                raise NotChecked(f"{missing}: {why}") from None
            if part:
                fetched[new] = src
                src = new
            elif _digest_file(new)[1] == sha:
                new.replace(src)
            else:
                new.unlink()
                raise NotChecked(f"{missing}: the host sends other bytes")
        found = src.stat().st_size
        if not src.is_file() or found > size or (part and found != size):
            raise ReceiptMismatch(f"invalid source file {sha}")
        with src.open("rb") as source:
            if not part and hashlib.file_digest(source, "sha256").hexdigest() != sha:
                raise ReceiptMismatch(f"source hash mismatch {sha}")
        shutil.copyfile(src, dest)
        return Reply(url, None, None, dest.stat().st_size, sha)

    cut, close = window
    if any(not cut < row["first_seen"] <= close for row in rows):
        raise ReceiptMismatch("candidate outside the source window")
    for row in rows:
        eligible(row, cut, p)
    try:
        rebuilt = select_tasks(rows, header["selection_hash"], cut, work, p=p, get=cached, keep_trees=True)
        _compare_tasks(files["tasks"], rebuilt["tasks"], gone, rows, doubtful, fetch)
        for new, src in fetched.items():
            new.replace(src)
    finally:
        for new in fetched:
            new.unlink(missing_ok=True)
    return [row["project"] for row in gone]


def _compare_tasks(signed, rebuilt, gone, rows, doubtful, fetch=None):
    """Hold the draw against the signed one. `doubtful` are the addresses whose ranges came from the host, now or for
    an earlier run, into the folder `fetch`."""
    found = {(row["domain"], row["position"]): row["found_sha256"] for row in gone}
    for row in rebuilt["passed"]:
        row["found_sha256"] = found.get((row["domain"], row["position"]), row["found_sha256"])
    if signed == rebuilt:
        return
    # A range has no hash, so a wrong one cannot be told from a wrong task. In every other domain it can.
    open_to_doubt = {
        row["domain"] for row in rows for url, *_ in row["old_files"] + row["new_files"] if url in doubtful
    }
    one, two = (
        [row for key in ("passed", "tasks") for row in t[key] if row["domain"] not in open_to_doubt]
        for t in (signed, rebuilt)
    )
    if one != two or not open_to_doubt:
        raise ReceiptMismatch("task draw or unpacked content differs")
    names = ", ".join(sorted(doubtful))
    raise NotChecked(f"the ranges in {fetch} or from the host do not give the signed tasks: {names}")


def _starts(ctx, cache, work, runner, p, without_jail):
    starts = {}
    for domain, key in ctx["start"].items():
        if domain not in DOMAINS or not fits("hash", key):
            raise ReceiptMismatch("invalid start line")
        folder = cache / "materials" / key
        letters, manifest = local(folder, None, p)
        if manifest != key or domain[0] not in letters:
            raise ReceiptMismatch("start bundle differs from the declared start line")
        doc, modules = _modules(folder, p)
        if not is_ours(modules):
            raise ReceiptMismatch("unrecognized start-line modules")
        charge = _charge(folder, work / domain, runner, p, without_jail or sys.platform != "linux")
        starts[domain] = {"manifest": key, "charged_bytes": charge, "terms": doc["terms"]}
    return starts


def _modules(folder, p):
    doc = load("manifest", _read(folder / "manifest.json", p), p["max_manifest_bytes"])
    return doc, {name: File(folder / name, **doc["files"][name]) for name in ("pack.wasm", "unpack.wasm")}


def _charge(folder, work, runner, p, without_jail):
    checked = check_codec(runner, _modules(folder, p)[1], work, p, without_jail=without_jail)
    if checked["code"] in HOST_CODES:
        raise NotChecked(f"this computer could not check the bundle {folder.name}: {checked['code']}")
    if checked["code"] != "ok":
        raise Refused(checked["code"], f"the bundle {folder.name} cannot be admitted")
    return unpacker_share(checked["compressed"], p)


def _check_charges(rows, scored, materials, work, runner, rules, without_jail):
    """Hold the charges in the list against the bundles. Those of `scored` entries stand in receipts, which are measured
    with their jobs."""
    for row in rows:
        if row["state"] != "admitted":
            if (row["charged_bytes"], row["mirror"]) != (None, None):
                raise ReceiptMismatch(f"{row['entry']} is not admitted and has a charge or a mirror")
        elif row["entry"] not in scored:
            folder, p = materials / row["manifest"], rules[row["rules"]]
            if local(folder, None, p)[1] != row["manifest"]:
                raise ReceiptMismatch(f"another bundle than that of {row['entry']}")
            if row["charged_bytes"] != _charge(folder, work / row["manifest"], runner, p, without_jail):
                raise ReceiptMismatch(f"wrong charge of {row['entry']}")


def _job(row):
    return row["round"], row["domain"], row["index"], row["entry"]


def _scores(folder, work, starts, runner, facts, state, rules, tasks, without_jail, unstable):
    """Check the exact job set and reconstruct each rival cost before testing a challenger. One more run says nothing
    about the `unstable` jobs, where the validators had different results."""
    receipts = build_receipts(folder, fuel_hash=runner.fuel, start_bundles=starts, past_tasks=tasks)
    by_job = {_job(item["result"]): item for item in receipts}
    costs = {}
    while needed := records.needed(state, facts, rules):
        for job in sorted(needed, key=lambda item: item["role"] == "challenger"):
            key = _job(job)
            if key not in by_job or by_job[key]["result"]["role"] != job["role"]:
                raise ReceiptMismatch(f"missing or wrong receipt for {key}")
            item = by_job.pop(key)
            task = item["task"]
            pair = work / str(job["round"]) / job["domain"] / f"{task['position']:04d}"
            rival = job.get("rival")
            cost = costs[(*key[:3], rival)] if rival is not None else None
            if key in unstable:
                costs[key] = None
                loss = {
                    "code": "X_UNSTABLE",
                    "saving_ppm": saving(None, cost, rules[item["entry_rules"]]["cap_ppm"]),
                    "v": 1,
                }
                facts["results"].append(item["result"] | dict.fromkeys(RESULT_NUMBERS) | loss)
                continue
            bundle = folder.parent.parent / "materials" / item["bundle"]
            rebuilt = verify_receipt(
                item,
                bundle,
                pair / "old.tree",
                pair / "new.tree",
                runner,
                rules[item["rules"]],
                rival_cost=cost,
                without_jail=without_jail,
            )
            costs[key] = rebuilt["cost"]
            facts["results"].append(rebuilt)
    if by_job or len(receipts) != len(facts["results"]):
        raise ReceiptMismatch("extra or duplicate results")
    facts["results"].sort(key=_job)
    return receipts


def _claims(log, number, previous, files, chain):
    """(season, claims). The first scored round of a season brings its stake table, also after a void or missed one."""
    p, current = log.p, season(number, log.p)
    if current == previous[0]:
        if "stakes" in files:
            raise ReceiptMismatch("unexpected stake table")
        return previous
    if "stakes" not in files:
        raise ReceiptMismatch(f"missing stake table of season {current}")
    before = previous[1] if previous[0] == current - 1 else {}
    blocks = snapshot_blocks(current, log.network["first_cutoff"], p)
    table = files["stakes"]
    if [block for block, _ in table["blocks"]] != blocks or table["season"] != current:
        raise ReceiptMismatch("wrong stake window")
    if chain is None:
        return current, _local_claims(log, current, before, table)
    keys = sorted({row["hotkey"] for row in files["bundles"] if row["domains"]})
    miners = mining(files["bundles"], chain.owners(chain.block(blocks[-1]), keys))
    snapshots, ours = [snapshot(chain, b) for b in blocks], owners_then(log.network, table)
    expected = season_file(log, current, snapshots, miners, before, ours)
    if table != expected:
        raise ReceiptMismatch("stake table differs from finalized snapshots")
    return current, expected["claims"]


def _local_claims(log, current, previous, table):
    """The signed localnet snapshot carries the minimum stake per account."""
    amounts = {row["coldkey"]: int(row["alpha"]) for row in table["rows"]}
    total = sum(amounts.values())
    votes = {k: read_preference(v["text"])["domains"] for k, v in log.standing(current).items() if k in amounts}
    backing = support(amounts, votes, DOMAINS)
    if table["total"] != str(total) or table["support"] != {d: str(int(s * total)) for d, s in backing.items()}:
        raise ReceiptMismatch("stake sums differ")
    expected_claims = steer(backing, previous, log.p)
    if table["claims"] != expected_claims:
        raise ReceiptMismatch("steering differs")
    return expected_claims


def _settle(state, facts, book, files, claims, report, rules, base, version):
    p = rules[facts["rules"]]
    state, changes = records.step(state, facts, rules)
    computed = {
        "records": changes,
        "evidence": state["evidence"],
        "state": {k: v for k, v in state.items() if k != "evidence"},
    }
    for kind, rebuilt in computed.items():
        if files[kind] != rebuilt:
            raise ReceiptMismatch(f"{kind}.json differs from replay")
    book.extend(changes)
    paid = {}
    ran = {item["domain"] for item in facts["tasks"]}
    for domain in DOMAINS:
        line = state["domains"].get(domain, {}).get("line", [])
        paid[domain], _ = domain_shares(line, book, domain, facts["round"], domain in ran, p)
    owner = report["owner"]
    vectors = weights.weights(paid, base, claims, facts["registered"], owner, p)
    plans = weights.plans(vectors, owner, facts["team"], facts["round"], report["plan_block"], version)
    if plans != files["weights"]:
        raise ReceiptMismatch("weight plans differ from replay")
    return state


def _check_header(header, number, name, network, version):
    p = version.p
    cut = cutoff_block(number, network["first_cutoff"], p)
    expected = {
        "round": number,
        "network": name,
        "netuid": network["netuid"],
        "cutoff_block": cut,
        "rules": version.rules,
        "spec": version.spec,
    }
    if header["state"] == "published":
        expected.update(selection_block=cut + p["round_blocks"], plan_block=cut + p["plan_block"])
    for key, value in expected.items():
        if header[key] != value:
            raise ReceiptMismatch(f"round {number} has a different {key}")


def _read_chain(chain, header, report, p):
    cut = chain.block(header["cutoff_block"], header["cutoff_hash"])
    close = chain.block(cut.number + p["list_block"])
    chain.block(header["selection_block"], header["selection_hash"])
    at = chain.block(header["plan_block"], report["plan_hash"])
    if chain.hotkeys(at) != report["registered"] or chain.owner_hotkey(at) != report["owner"]:
        raise ReceiptMismatch("registered hotkeys at the plan block differ")
    return cut.time, close.time


def _measured(files):
    rows = files.get("measured", [])
    if len(rows) != len(files["results"]):
        raise ReceiptMismatch("missing job measurements")
    for result, measured in zip(files["results"], rows, strict=True):
        if _job(result) != _job(measured):
            raise ReceiptMismatch("measurements belong to a different job")
        if result["code"] != "ok":
            continue  # The result has no numbers then, but the machine did measure something.
        if any(result[k] != measured[k] for k in ("fuel_pack", "fuel_unpack")):
            raise ReceiptMismatch("measurements belong to a different job")
        if any(measured[k] is None for k in ("pack_ms", "pack_peak_bytes", "unpack_ms", "unpack_peak_bytes")):
            raise ReceiptMismatch("missing time or memory")
    return [result | measured for result, measured in zip(files["results"], rows, strict=True)]


def _readings(folder, p):
    """(hash, rows) of what one validator read back after it had sent the weights."""
    path = folder / "chain.json"
    if not path.exists():
        return None, []
    data = _read(path, p)
    rows = load_foreign("chain", data, p["max_round_file_bytes"])
    if {row["mechanism"] for row in rows} != {0, 1}:
        raise ReceiptMismatch("incomplete chain readings")
    return digest("chain", data), rows


def _linked(header, last):
    """Whether a summary follows the last one. A null second hash says that no reading of the weights was known when it
    was signed."""
    return header["previous"] == last[0] and header["previous_chain"] in (None, last[1])


def _peer(folder, peer, header, last, validator, p, replaced):
    """Both validators sign the common files. Measurements and the two predecessor hashes are individual. One that
    caught up signs that it has no measurements of its own."""
    shared = {name: _read(folder / name, p) for name in header["files"]}
    shared |= {name: _read(peer / name, p) for name in ("round.json", "round.sig")}
    if (peer / "measured.json").exists():
        shared["measured.json"] = _read(peer / "measured.json", p)
    checked = verify_round_dir(shared, validator_hotkey=validator, max_bytes=p["max_round_file_bytes"])
    other, files = checked["round"], checked["files"]
    expected = header | {key: other[key] for key in ("corrects", "previous", "previous_chain", "runner", "own")}
    if other != expected or other["corrects"] != replaced or (last and not _linked(other, last)):
        raise ReceiptMismatch(f"round or predecessor differs for {validator}")
    if "measured" in files:
        _measured(files)
    return (checked["round_hash"], _readings(peer, p)[0]), other["own"], files.get("measured")


def _refuse_links(root):
    """Whoever hands an archive on can put anything beside the signed files. A link would lead to other files of the
    reader, and a device may never end. So look at all that can be read before any of it is."""
    archive = [root, root.parent / "source-cache", root.parent / "materials", *root.parents[1].glob("engine.db*")]
    for top in archive:
        if not top.exists(follow_symlinks=False):
            continue
        for path in (top, *(() if top.is_symlink() else top.rglob("*"))):  # rglob enters no folder behind a link
            if stat.S_IFMT(path.lstat().st_mode) not in (stat.S_IFREG, stat.S_IFDIR):
                raise NotChecked(f"the archive may hold only files and folders, not {path}")


def _context(root, p):
    ctx = _notes(_read(root / "context.json", p), "context.json")
    required = {"validators": list, "team": list, "start": dict, "rounds": list, "genesis": str}
    if any(not isinstance(ctx.get(key), kind) for key, kind in required.items()):
        raise ReceiptMismatch("invalid archive context")
    for key, form in {"rounds": [REPORT], "start": {"<domain>": "hash"}, "team": ["account"]}.items():
        check(form, ctx[key], key)
    keys = ctx["validators"]
    if not keys or not all(fits("account", key) for key in keys) or len(keys) != len(set(keys)):
        raise ReceiptMismatch("invalid or duplicate validators")
    return ctx


class Replay:
    """Follow the signed history up to the requested result. Never use the published state as the next input."""

    def __init__(self, root, name, networks, work, without_jail, fetch=None):
        _refuse_links(root)
        self.root, self.cache, self.work = root, root.parent, work
        self.name, self.without_jail, self.fetch = name, without_jail, fetch
        self.fixes = networks.get(name, {}).get("corrections", [])
        self.versions = versions(name)
        self.p = self.versions[-1].p  # for the clock and for limits, as in the engine
        self.rules = {version.rules: version.p for version in self.versions}
        ctx = self.context = _context(root, self.p)
        self.validators = ctx["validators"]
        self.peers: dict = dict.fromkeys(self.validators[1:])  # {hotkey: its last round and reading}
        self.chain = None
        if name == "localnet":
            zero = load_foreign("round", _read(root / "0/round.json", self.p), self.p["max_round_file_bytes"])
            self.network = {"genesis": ctx["genesis"], "netuid": zero["netuid"], "first_cutoff": zero["cutoff_block"]}
            self.window, self.version = _source_clock(root, ctx, self.p), RoundConfig.version_key
        else:
            net = self.network = networks[name]
            self.version = net["weights_version"]
            newest = len(ctx["rounds"]) - 1
            if ctx["genesis"] != net["genesis"] or self.validators != signers(net, newest):
                raise ReceiptMismatch("unexpected network or validator")
            if ctx["team"] != [row["hotkey"] for row in net["miners"]]:
                raise ReceiptMismatch("wrong team list")
            self.chain = Chain(net)
        self.runner = find_runner()
        self.starts = _starts(ctx, self.cache, work / "starts", self.runner, self.p, without_jail)
        self.state = records.new()
        self.book, self.preferences = [], []
        self.signed = []  # the preferences as they were signed first, before any correction
        self.tasks, self.cutoffs, self.claims = {}, {}, (-1, {})
        self.last = (None, None)
        self.folder, self.missed, self.late = None, [], []
        self.receipts, self.unproven = [], []

    def _rules(self, number):
        return at(self.versions, number)

    def _counting(self, number):
        """The validators that count in a round, the list maker first. On a local network all of them do."""
        return validators(self.network, number) if "validators" in self.network else self.validators

    @cached_property
    def listing(self):
        return Listing(self.name, self.network, self.versions, self.chain)

    def _gap(self, folder, number):
        """Prove every round without a folder since the last publication, and keep its cutoff hash."""
        earlier = -1 if self.folder is None else int(self.folder.name.split("-")[0])
        rounds = range(earlier + 1, number)
        if not rounds:
            return
        if self.chain is None:
            if self.folder is None:
                raise ReceiptMismatch("missing first round")
            found = missed_rounds(self.folder, folder, self.validators[0], self.p)
            check({"<text>": "hash"}, found, "cutoff hashes in engine.db")
            self.cutoffs |= found
        else:
            for n in rounds:
                cut = cutoff_block(n, self.network["first_cutoff"], self.p)
                # As in the engine: with two texts nobody can tell what the list maker stands for. Others do not count then.
                texts = {who: self.listing._result_text(who, n) for who in self._counting(n)}
                if any(texts.values()) or texts.get(self.validators[0]) == "":
                    raise ReceiptMismatch(f"round {n} has a result text without its files")
                self.cutoffs[str(n)] = self.chain.block(cut).hash
        self.missed.extend(rounds)

    def _peer_folder(self, who, name):
        return self.root / "peer" / (who if len(self.peers) > 1 else "") / name

    def _replaced(self, base, number):
        """The name of the folder that counts for a round in `base`, and the hash of the round.json that it corrects."""
        network = {"corrections": self.fixes}
        folders = line(network, number, lambda name: digest("round", _read(base / name / "round.json", self.p)))
        for fix, (_, replaced) in zip(corrections(network, number, sys.maxsize), folders[1:], strict=True):
            if base == self.root and number == fix["round"] and replaced != fix["corrects"]:
                raise ReceiptMismatch(f"networks.toml corrects another round {number} than this one")
        return folders[-1]

    def _original(self, head, files):
        """The round that this one corrects. All that our mistake did not touch has to be as it was, and what was paid
        has to follow from the weights of then."""
        number = head["round"]
        fixes = [fix for fix in self.fixes if fix["round"] <= number < fix["from_round"]]
        named = {entry for fix in fixes for entry in fix["entries"]}
        first = verify_round_dir(
            self.root / str(number),
            validator_hotkey=self.validators[0],
            max_bytes=self.p["max_round_file_bytes"],
        )
        old, was = first["round"], first["files"]
        void = not was or any(fix["round"] == number and not fix["entries"] for fix in fixes)
        if void == bool(files):
            raise ReceiptMismatch(f"the correction of round {number} {'has to' if void else 'may not'} be void")
        same = ["cutoff_hash", "selection_block", "selection_hash", "plan_block"] if files and was else ["cutoff_hash"]
        if any(head[key] != old[key] for key in same):
            raise ReceiptMismatch(f"the correction of round {number} has other blocks")
        if was:
            self._check_readings(self.root / str(number), number, was["weights"], self._report(old))
            self.signed += was["preferences"]
        if not files:
            return old
        # Those of a round that has become void stand in the next one.
        if self.preferences + files["preferences"] != self.signed:
            raise ReceiptMismatch(f"the correction of round {number} has other preferences")
        for name in ("candidates", "tasks"):
            if files[name] != was[name]:
                raise ReceiptMismatch(f"the correction of round {number} has another {name}.json")
        for name, key in (("bundles", itemgetter("entry")), ("results", _job)):
            before = {key(row): row for row in was[name] if row["entry"] not in named}
            for row in files[name]:
                # Against another rival the same result counts for something else.
                known = before.get(key(row), row)
                if any(known[k] != row[k] for k in known.keys() - {"role", "saving_ppm"}):
                    raise ReceiptMismatch(f"the correction of round {number} names no {row['entry']} and changes it")
        return old

    def _report(self, head):
        """What the archive notes of the chain for a round."""
        return self.context["rounds"][head["round"]] | {"plan_block": head["plan_block"]}

    def _engine(self, report):
        """The rules of the engine with the chain, or with what an archive notes of it."""
        if self.chain is not None:
            return self.listing
        archive = SimpleNamespace(
            block=lambda number: Block(number, "", 0),
            head=lambda: Block(0, "", 0),  # The notes hold no other commitment, and what they lack is not known.
            hotkeys=lambda _: report["registered"],
            owner_hotkey=lambda _: report["owner"],
        )
        network = self.network | {"validators": [{"hotkey": who} for who in self.validators]}
        return Listing(self.name, network, self.versions, archive)

    def _text(self, letter, number, cut):
        """[block, *hashes] of the text of the list maker that counts."""
        if self.validators[0] not in self._counting(number):
            return None
        return self.listing._find_validator_text(
            self.validators[0], letter, number, cut + self._rules(number).p[TEXT_BLOCK[letter]]
        )

    def _check_standing(self, head, said, unjudged):
        """A signer can replace its text until the block that the rules name for it. Only there do all validators see
        the same, so an archive made from an earlier or later text is of another round than theirs."""
        number, files, cut = head["round"], head["files"], head["cutoff_block"]
        for letter, names in (("l", ("candidates.json", "bundles.json")), ("t", ("tasks.json",))):
            found = self._text(letter, number, cut)
            if found is None or found[1:] != [files[name] for name in names]:
                stands = f"stands at the {TEXT_BLOCK[letter]}"
                raise ReceiptMismatch(f"another text than that of {', '.join(names)} {stands}")
        for who in self._counting(number):
            text = self.listing._result_text(who, number)
            if text == "":
                if who not in self.peers:
                    raise ReceiptMismatch(f"more than one result text of the list maker {who} stands on chain")
                # Another validator counts as late, as in the engine. That is no fault of this archive.
                said.pop(who, None)
                self.late.append({"name": who, "round": number})
            elif who in unjudged:
                # It may have lost its data after it said this. The text still tells what it had.
                said.pop(who, None)
                said |= {who: text} if text else {}
            elif text != said.get(who):
                raise ReceiptMismatch(f"another result text of {who} stands at the publish_block")

    def _unstable(self, folder, head, results, report, said):
        """After a disagreement the validators sign other results than they had on chain. The rule of the engine says
        whether those explain the change. Returns the jobs where they differ for good."""
        if all(seen == tagged("seen", who, head["files"]["results.json"]) for who, seen in said.items()):
            return set()
        engine, number = self._engine(report), head["round"]
        for path in (folder / "results.json", *(self.root / "results" / folder.name).glob("*.json")):
            raw = _read(path, self.p)
            for who in self.validators:
                engine.peers.put_results(who, number, digest("results", raw), raw)
        try:
            engine._check_changes(number, results, said)
        except Refused as error:
            if error.code == "F_UNREACHABLE":
                raise NotChecked(str(error)) from error
            raise
        return {_job(row) for row in results if row["code"] == "X_UNSTABLE"}

    def _check_readings(self, folder, number, plans, report):
        """Each reading has to pay what the plans say, to the hotkeys at its block. An archive holds only those at the
        plan block, so there a difference proves nothing."""
        engine = self._engine(report)
        try:
            for place in (folder, *(self._peer_folder(who, folder.name) for who in self._counting(number)[1:])):
                _, rows = _readings(place, self.p)
                for plan in plans if rows else ():
                    engine._check_reading(plan, [row for row in rows if row["mechanism"] == plan["mechanism"]])
        except Refused as error:
            if self.chain is None:
                raise NotChecked(f"only the chain can explain a reading of round {folder.name}: {error}") from error
            raise

    def _peers(self, folder, head):
        """The other validators signed the same round. Returns those that did not judge it themselves, and what one that
        did has measured."""
        unjudged, measured = {self.validators[0]} if head["own"] is None else set(), []
        for who in self._counting(head["round"])[1:]:
            # What a validator signed before it counted is not in the archive, so its first link leads out of it.
            last = self.peers[who] or ((None, None) if who in self._counting(0) else None)
            base = self._peer_folder(who, "")
            name, replaced = self._replaced(base, head["round"])
            self.peers[who], own, rows = _peer(folder, base / name, head, last, who, self.p, replaced)
            unjudged |= {who} if own is None else set()
            measured = measured or rows or []
        return unjudged, measured

    # `draw` and `scores` take nearly all the time. Who checks only a sample of the tasks replaces these two.

    def draw(self, files, head, window):
        return _draw(
            self.cache, self.work / str(head["round"]), files, head, window, self._rules(head["round"]).p, self.fetch
        )

    def scores(self, folder, facts, unstable):
        return _scores(
            folder,
            self.work,
            self.starts,
            self.runner,
            facts,
            self.state,
            self.rules,
            self.tasks,
            self.without_jail,
            unstable,
        )

    def step(self, number):
        (name, replaced), version = self._replaced(self.root, number), self._rules(number)
        folder = self.root / name
        verified = verify_round_dir(
            folder,
            previous_record_hash=self.state["previous"],
            next_record_sequence=self.state["sequence"],
            validator_hotkey=self.validators[0],
            max_bytes=self.p["max_round_file_bytes"],
        )
        head, files = verified["round"], verified["files"]
        _check_header(head, number, self.name, self.network, version)
        if head["corrects"] != replaced:
            raise ReceiptMismatch(f"round {number} does not name the round that it corrects")
        if not _linked(head, self.last):
            raise ReceiptMismatch(f"round {number} has a broken link to its predecessor")
        self._gap(folder, number)
        unjudged, others = self._peers(folder, head)
        self.last, self.folder = (verified["round_hash"], _readings(folder, self.p)[0]), folder
        self.cutoffs[str(number)] = head["cutoff_hash"]
        old = self._original(head, files) if replaced else head
        if not files:
            self.receipts = []
            if any(reading for _, reading in (self.last, *filter(None, self.peers.values()))):
                raise ReceiptMismatch(f"void round {number} has a reading of weights")
            if self.chain is not None:  # On a local network the signatures of the validators have to do.
                self.chain.block(head["cutoff_block"], head["cutoff_hash"])
                if not replaced and self._text("t", number, head["cutoff_block"]):
                    raise ReceiptMismatch(f"round {number} has a tasks text without its files")
            return []
        if any(row["rules"] not in self.rules for row in files["bundles"]):
            raise ReceiptMismatch(f"round {number} has an entry under unknown rules")
        report = self._report(head)
        if replaced:  # What the validators said then was about the old files, and a wrong one may have said nothing.
            unjudged = set(self._counting(number))
        said = _commitments(old, report, self._counting(number), unjudged, version.p, self.chain)
        if self.chain is not None:
            self._check_standing(old, said, unjudged)
        if not said:
            raise ReceiptMismatch(f"round {number} has results, but no result text of a validator counts")
        if replaced:
            unstable = {_job(row) for row in files["results"] if row["code"] == "X_UNSTABLE"}
        else:
            unstable = self._unstable(folder, head, files["results"], report, said)
        if self.chain is None:
            window = self.window
            unseen = {
                row["entry"]: row["reason"] or row["state"]
                for row in files["bundles"]
                if row["state"] in ("fetched", "refused")
            }
        else:
            window = _read_chain(self.chain, head, report, version.p)
            unseen = self.listing.check(number, files["bundles"], self.state)
        gone = self.draw(files, head, window)
        # A refused entry stands in several lists and is one statement, and so is a codec that is not stable.
        known = {(row["name"], row["code"]) for row in self.unproven}
        words = [*unseen.items(), *((entry, "X_UNSTABLE") for entry in sorted({job[3] for job in unstable}))]
        words = [item for item in words if item not in known] + [(project, "T_GONE") for project in gone]
        self.unproven += [{"code": code, "name": name, "round": number} for name, code in words]
        for task in files["tasks"]["tasks"]:
            self.tasks[number, task["domain"], task["index"]] = task
        known = digest("preference", encode(self.preferences[-1])) if self.preferences else None
        self.preferences.extend(files["preferences"])
        if not replaced:
            self.signed = [*self.preferences]
        log = Log(self.network, version.p, self.preferences, known)
        if self.chain is not None:
            confirm(self.chain, log, {entry["block"] for entry in files["preferences"]})
        self.claims = _claims(log, number, self.claims, files, self.chain)
        facts = {
            "round": number,
            "void": 0,
            "cutoff_hashes": self.cutoffs,
            "team": self.context["team"],
            "start": self.context["start"],
            "registered": report["registered"],
            "rules": head["rules"],
            "tasks": files["tasks"]["tasks"],
            "bundles": files["bundles"],
            "results": [],
        }
        if lost := {row["domain"] for row in files["results"] if row["role"] == "start"} - self.starts.keys():
            raise ReceiptMismatch(f"no start line for {', '.join(sorted(lost))}")
        measured = _measured({"measured": others} | files)
        self.receipts = self.scores(folder, facts, unstable)
        _check_charges(
            files["bundles"],
            {row["entry"] for row in files["results"] if _job(row) not in unstable},
            self.cache / "materials",
            self.work / "charges" / str(number),
            self.runner,
            self.rules,
            self.without_jail,
        )
        if files["results"] != facts["results"]:
            raise ReceiptMismatch(f"round {number} results differ")
        self.state = _settle(
            self.state, facts, self.book, files, self.claims[1], report, self.rules, version.base, self.version
        )
        if not replaced:
            self._check_readings(folder, number, files["weights"], report)
        else:
            others = [(self.peers[who], self._peer_folder(who, "")) for who in self._counting(number)[1:]]
            if any(
                last[1] != _readings(base / str(number), self.p)[0] for last, base in [(self.last, self.root), *others]
            ):
                raise ReceiptMismatch(f"the correction of round {number} has another reading of the weights")
        return measured


def verify(path, name, networks, without_jail=False, fetch=None):
    receipt = path.is_file()
    folder = path.parent if receipt else path
    word = folder.name.split("-")[0]
    if not word.isdecimal() or str(int(word)) != word:
        raise ReceiptMismatch("expected a numbered round folder")
    number = int(word)
    with tempfile.TemporaryDirectory(prefix="nomon-verify-") as tmp:
        replay = Replay(folder.parent, name, networks, Path(tmp), without_jail, fetch)
        replay.fixes = [fix for fix in replay.fixes if fix["round"] <= number]
        if folder.name != (counts := replay._replaced(folder.parent, number)[0]):
            why = "".join(f" {fix['reason']}" for fix in replay.fixes if number < fix["from_round"])
            raise ReceiptMismatch(f"round {number} is corrected, and the folder that counts is {counts}.{why}")
        if number >= len(replay.context["rounds"]):
            raise ReceiptMismatch(f"missing round {number} commitments")
        for i in range(number):
            if (folder.parent / str(i)).exists():
                replay.step(i)
        results = replay.step(number)
        if receipt:
            requested = load_foreign("receipt", _read(path, replay.p), replay.p["max_round_file_bytes"])
            if requested not in replay.receipts:
                raise ReceiptMismatch("receipt is not in the signed round")
        words = ", ".join(f"{row['name']} {row['code']} (round {row['round']})" for row in replay.unproven)
        reason = f"all else matches, but {len(replay.unproven)} statement(s) of the validators have no proof: {words}"
        return {
            "status": "not checked" if words else "match",
            "reason": reason if words else None,
            "unproven": replay.unproven,
            "round": number,
            "hash": replay.last[0],
            "missed": replay.missed,
            "late": replay.late,
            "record_head": replay.state["previous"],
            "commitments": "archive" if replay.chain is None else "finalized",
            "results": results,
            "jail": int(sys.platform == "linux" and not without_jail),
        }


def show(result):
    """Print a round that matches, for a person."""
    print(f"round {result['round']} match {result['hash']} (commitments from {result['commitments']})")
    for row in result["late"]:
        print(f"{row['name']} had several result texts in round {row['round']}, so they do not count")
    if result["missed"]:
        print(f"rounds that no validator judged: {', '.join(map(str, result['missed']))}")
    for row in result["results"]:
        print(f"{row['domain']} {row['index']} {row['entry']} match {row['code']}", end="")
        if row["code"] == "ok":
            for op in ("pack", "unpack"):
                print(f"  {op} {row[op + '_ms']} ms {row[op + '_peak_bytes']} B {row['fuel_' + op]} fuel", end="")
            print(f"  {row['patch_bytes']} B patch, {row['cost']} B charged", end="")
        print()
    print(jail_line(result["jail"]))


def _reason(text, target):
    """What went wrong, with paths as docs/formats.md writes them: from the folder that holds the rounds."""
    rounds = target.parent.parent if target.is_file() else target.parent
    return text.replace(f"{rounds}/", "").replace(f"{rounds.parent}/", "../")


def command(args, networks):
    result: dict
    target = args.target.absolute()  # the archive is around the folder, also for a target such as `3`
    try:
        result = verdict(lambda: verify(target, args.network, networks, args.without_jail, args.fetch))
    except Exception:  # noqa: BLE001 - whatever it is, it is ours
        traceback.print_exc()
        print("nomon verify itself failed. This says nothing about the round.", file=sys.stderr)
        return 3
    if result["status"] != "match":
        result["reason"] = _reason(result["reason"], target)
    if args.json:
        print(json.dumps(result, sort_keys=True))
    elif result["status"] == "match":
        show(result)
    else:
        print(result["status"], result["reason"], file=sys.stderr)
    return int(result["status"] != "match")
