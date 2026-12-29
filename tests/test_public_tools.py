"""The public tools on the tasks of a published round, without a network and without the engine (SCO-09)."""

import json
import shutil
import sys
from pathlib import Path

import pytest

from deploy import public_tools
from nomon.sources.tasks import candidates_of, select_tasks
from spec.formats import dump
from tests.test_native_tasks import BLOCK, CUTOFF, P, _fake_downloader, _raw, _tar_gz_package

ROOT = Path(__file__).resolve().parent.parent
PROGRAMS = {
    "bsdiff": ("bsdiff", "bspatch"),
    "hdiffz": ("hdiffz", "hpatchz"),
    "xdelta3": ("xdelta3",),
    "zstd_patch": ("zstd",),
}


@pytest.fixture
def published(tmp_path, monkeypatch):
    """A round with two tasks, and the folder with their source files. The network refuses everything."""
    licence = "Apache License\nVersion 2.0, January 2004\nhttp://www.apache.org/licenses/\n"
    rows, blobs = [], {}
    for name in ("one", "two"):
        old, new = (_tar_gz_package(f"{name}-{v}", f"{name} {v}".encode() * 999, licence)[0] for v in ("1.0", "1.1"))
        row, files = _raw("github", name, licence="Apache-2.0", old_blob=old, new_blob=new)
        rows.append(row)
        blobs |= files
    candidates, p, (get, _) = candidates_of(rows, CUTOFF, p=P), P | {"tasks_per_round": 2}, _fake_downloader(blobs)
    tasks = select_tasks(candidates, BLOCK, CUTOFF, tmp_path / "draw", domains_only=("native",), p=p, get=get)["tasks"]
    head = json.loads((ROOT / "research/thin-line/round-1/round.json").read_bytes())
    head |= {"round": 4, "selection_hash": BLOCK}
    folder, kept = tmp_path / "testnet/4", tmp_path / "kept"
    folder.mkdir(parents=True)
    kept.mkdir()
    for name, value in (("round", head), ("candidates", candidates), ("tasks", tasks)):
        (folder / f"{name}.json").write_bytes(dump(name, value))
    for row in rows:
        for url, _, sha256, _ in row["old_files"] + row["new_files"]:
            (kept / sha256).write_bytes(blobs[url])

    def refuse(url, *_, **__):
        raise ConnectionError(url)

    monkeypatch.setattr(public_tools, "download", refuse)
    monkeypatch.setattr(sys, "argv", ["public_tools.py", str(folder), "--kept", str(kept)])
    return folder


def test_every_tool_runs_on_every_task_and_other_rounds_stay(published):
    beside = published.parent / "public.json"
    beside.write_text(json.dumps([{"round": 5, "tool": "kept"}, {"round": 4, "tool": "old"}]))
    public_tools.main()
    *rows, last = json.loads(beside.read_bytes())
    assert last == {"round": 5, "tool": "kept"}
    assert [(row["round"], row["domain"], row["index"], row["tool"]) for row in rows] == [
        (4, "native", index, tool) for index in (0, 1) for tool in PROGRAMS
    ]
    for row in rows:
        installed = all(map(shutil.which, PROGRAMS[row["tool"]]))
        assert bool(row["exact"] and row["patch_bytes"] and row["pack_ms"] and row["unpack_peak_bytes"]) == installed
        assert installed or "not installed" in row["note"]


def test_other_trees_than_those_of_the_round_are_refused(published):
    tasks = json.loads((published / "tasks.json").read_bytes())
    tasks["tasks"][1]["new_tree_sha256"] = "00" * 32
    (published / "tasks.json").write_bytes(dump("tasks", tasks))
    with pytest.raises(SystemExit, match="native 1: these are not the trees of the round"):
        public_tools.main()
    assert not (published.parent / "public.json").exists()


def test_a_file_that_is_not_kept_is_asked_from_its_source(published, monkeypatch):
    monkeypatch.setattr(sys, "argv", sys.argv[:2])
    with pytest.raises(ConnectionError, match="github.com/org/"):
        public_tools.main()
