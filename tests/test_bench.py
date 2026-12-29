"""`nomon bench`: codecs and public tools on two local files, with size, memory, time and exactness (CLI-07)."""

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

import pytest

from nomon import bench, cli
from nomon.job import File, find_runner
from spec.codes import Refused
from spec.formats import DOMAINS, dump
from spec.params import load as parameters
from tests.test_score import PROGRAM, bundle_of, needs_runner, parts  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
DEB_PAIR = [ROOT / f"tests/recorded/debian/sniproxy_0.7.0-{n}_arm64.deb" for n in (2, 4)]
P = parameters("testnet")
BEFORE, AFTER = b"alpha " * 2000 + b"beta " * 1000, b"alpha " * 2000 + b"gamma " * 1000
needs_squashfs = pytest.mark.skipif(shutil.which("mksquashfs") is None, reason="squashfs-tools are not installed")
needs_zstd = pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd is not installed")


def packed(path: Path, content: bytes) -> Path:
    """A package of the kind that the name says, with one file."""
    if path.suffix in (".whl", ".apk"):
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("a/file", content)
    elif path.name.endswith(".tar.gz"):
        with tarfile.open(path, "w:gz", format=tarfile.USTAR_FORMAT) as archive:
            info = tarfile.TarInfo("a/file")
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    else:
        path.write_bytes(content)
    return path


def snap(path: Path, files: dict[str, bytes], *pseudo: str) -> Path:
    """A real squashfs image. `pseudo` adds what no plain user can create, in the language of mksquashfs."""
    root = path.with_suffix(".root")
    for name, content in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(content)
    root.mkdir(exist_ok=True)
    extra = path.with_suffix(".pseudo")
    extra.write_text("".join(f"{line}\n" for line in pseudo))
    command = ["mksquashfs", root, path, "-noappend", "-no-xattrs", "-quiet", "-no-progress", "-pf", extra]
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
    return path


@pytest.fixture
def run_bench(monkeypatch, capsys):
    """The command as a user types it: exit code, standard output and standard error."""

    def call(*args) -> tuple[int, str, str]:
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "bench", *map(str, args)])
        code = cli.main()
        said = capsys.readouterr()
        return code, said.out, said.err

    return call


def rows(out: str) -> dict[str, dict]:
    return {row["tool"]: row for row in json.loads(out)["results"]}


def is_measured(row: dict) -> bool:
    """A tiny job of the runner may take less than a millisecond, but nothing runs in no memory."""
    times, peaks = ([row[f"{kind}_{what}"] for kind in ("pack", "unpack")] for what in ("ms", "peak_bytes"))
    return row["exact"] and row["patch_bytes"] > 0 and min(times) >= 0 and min(peaks) > 0


@needs_zstd
@pytest.mark.parametrize("ending", [".whl", ".apk", ".tar.gz", ".bin"])
def test_two_versions_give_a_table_with_size_memory_and_time(run_bench, tmp_path, ending):
    old, new = packed(tmp_path / f"tool-1{ending}", BEFORE), packed(tmp_path / f"tool-2{ending}", AFTER)
    code, out, err = run_bench(old, new, "--json")
    assert (code, err) == (0, "")
    said = json.loads(out)
    assert said["scope"] == "content, container not rebuilt"
    assert said["domain"] == ("android" if ending == ".apk" else "native")
    assert said["new"]["shipped_bytes"] == new.stat().st_size
    path = b"tool-2.bin" if ending == ".bin" else b"a/file"
    assert said["new"]["tree_bytes"] == len(path + b"\0%d\n" % len(AFTER) + AFTER)
    assert is_measured(rows(out)["zstd_patch"])
    # Whoever is missing stands in the table with the reason, so that nobody takes the table for complete.
    assert {"holder", f"start:{said['domain']}", "zstd_full", "zstd_patch", "xdelta3", "bsdiff", "hdiffz"} == set(
        rows(out)
    )
    assert all(row["note"] for row in rows(out).values() if not row["exact"])


def test_every_domain_has_a_start_line_and_the_table_says_how_to_build_it(run_bench, tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "find_runner", lambda: None)  # nothing is built here, so nothing would run in it
    monkeypatch.setattr(bench, "ROOT", tmp_path)
    old, new = packed(tmp_path / "app-1.apk", BEFORE), packed(tmp_path / "app-2.apk", AFTER)
    for domain in DOMAINS:
        assert (ROOT / f"codecs/start/{domain}/MODULES.sha256").is_file()
        _, out, _ = run_bench(old, new, "--json", "--domain", domain)
        note = rows(out)[f"start:{domain}"]["note"]
        assert note.startswith("not built: ") and f"codecs/start/{domain}" in note


@needs_zstd
def test_the_table_names_scope_shipped_size_options_and_every_measure(run_bench):
    code, out, err = run_bench(*DEB_PAIR)
    assert (code, err) == (0, "")
    assert "content, container not rebuilt" in out
    assert f"shipped {DEB_PAIR[1].stat().st_size:,} B" in out
    assert "| tool | patch bytes | % of new | % of shipped | pack ms | pack MiB | unpack ms | unpack MiB |" in out
    assert "zstd -q -f -T1 -19 --long=31 --patch-from=OLD NEW -o PATCH" in out


def test_every_cell_of_the_table_is_the_number_that_its_column_names():
    names = {"links_left_out": 0, "path": "x", "shipped_sha256": "x", "tree_sha256": "x"}
    old = names | {"shipped_bytes": 7, "tree_bytes": 9}
    new = names | {"shipped_bytes": 5_000, "tree_bytes": 20_000}
    numbers = {"pack_ms": 1_111, "pack_peak_bytes": 22 << 20, "unpack_ms": 333, "unpack_peak_bytes": 4_444 << 20}
    good = bench.row_of("good", exact=True, patch_bytes=1_000) | numbers
    bad, absent = bench.row_of("bad", exact=False), bench.row_of("absent")
    said = {"domain": "native", "measure": "how", "old": old, "results": [good, bad, absent], "scope": "what"}
    table = bench.show(said | {"new": new})
    assert "| good | 1,000 | 5.00% | 20.00% | 1,111 | 22.0 | 333 | 4,444.0 | yes |" in table
    assert "| bad | - | - | - | - | - | - | - | NO |" in table
    assert "| absent | - | - | - | - | - | - | - | - |" in table
    assert "how" in table.splitlines()

    table = bench.show(said | {"new": new | {"shipped_bytes": 0, "tree_bytes": 0}})
    assert "| good | 1,000 | - | - | 1,111 | 22.0 | 333 | 4,444.0 | yes |" in table


def test_size_time_and_memory_are_those_of_the_tool(tmp_path, monkeypatch):
    tool = tmp_path / "bin/zstd"
    tool.parent.mkdir()
    tool.write_text(
        f"#!{sys.executable}\nimport pathlib, sys, time\n"
        f"kept, last = pathlib.Path({str(tmp_path / 'kept')!r}), pathlib.Path(sys.argv[-1])\n"
        "if '-d' in sys.argv:\n    last.write_bytes(kept.read_bytes())\n"
        "else:\n    much = b'x' * (150 << 20)\n    kept.write_bytes(pathlib.Path(sys.argv[-3]).read_bytes())\n"
        "    last.write_bytes(bytes(1234))\n    time.sleep(0.5)\n"
    )
    tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tool.parent))
    said = bench.bench(*DEB_PAIR, P, None, None, False)
    row = next(row for row in said["results"] if row["tool"] == "zstd_patch")
    assert (row["exact"], row["patch_bytes"]) == (True, 1234)
    assert 500 <= row["pack_ms"] < 100_000
    assert 150 << 20 <= row["pack_peak_bytes"] < 1 << 30
    assert 1 << 20 <= row["unpack_peak_bytes"] < 100 << 20


def test_the_public_tools_get_the_options_of_the_study(tmp_path, monkeypatch):
    small, large = File(tmp_path / "a", 1_000, ""), File(tmp_path / "b", 200 << 20, "")
    packs = {name: pack for name, (pack, _) in bench.public_tools(small, small).items()}
    assert packs == {
        "bsdiff": "bsdiff OLD NEW PATCH",
        "hdiffz": "hdiffz -f -SD -p-1 -m-4 -c-lzma2-9-64m OLD NEW PATCH",
        "xdelta3": "xdelta3 -e -9 -S lzma -f -B 67108864 -s OLD NEW PATCH",
        "zstd_full": "zstd -q -f -T1 -19 --long=27 NEW -o PATCH",
        "zstd_patch": "zstd -q -f -T1 -19 --long=31 --patch-from=OLD NEW -o PATCH",
    }
    tools = bench.public_tools(large, small)
    assert " -12 " in tools["zstd_patch"][0] and " -B 209715200 " in tools["xdelta3"][0]
    for name in ("bsdiff", "bspatch"):
        (tmp_path / name).write_text("#!/bin/sh\nexit 9\n")
        (tmp_path / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert "not run: it takes 3,400 MiB" in bench.run_public("bsdiff", tools["bsdiff"], large, small, tmp_path)["note"]


def test_both_trees_together_have_one_limit(tmp_path):
    old, new = packed(tmp_path / "a.bin", BEFORE), packed(tmp_path / "b.bin", AFTER)
    with pytest.raises(Refused) as refused:
        bench.bench(old, new, P | {"max_task_bytes": len(BEFORE) + len(AFTER)}, None, None, False)
    assert refused.value.code == "T_SIZE"


@needs_runner
def test_the_start_line_and_a_holder_run_by_the_path_of_a_round(
    run_bench,
    tmp_path,
    monkeypatch,
    parts,  # noqa: F811
):
    monkeypatch.setenv("NOMON_RUNNER", str(PROGRAM))
    monkeypatch.setattr(bench, "ROOT", tmp_path)
    release = tmp_path / "codecs/target/wasm32-unknown-unknown/release"
    release.mkdir(parents=True)
    for kind in ("pack", "unpack"):
        (release / f"weights-{kind}.wasm").write_bytes(parts[f"{kind}.wasm"])
    for side, content in (("old", bytes(4_000)), ("new", bytes(3_990) + b"0123456789")):
        (tmp_path / side).mkdir()
        (tmp_path / side / "bf16").write_bytes(content)
    given = [tmp_path / "old/bf16", tmp_path / "new/bf16", "--without-jail", "--json"]
    holder = bundle_of(tmp_path / "holder", "w", parts)
    code, out, err = run_bench(*given, "--holder", holder)
    assert (code, err) == (0, "")
    assert is_measured(rows(out)["start:weights"])
    # Memory and time are those of the process with its compiler, and not what the codec had inside it.
    inside, _ = bench.scoring.score(find_runner(), holder, tmp_path / "old/bf16", tmp_path / "new/bf16", P, None, True)
    for row in (rows(out)["start:weights"], rows(out)["holder"]):
        assert all(row[f"{kind}_peak_bytes"] > inside[f"{kind}_peak_bytes"] + (2 << 20) for kind in ("pack", "unpack"))
        assert min(row["pack_ms"], row["unpack_ms"]) > 0
    assert rows(out)["holder"]["patch_bytes"] == rows(out)["start:weights"]["patch_bytes"]

    # A stale or changed build is not the start line.
    changed = release / "weights-unpack.wasm"
    changed.write_bytes(changed.read_bytes() + b"\0\x02\x01x")
    code, out, _ = run_bench(*given)
    assert code == 0
    assert rows(out)["start:weights"]["exact"] is None
    assert "MODULES.sha256" in rows(out)["start:weights"]["note"]


@needs_runner
def test_a_codec_that_restores_something_else_ends_with_1(run_bench, tmp_path, monkeypatch, parts):  # noqa: F811
    monkeypatch.setenv("NOMON_RUNNER", str(PROGRAM))
    wrong = {"code": "X_HASH", "patch_bytes": None}
    unjailed = []
    monkeypatch.setattr(bench.scoring, "score_in", lambda *given: unjailed.append(given[-1]) or (wrong, "X_HASH"))
    given = [*DEB_PAIR, "--holder", bundle_of(tmp_path / "holder", "n", parts), "--json"]
    code, out, err = run_bench(*given)
    assert (code, rows(out)["holder"]["exact"]) == (1, False)
    assert "holder" in err
    run_bench(*given, "--without-jail")
    assert unjailed == [False, True], "a stranger's codec runs without a jail only if the user says so"


def test_in_the_jail_the_runner_measures_itself(tmp_path):
    for number, kind in enumerate(("pack", "unpack"), 1):
        (tmp_path / kind / "out").mkdir(parents=True)
        result = dict.fromkeys(("compressed", "fuel", "output")) | {"code": "ok", "compile_ms": 100, "machine": "m"}
        result |= {"memory": 5, "run_ms": number, "v": 1, "wasmtime": "49.0.1"}
        (tmp_path / kind / "out/result.json").write_bytes(dump("result", result))
        (tmp_path / kind / "log").write_text(f"Wasmtime 49.0.1\npeak memory of the process: {number}000 bytes\n")
    program = File(tmp_path / "none", 0, "")
    assert bench.processes(program.path, tmp_path, jailed=True) == {
        "pack_ms": 101, "pack_peak_bytes": 1_000, "unpack_ms": 102, "unpack_peak_bytes": 2_000,
    }  # fmt: skip


@needs_zstd
def test_one_wrong_byte_ends_with_1(run_bench, tmp_path, monkeypatch):
    real = shutil.which("zstd")
    fake = tmp_path / "bin/zstd"
    fake.parent.mkdir()
    fake.write_text(
        f'#!/bin/sh\n{real} "$@" || exit\ncase "$*" in *" -d "*) '
        'for last; do :; done; printf X | /bin/dd of="$last" bs=1 seek=3 conv=notrunc 2>/dev/null;; esac\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(fake.parent))
    code, out, err = run_bench(*DEB_PAIR, "--json")
    assert code == 1
    assert "zstd_full, zstd_patch" in err
    assert rows(out)["zstd_patch"]["exact"] is False


def test_a_tool_that_talks_without_end_or_fails_does_not_hang(tmp_path):
    loud = tmp_path / "loud"
    loud.write_text(
        "#!/bin/sh\ni=0\nwhile [ $i -lt 4000 ]; do echo 'a long line of warnings from a tool' >&2; i=$((i+1)); done\n"
    )
    loud.chmod(0o755)
    ms, peak = bench.measured([str(loud)], timeout=60)
    assert ms > 0 and peak > 0
    with pytest.raises(subprocess.CalledProcessError):
        bench.measured(["/bin/sh", "-c", "exit 3"])
    with pytest.raises(subprocess.TimeoutExpired):
        bench.measured(["/bin/sleep", "60"], timeout=1)


def test_the_memory_is_that_of_the_tool_and_not_ours():
    ballast = b"x" * (200 << 20)
    assert bench.measured(["/bin/sh", "-c", "exit 0"])[1] < 32 << 20
    del ballast


@needs_zstd
def test_it_works_without_a_network_and_without_a_wallet(tmp_path):
    """The kernel refuses every connection of the command and of all that it starts, and the home folder is empty."""
    if sys.platform == "darwin":
        cut = ["/usr/bin/sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"]
    else:
        cut = ["bwrap", "--unshare-net", "--dev-bind", "/", "/"]
    if shutil.which(cut[0]) is None:
        pytest.skip(f"{cut[0]} is not installed")
    probe = "import socket; socket.create_connection(('192.0.2.1', 443), 5)"
    refused = subprocess.run([*cut, sys.executable, "-c", probe], capture_output=True, text=True, check=False)
    # The words of Python, so that a sandbox which does not start cannot pass for a network that is cut off.
    error = "PermissionError: [Errno 1]" if sys.platform == "darwin" else "OSError: [Errno 101]"
    assert error in refused.stderr, refused.stderr
    command = [*cut, sys.executable, "-m", "nomon.cli", "bench", *map(str, DEB_PAIR), "--json"]
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "PYTHONPATH": str(ROOT)}
    done = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    assert is_measured(rows(done.stdout)["zstd_patch"])
    assert not (tmp_path / ".bittensor/wallets").exists()


def test_what_is_missing_ends_with_2(run_bench, tmp_path, monkeypatch):
    code, _, err = run_bench(*DEB_PAIR, "--holder", tmp_path / "no_bundle")
    assert code == 2 and "no_bundle" in err
    code, _, err = run_bench(tmp_path / "nothing", DEB_PAIR[1])
    assert code == 2 and "nothing" in err
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("NOMON_RUNNER", str(tmp_path / "none"))
    code, _, err = run_bench(*DEB_PAIR)
    assert code == 2 and "no tool" in err
    code, _, err = run_bench(packed(tmp_path / "a.snap", b""), DEB_PAIR[1])
    assert code == 2 and "squashfs-tools" in err


# --- Snaps -----------------------------------------------------------------------------------------------------------


@needs_squashfs
def test_a_snap_becomes_the_stream_of_its_files(tmp_path):
    files = {"b.txt": b"two", "a/1 2.txt": b"one", "a/empty": b"", "c\\\nd": b"3"}
    (tmp_path / "x.root").mkdir()
    (tmp_path / "x.root/b.hard").write_bytes(b"two")
    (tmp_path / "x.root/b.txt").hardlink_to(tmp_path / "x.root/b.hard")
    image = snap(
        tmp_path / "x.snap",
        files,
        "null c 666 0 0 1 3",
        "pipe i 644 0 0 f",
        "link s 777 0 0 /etc/passwd",
    )
    made, left_out = bench.open_tree(image, tmp_path / "tree", 1 << 20, P)
    assert made.path.read_bytes() == b"a/1 2.txt\x003\nonea/empty\x000\nb.hard\x003\ntwoc\\\nd\x001\n3"
    assert left_out == 4


@needs_squashfs
def test_a_snap_without_files_is_an_empty_tree(tmp_path):
    made, left_out = bench.open_tree(snap(tmp_path / "x.snap", {}, "l s 777 0 0 x"), tmp_path / "tree", 1 << 20, P)
    assert (made.size, left_out) == (0, 1)


def test_a_very_long_listing_does_not_keep_the_reader_busy(tmp_path, monkeypatch):
    line = b"d" * 40 + b" d 755 0 0\n"
    program = tmp_path / "unsquashfs"
    program.write_text(
        f"#!{sys.executable}\nimport sys\nsay = sys.stdout.buffer.write\nsay(b'?' + bytes([10]))\n"
        f"for _ in range(48):\n    say({line!r} * 20_000)\nsay({bench.DATA_MARK!r})\n"
    )
    program.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    before = time.process_time()
    with pytest.raises(Refused, match="a line of the listing"):
        bench.unpack_snap(tmp_path / "x.snap", tmp_path / "tree", 1 << 20, P)
    assert time.process_time() - before < 1, "each piece of the listing is searched once"


@needs_squashfs
def test_a_hostile_snap_is_refused_and_leaves_nothing(tmp_path, monkeypatch):
    def code(image: Path, limit: int = 1 << 20, p: dict = P) -> str:
        with pytest.raises(Refused) as refused:
            bench.open_tree(image, tmp_path / "tree", limit, p)
        assert not (tmp_path / "tree").exists()
        return refused.value.code

    good = snap(tmp_path / "good.snap", {"a": b"x" * 8192})
    assert code(good, limit=8192) == "T_SIZE"
    assert code(good, p=P | {"max_package_overhead_bytes": 10}) == "T_FORMAT"
    assert code(packed(tmp_path / "no.snap", b"not an image")) == "T_FORMAT"
    monkeypatch.setattr(bench, "SNAP_HEADER", 10)
    assert code(good) == "T_FORMAT"
    monkeypatch.undo()
    cut = tmp_path / "cut.snap"
    cut.write_bytes(good.read_bytes()[:200])
    assert code(cut) == "T_FORMAT"


@pytest.mark.parametrize(
    "header",
    [
        b"../up R 1 644 0 0 1 0 0\n",
        b"a R 1 644 0 0 1 0 0\na R 1 644 0 0 0 1 0\n",
        b"a S 1 777 0 0 /tmp\na/b R 1 644 0 0 1 0 0\n",
        b"a R 1 644 0 0 1 5 0\n",  # not where the files before it end
        b"a R 1 644 0 0 -1 0 0\n",
        b"a R 1 644\n",
        b"nonsense\n",
    ],
)
def test_a_listing_that_lies_is_refused(tmp_path, header):
    with (tmp_path / "spool").open("w+b") as spool, pytest.raises(Refused) as refused:
        spool.write(bytes(64))  # so that no lie is refused only because its content is missing
        files, _ = bench.snap_entries(b"/ D 1 755 0 0\n" + header, spool, 1 << 20, P)
        files.write(tmp_path / "tree")
    assert refused.value.code == "T_FORMAT"


# --- The published tables --------------------------------------------------------------------------------------------


def test_the_prepared_texts_show_the_rows_of_the_published_tables():
    folder = ROOT / "research/benchmarks"
    if not (folder / "posts.md").exists():
        pytest.skip("the prepared texts stay private until the owner has decided")
    page = (folder / "README.md").read_text().splitlines()
    shown = [line.removeprefix("> ") for line in (folder / "posts.md").read_text().splitlines()]
    rows = [line for line in shown if line.startswith("| ") and "patch bytes" not in line]
    assert len(rows) == 18
    assert set(rows) <= set(page)
