"""`nomon score`: one codec, one update, on this computer, by the path that a round takes (CLI-04).

The bundle is judged as if it had been fetched. Both files become tree streams. The codec packs and unpacks them in the
runner, and the cost is worked out by the rules in spec/. On Linux the runner runs inside the OS jail of `nomon/jail.py`
unless `--without-jail` is given. Outside Linux there is no OS jail, so only our own start-line bundles run unasked.
"""

import hashlib
import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

from spec.codes import Refused
from spec.cost import result_row, unpacker_share
from spec.formats import DOMAINS, FILES, PATH_BYTES, RESULT_NUMBERS, rules_hash, spec_hash, tree_head

from . import tree
from .fetch import local
from .job import CannotStart, File, Runner, check_codec, run_task

START_LINE = Path(__file__).resolve().parent.parent / "codecs/start"
# {ending of a name: the kind of package}. Every other file is a tree stream already, or a tree with one file.
PACKAGES = {r"\.deb": "deb", r"\.whl": "wheel", r"\.apk": "apk", r"\.(tar|tgz|tar\.[a-z0-9]+)": "tar"}


def is_stream(path: Path) -> bool:
    """Whether a file reads as a tree stream from its first byte to its last (docs/formats.md, section 4)."""
    at, before, size = 0, b"", path.stat().st_size
    with path.open("rb") as file:
        while at < size:
            file.seek(at)
            head = file.read(PATH_BYTES + 32)  # a path, and room for the size behind it
            name, _, rest = head.partition(b"\0")
            try:
                length = int(rest.partition(b"\n")[0])
                known = tree_head(name.decode(), length)
            except ValueError:
                return False
            if name <= before or length < 0 or not head.startswith(known):
                return False
            at, before = at + len(known) + length, name
    return at == size


def tree_of(path: Path, output: Path, limit: int, p: dict[str, int]) -> File:
    """Write the tree stream of a package or a file to `output`. A single file keeps its name as its path."""
    kind = next((kind for ending, kind in PACKAGES.items() if re.search(ending + "$", path.name)), "file")
    if kind == "file" and path.stat().st_size > limit:
        raise Refused("T_SIZE", "the tree is over the limit")
    if kind != "file" or not is_stream(path):
        made = tree.unpack(kind, path, output, limit, p, path.name)
        return File(output, made["bytes"], made["sha256"])
    shutil.copyfile(path, output)
    size = output.stat().st_size
    if size > limit:
        raise Refused("T_SIZE", "the tree is over the limit")
    with output.open("rb") as stream:
        return File(output, size, hashlib.file_digest(stream, "sha256").hexdigest())


def is_ours(modules: dict[str, File]) -> bool:
    """Whether both modules are those of one of our start lines, whose hashes stand beside their source."""
    wanted = {(file.sha256, name) for name, file in modules.items()}
    lists = [path.read_text().splitlines() for path in START_LINE.glob("*/MODULES.sha256")]
    return any(wanted == {tuple(line.split()) for line in lines} for lines in lists)


def _domain(letters: str, wanted: str | None) -> str:
    """The domain that the codec runs in."""
    entered = [domain for domain in DOMAINS if domain[0] in letters]
    if wanted is None and len(entered) > 1:
        raise CannotStart(f"The bundle enters {' and '.join(entered)}. Name one of them with --domain.")
    if wanted not in (None, *entered):
        raise CannotStart(f"The bundle does not enter {wanted}, but {' and '.join(entered)}.")
    return wanted or entered[0]


def score(
    runner: Runner,
    folder: Path,
    old: Path,
    new: Path,
    p: dict,
    domain: str | None = None,
    without_jail: bool = False,
) -> tuple[dict, str]:
    """Return the file `score` of docs/formats.md, section 8, and why it was refused, if it was.

    On Linux the runner runs in the OS jail unless `without_jail` is set. Outside Linux there is no jail, so only our
    own start-line bundles (`MODULES.sha256`) run unless `without_jail` is set.
    """
    # Trees and patches can be large. TMPDIR says where they go.
    with tempfile.TemporaryDirectory(prefix="nomon-") as work:
        return score_in(Path(work), runner, folder, old, new, p, domain, without_jail)


def score_in(
    work: Path, runner: Runner, folder: Path, old: Path, new: Path, p: dict, domain: str | None, without_jail: bool
) -> tuple[dict, str]:
    """`score`, with the files of its jobs in the empty folder `work`."""
    jailed = sys.platform == "linux" and not without_jail
    row = dict.fromkeys(FILES["score"]) | {
        "code": "ok",
        "fuel": runner.fuel,
        "jail": 0,
        "machine": runner.target,
        "rules": rules_hash(),
        "spec": spec_hash(),
        "tree_tool": hashlib.sha256(Path(tree.__file__).read_bytes()).hexdigest(),
        "v": 1,
        "wasmtime": runner.wasmtime,
    }
    try:
        letters, row["bundle"] = local(folder, None, p)
        files = json.loads((folder / "manifest.json").read_bytes())["files"]
        modules = {name: File(folder / name, **files[name]) for name in ("pack.wasm", "unpack.wasm")}
        if not (jailed or without_jail or is_ours(modules)):
            raise CannotStart(
                f"This bundle holds code that is not ours, and the OS jail requires Linux (this host is "
                f"{sys.platform}). The runner alone keeps it from files, network and clock. If that is enough for "
                f"you, say --without-jail."
            )
        row["domain"] = _domain(letters, domain)
        return _run(runner, modules, old, new, row, work, p, jailed=jailed)
    except Refused as refused:
        return row | {"code": refused.code}, str(refused)


def _run(
    runner: Runner,
    modules: dict,
    old: Path,
    new: Path,
    row: dict,
    work: Path,
    p: dict,
    *,
    jailed: bool = False,
) -> tuple[dict, str]:
    """Everything that needs the two files. Fills the row."""
    before = tree_of(old, work / "old", p["max_task_bytes"], p)
    after = tree_of(new, work / "new", p["max_task_bytes"] - before.size, p)
    for side, stream in (("old", before), ("new", after)):
        row |= {f"{side}_tree_bytes": stream.size, f"{side}_tree_sha256": stream.sha256}
    row["jail"] = int(jailed)
    checked = check_codec(runner, modules, work / "check", p, without_jail=not jailed)
    if checked["code"] != "ok":
        failed = work / "check" / ("unpack.wasm" if (work / "check/unpack.wasm").exists() else "pack.wasm")
        return row | {"code": checked["code"]}, _reason(failed, checked["code"])
    row["charged_bytes"] = unpacker_share(checked["compressed"], p)
    first, second = run_task(runner, modules, before, after, work / "task", p, without_jail=not jailed)
    for kind, result in (("pack", first), ("unpack", second or {})):
        row |= {f"{kind}_ms": result.get("run_ms"), f"{kind}_peak_bytes": result.get("memory")}
    # The rules want a place in a round, and copy it into their answer, where nobody reads it.
    place = {"domain": row["domain"], "entry": "", "index": 0, "role": "start", "round": 0}
    judged = result_row(place, after.sha256, row["charged_bytes"], first, second, p)
    row |= {key: judged[key] for key in ("code", *RESULT_NUMBERS)}
    failed = work / "task" / ("unpack" if second is not None else "pack")
    return row, "" if row["code"] == "ok" else _reason(failed, row["code"])


def _reason(job_dir: Path, code: str) -> str:
    """The code, and what the runner said about the failing job, for example which import it does not know."""
    log = job_dir / "log"
    lines = log.read_text(errors="replace").splitlines() if log.is_file() else []
    if lines and lines[0].startswith("Wasmtime "):
        lines = lines[1:]
    if lines and lines[-1].startswith("peak memory of the process:"):
        lines = lines[:-1]
    said = " ".join(lines)
    if not said:
        return code
    return said if said.startswith(code) else f"{code}: {said}"


def show(row: dict) -> str:
    """The same for people. A size never stands without the time and the memory that it took (SCO-09)."""
    lines = []
    if row["code"] == "ok":
        lines += [
            f"cost    {row['cost']:,} bytes: {row['patch_bytes']:,} of the patch, {row['charged_bytes']:,} for the unpacker",
            f"trees   {row['old_tree_bytes']:,} bytes to {row['new_tree_bytes']:,} bytes, domain {row['domain']}",
        ]
        for kind in ("pack", "unpack"):
            fuel, seconds, peak = int(row[f"fuel_{kind}"]), row[f"{kind}_ms"] / 1000, row[f"{kind}_peak_bytes"] / 2**20
            lines.append(f"{kind:7} {seconds:,.2f} s, {peak:,.1f} MiB of memory at most, {fuel:,} fuel")
        lines.append(f"result  {row['output_sha256']}, the new tree byte for byte")
    return "\n".join([*lines, jail_line(row["jail"])])


def jail_line(jailed: int) -> str:
    if jailed:
        return "jail    bubblewrap under systemd, probe refused every attempt"
    return "jail    none: only the runner keeps the codec from files, network and clock"
