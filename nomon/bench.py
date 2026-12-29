"""`nomon bench`: our codecs and public tools on two local files, beside each other (CLI-07).

Packages become tree streams by `nomon/tree.py`, snaps through `unsquashfs`, and every other file is a tree with one
file. So a patch is measured on the content, and the container is not rebuilt. A result counts only if it gives the new
stream back, byte for byte. No wallet is opened, and nothing here talks to a network.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
from hashlib import file_digest
from pathlib import Path
from typing import BinaryIO

from spec.formats import FILES, load

from . import score as scoring
from . import tree
from .jail import JailRefused
from .job import MAX_RESULT, CannotStart, File, Runner, find_runner

ROOT = Path(__file__).resolve().parent.parent
MODULES = ("pack.wasm", "unpack.wasm")
SCOPE = "content, container not rebuilt"
MEASURED = "time and memory are those of the whole process, for our codecs the runner with its compiler"
MIB = 1 << 20
BSDIFF_LIMIT = 128 * MIB  # of the old tree. bsdiff takes 17 times its size in memory
STRONG_LIMIT = 60 * MIB  # below it zstd gets level 19, above it 12, as in research/domain-study
TOOL_SECONDS = 1800
SNAP_SECONDS = 300
SNAP_HEADER = 64 * MIB
DATA_MARK = b"\n#\n# START OF DATA - DO NOT MODIFY\n#\n"
SNAP_LINE = re.compile(rb"((?:\\.|[^\\ \n])+) ([A-Za-z]) ([^\n]*)", re.DOTALL)
# {domain: where the build of its start line leaves the modules, and the command that builds them}
START_LINES = {
    "android": ("codecs/start/android/build/", "make -C codecs/start/android modules"),
    "native": ("codecs/start/native/build/", "make -C codecs/start/native modules"),
    "weights": (
        "codecs/target/wasm32-unknown-unknown/release/weights-",
        "cargo build --release --locked --target wasm32-unknown-unknown --manifest-path codecs/start/weights/Cargo.toml",
    ),
}
# Starts one tool in a small process of its own. Linux counts the memory of whoever starts a program as that of the
# program, so this process and not ours, which may hold hundreds of MiB, is the smallest peak that can be seen.
MEASURE = """
import json, os, sys, time
quiet = [(os.POSIX_SPAWN_OPEN, 1, os.devnull, os.O_WRONLY, 0)]
start = time.monotonic_ns()
_, status, used = os.wait4(os.posix_spawn(sys.argv[1], sys.argv[1:], {}, file_actions=quiet), 0)
print(json.dumps([time.monotonic_ns() - start, used.ru_maxrss, os.waitstatus_to_exitcode(status)]))
"""


# --- The two files ---------------------------------------------------------------------------------------------------


def snap_entries(header: bytes, spool: BinaryIO, limit: int, p: dict[str, int]) -> tuple[tree.Tree, int]:
    """The files that the header of a pseudo file lists, and the bytes that their content has together.

    A line is a path, a letter for the kind, and values. unsquashfs writes the content of the files one after another,
    so a file that claims another place is a lie, for example of a link whose target holds a line break.
    Only an empty file has no place that could be wrong, so such a link can add one of those.
    """
    found, size = tree.Tree(limit, p, spool), 0
    at = 0
    while at < len(header):
        line = SNAP_LINE.match(header, at)
        if line is None or header[line.end() : line.end() + 1] not in (b"\n", b""):
            raise tree.bad("a line of the listing of unsquashfs")
        at = line.end() + 1
        found.spend(tree.BLOCK)
        name, kind, values = re.sub(rb"\\(.)", rb"\1", line[1], flags=re.DOTALL), line[2].upper(), line[3].split()
        if name == b"/":
            continue
        if kind == b"D":
            found.folder(name)
        elif kind != b"R":
            found.link(name)
        elif len(values) < 6 or tree.number(values[5]) != size:
            raise tree.bad(f"the place of {name[:80]!r}")
        else:
            length = tree.number(values[4])
            found.file(name, length, lambda start=size, length=length: tree.part(spool, start, length))
            size += length
    return found, size


def unpack_snap(package: Path, output: Path, limit: int, p: dict[str, int]) -> dict:
    """The tree stream of a squashfs image. unsquashfs prints it, so no name in the image becomes a name on our disk."""
    program = shutil.which("unsquashfs")
    if program is None:
        raise CannotStart("There is no unsquashfs here. Install squashfs-tools to open a .snap.")
    command = [program, "-strict-errors", "-no-progress", "-quiet", "-no-xattrs", "-processors", "1", "-pf", "-"]
    with tempfile.TemporaryFile() as log, tempfile.TemporaryFile(dir=output.parent) as spool:
        with subprocess.Popen([*command, package.resolve()], stdout=subprocess.PIPE, stderr=log, env={}) as running:
            clock = threading.Timer(SNAP_SECONDS, running.kill)
            clock.start()
            try:
                assert running.stdout
                listing, end = bytearray(), -1
                while end < 0 and (piece := running.stdout.read(tree.CHUNK)):
                    seen = max(0, len(listing) - len(DATA_MARK))
                    listing += piece
                    if len(listing) > SNAP_HEADER:
                        raise tree.bad("too much besides the content")
                    end = listing.find(DATA_MARK, seen)
                header, _, content = bytes(listing).partition(DATA_MARK)
                found, size = snap_entries(header, spool, limit, p)
                while content:
                    size -= len(content)
                    if size < 0:
                        raise tree.bad("more content than the listing of unsquashfs names")
                    spool.write(content)
                    content = running.stdout.read(tree.CHUNK)
                failed = running.wait() or size
            finally:
                clock.cancel()
                running.kill()
        if failed:
            log.seek(0)
            raise tree.bad(f"unsquashfs: {log.read(200).decode(errors='replace').strip()}")
        try:
            return found.write(output)
        except BaseException:
            output.unlink(missing_ok=True)
            raise


def open_tree(path: Path, output: Path, limit: int, p: dict[str, int]) -> tuple[File, int]:
    """The tree stream of a file, and how many links and devices are not in it."""
    kind = next((kind for ending, kind in scoring.PACKAGES.items() if re.search(ending + "$", path.name)), None)
    if path.name.endswith(".snap"):
        made = unpack_snap(path, output, limit, p)
    elif kind:
        made = tree.unpack(kind, path, output, limit, p)
    else:
        return scoring.tree_of(path, output, limit, p), 0
    return File(output, made["bytes"], made["sha256"]), made["links_left_out"]


def domain_of(new: Path) -> str:
    """The domain that a file most likely belongs to. A file of plain numbers has the name of their type."""
    if new.name in ("bf16", "f16", "f32"):
        return "weights"
    return "android" if new.name.endswith(".apk") else "native"


# --- One row ---------------------------------------------------------------------------------------------------------


def row_of(name: str, command: str | None = None, **known) -> dict:
    keys = ("exact", "note", "pack_ms", "pack_peak_bytes", "patch_bytes", "unpack_ms", "unpack_peak_bytes")
    return dict.fromkeys(keys) | {"command": command, "tool": name} | known


def measured(command: list[str], timeout: int = TOOL_SECONDS) -> tuple[int, int]:
    """Run one program without an environment: zstd and xdelta3 would take options from one. Milliseconds, and the
    most memory that it held, in bytes."""
    with subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", MEASURE, *command],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={},
        start_new_session=True,
    ) as running:
        try:
            out, err = running.communicate(timeout=timeout)
        except BaseException:
            os.killpg(running.pid, signal.SIGKILL)
            raise
    if running.returncode:
        raise subprocess.CalledProcessError(running.returncode, command[0], stderr=err)
    spent, peak, code = json.loads(out)
    if code:
        raise subprocess.CalledProcessError(code, command[0], stderr=err)
    return max(1, round(spent / 1e6)), peak if sys.platform == "darwin" else peak * 1024


def least_memory() -> str:
    """Linux counts the process that starts a tool as well, so a smaller peak cannot be seen."""
    if sys.platform == "darwin":
        return ""
    return f"; less than {measured(['/bin/sh', '-c', ':'])[1] / MIB:.1f} MiB cannot be seen on this system"


def public_tools(old: File, new: File) -> dict[str, tuple[str, str]]:
    """{tool: how it packs, and how it unpacks}, with the options of research/domain-study, but one thread for all of them."""
    size = max(old.size, new.size)
    level, window = 19 if size < STRONG_LIMIT else 12, max(64 * MIB, size)
    return {
        "zstd_full": (f"zstd -q -f -T1 -{level} --long=27 NEW -o PATCH", "zstd -q -f -d --long=27 PATCH -o BACK"),
        "zstd_patch": (
            f"zstd -q -f -T1 -{level} --long=31 --patch-from=OLD NEW -o PATCH",
            "zstd -q -f -d --long=31 --patch-from=OLD PATCH -o BACK",
        ),
        "xdelta3": (
            f"xdelta3 -e -9 -S lzma -f -B {window} -s OLD NEW PATCH",
            f"xdelta3 -d -f -B {window} -s OLD PATCH BACK",
        ),
        "bsdiff": ("bsdiff OLD NEW PATCH", "bspatch OLD BACK PATCH"),
        "hdiffz": ("hdiffz -f -SD -p-1 -m-4 -c-lzma2-9-64m OLD NEW PATCH", "hpatchz -f OLD PATCH BACK"),
    }


def run_public(name: str, commands: tuple[str, str], old: File, new: File, work: Path) -> dict:
    """The row of one public tool."""
    row = row_of(name, commands[0])
    programs = {program: shutil.which(program) for program in (line.split()[0] for line in commands)}
    if missing := [program for program, path in programs.items() if path is None]:
        return row | {"note": f"not installed: {', '.join(missing)}"}
    if name == "bsdiff" and old.size > BSDIFF_LIMIT:
        return row | {"note": f"not run: it takes {17 * old.size / MIB:,.0f} MiB of memory for this old tree"}
    paths = {"OLD": old.path, "NEW": new.path, "PATCH": work / "patch", "BACK": work / "back"}
    try:
        for kind, line in zip(("pack", "unpack"), commands, strict=True):
            program, *options = line.split()
            # A path may hold a space, so it goes in after the split.
            filled = [re.sub("OLD|NEW|PATCH|BACK", lambda found: str(paths[found[0]]), option) for option in options]
            row[f"{kind}_ms"], row[f"{kind}_peak_bytes"] = measured([str(programs[program]), *filled])
        row["patch_bytes"] = paths["PATCH"].stat().st_size
        with paths["BACK"].open("rb") as back:
            row["exact"] = file_digest(back, "sha256").hexdigest() == new.sha256
    except (subprocess.SubprocessError, OSError) as error:
        said = (getattr(error, "stderr", None) or b"").decode(errors="replace").strip()
        return row_of(name, commands[0], note=f"failed: {error} {said}"[:300])
    finally:
        for name_ in ("PATCH", "BACK"):
            paths[name_].unlink(missing_ok=True)
    return row if row["exact"] else row | {"note": "the result is not the new tree"}


def processes(runner: Path, task: Path, *, jailed: bool) -> dict[str, int]:
    """Time and memory of the two processes of a codec, compiler included, as `measured` gives them for a public tool.

    `nomon score` gives the memory inside the codec and the time after the compiler, which are not comparable. So both
    jobs run once more. Nothing of ours may stand beside the runner in the jail. There it has measured itself.
    """
    row = {}
    for kind in ("pack", "unpack"):
        folder = task / kind
        if jailed:
            result = load("result", (folder / "out/result.json").read_bytes(), MAX_RESULT)
            spent = result["compile_ms"] + result["run_ms"]
            peak = int((folder / "log").read_text().splitlines()[-1].split()[-2])
        else:
            (folder / "again").mkdir()
            spent, peak = measured([str(runner), "run", str(folder / "job"), str(folder / "again")])
        row |= {f"{kind}_ms": spent, f"{kind}_peak_bytes": peak}
    return row


def codec_row(name: str, runner: Runner, work: Path, scored: dict, why: str) -> dict:
    """The row of a codec, from what `nomon score` found and left in the folder `work`."""
    if scored["code"] != "ok":
        # Only this code says that the codec gave a tree back, and a wrong one.
        return row_of(name, note=why, exact=False if scored["code"] == "X_HASH" else None)
    known = processes(runner.program, work / "task", jailed=bool(scored["jail"]))
    alone = (
        "in the jail the runner measures itself: without the start of the process, "
        "and it can also see a peak below the limit named above"
    )
    note = alone if scored["jail"] else None
    return row_of(name, note=note, exact=True, patch_bytes=scored["patch_bytes"]) | known


def start_line(runner: Runner, domain: str, old: File, new: File, work: Path, p: dict, *, jailed: bool) -> dict:
    """The row of our start line, if its modules were built here and are the ones that we recorded."""
    name = f"start:{domain}"
    place, build = START_LINES[domain]
    paths = {part: ROOT / (place + part) for part in MODULES}
    if not all(path.is_file() for path in paths.values()):
        return row_of(name, note=f"not built: {build}")
    modules = {}
    for part, path in paths.items():
        with path.open("rb") as module:
            modules[part] = File(path, path.stat().st_size, file_digest(module, "sha256").hexdigest())
    if not scoring.is_ours(modules):
        return row_of(name, note=f"the modules are not those of MODULES.sha256: {build}")
    work.mkdir()
    empty = dict.fromkeys(FILES["score"]) | {"code": "ok", "domain": domain}
    scored = scoring._run(runner, modules, old.path, new.path, empty, work, p, jailed=jailed)
    return codec_row(name, runner, work, *scored)


def codecs(holder: Path | None, domain: str, old: File, new: File, work: Path, p: dict, *, without_jail: bool) -> list:
    """The rows of the start line and of the record holder."""
    jailed = sys.platform == "linux" and not without_jail
    nobody = row_of("holder", note="none named: give the bundle of the record holder with --holder")
    try:
        runner = find_runner()
    except CannotStart as error:
        return [row_of(f"start:{domain}", note=str(error)), row_of("holder", note=str(error)) if holder else nobody]
    try:
        rows = [start_line(runner, domain, old, new, work / "start", p, jailed=jailed)]
    except (JailRefused, subprocess.SubprocessError) as error:
        rows = [row_of(f"start:{domain}", note=str(error))]
    if holder is None:
        return [*rows, nobody]
    place = work / "holder"
    place.mkdir()
    try:
        scored = scoring.score_in(place, runner, holder, old.path, new.path, p, domain, without_jail)
        return [*rows, codec_row("holder", runner, place, *scored)]
    except (CannotStart, JailRefused, subprocess.SubprocessError) as error:
        return [*rows, row_of("holder", note=str(error))]


# --- The table -------------------------------------------------------------------------------------------------------


def bench(old: Path, new: Path, p: dict, domain: str | None, holder: Path | None, without_jail: bool) -> dict:
    """Everything that `--json` prints."""
    domain = domain or domain_of(new)
    if holder and not holder.is_dir():
        raise CannotStart(f"There is no folder {holder}.")
    said = {"domain": domain, "measure": MEASURED + least_memory(), "scope": SCOPE, "v": 1}
    # Trees and patches can be large. TMPDIR says where they go.
    with tempfile.TemporaryDirectory(prefix="nomon-") as folder:
        work, room, trees = Path(folder), p["max_task_bytes"], []
        for side, path in (("old", old), ("new", new)):
            with path.open("rb") as file:
                shipped = file_digest(file, "sha256").hexdigest()
            stream, links = open_tree(path, work / side, room, p)
            room -= stream.size
            trees.append(stream)
            said[side] = {
                "links_left_out": links,
                "path": str(path),
                "shipped_bytes": path.stat().st_size,
                "shipped_sha256": shipped,
                "tree_bytes": stream.size,
                "tree_sha256": stream.sha256,
            }
        rows = codecs(holder, domain, *trees, work, p, without_jail=without_jail)
        rows += [run_public(name, lines, *trees, work) for name, lines in public_tools(*trees).items()]
    return said | {"results": rows}


def percent(size: int, whole: int) -> str:
    return f"{100 * size / whole:.2f}%" if whole else "-"


def show(said: dict) -> str:
    """The same for people, as a table that can be pasted. A size never stands without time and memory (SCO-09)."""
    lines = [f"{said['scope']}, domain {said['domain']}", said["measure"]]
    for side in ("old", "new"):
        file = said[side]
        lines += [
            f"{side}  {file['path']}",
            f"     shipped {file['shipped_bytes']:,} B, sha256 {file['shipped_sha256']}",
            f"     content {file['tree_bytes']:,} B, sha256 {file['tree_sha256']}, links left out {file['links_left_out']}",
        ]
    lines += [
        "",
        "| tool | patch bytes | % of new | % of shipped | pack ms | pack MiB | unpack ms | unpack MiB | exact |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---|",
    ]
    new, notes = said["new"], []
    for row in said["results"]:
        if row["exact"]:
            size = row["patch_bytes"]
            cells = [
                f"{size:,}",
                percent(size, new["tree_bytes"]),
                percent(size, new["shipped_bytes"]),
                *(
                    cell
                    for kind in ("pack", "unpack")
                    for cell in (f"{row[f'{kind}_ms']:,}", f"{row[f'{kind}_peak_bytes'] / MIB:,.1f}")
                ),
                "yes",
            ]
        else:
            cells = ["-"] * 7 + ["-" if row["exact"] is None else "NO"]
        lines.append(f"| {row['tool']} | {' | '.join(cells)} |")
        notes += [f"{row['tool']}: {text}" for text in (row["note"], row["command"]) if text]
    return "\n".join([*lines, "", *notes])
