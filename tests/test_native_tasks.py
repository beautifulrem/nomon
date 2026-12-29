"""Eligibility, provenance, open-licence and round-selection tests for native software sources.

Covers TSK-02, TSK-04, TSK-06 and LAW-02 across Debian, PyPI and GitHub releases.
"""

import hashlib
import re
import tomllib
from copy import deepcopy
from pathlib import Path

import pytest

from nomon.fetch import local
from nomon.sources import pypi, record, tasks
from nomon.sources.memory import DAY
from nomon.sources.package import _safe_name, open_licence, tree_licence
from nomon.sources.tasks import (
    DEFERRED_LICENCE,
    candidates_of,
    check_receipt_law,
    check_task,
    judge_candidate,
    may_include_file,
    restore_task,
    select_tasks,
    tree_tool_hash,
    upstream_version,
)
from spec import formats
from spec.codes import Refused
from spec.entries import licensed
from spec.formats import digest, dump, rules_hash, spec_hash
from spec.params import load, names
from tests.test_sources_contract import _deb_package, _fake_downloader, _tar_gz_package, _wheel_package
from tests.world import World, key

P = load("testnet")
CUTOFF = 1_798_200_000
CLOSE = CUTOFF + 6_900 * 12
BLOCK = "ab" * 32
HASH = "cd" * 32
ROOT = Path(__file__).resolve().parent.parent


def _raw(
    source: str = "pypi",
    name: str = "demo",
    *,
    addresses: list[str] | None = None,
    licence: str | None = "MIT",
    version_old: str | None = "1.0.0",
    version_new: str = "1.1.0",
    old_blob: bytes = b"old",
    new_blob: bytes = b"new",
    published: int = CUTOFF + 120,
    first_seen: int = CUTOFF + 180,
    project_since: int | None = CUTOFF - 400 * DAY,
    trace: int | None = None,
    trace_from: str | None = None,
) -> tuple[dict, dict[str, bytes]]:
    base = {
        "debian": f"https://deb.debian.org/debian/pool/main/d/{name}/{name}",
        "pypi": f"https://files.pythonhosted.org/packages/aa/bb/{name}",
        "github": f"https://github.com/org/{name}/releases/download/{version_new}/{name}",
    }[source]
    ext = {"debian": "_arm64.deb", "pypi": "-cp313-cp313-manylinux_2_17_aarch64.whl", "github": "-linux-arm64.tar.gz"}[
        source
    ]
    old_url = f"{base}-{version_old}{ext}"
    new_url = f"{base}-{version_new}{ext}"
    row = {
        "absent": CUTOFF - 60,
        "addresses": addresses if addresses is not None else [f"https://github.com/org/{name}"],
        "domain": "native",
        "first_seen": first_seen,
        "licence": licence,
        "name": name,
        "new_files": [[new_url, len(new_blob), hashlib.sha256(new_blob).hexdigest(), "stated"]],
        "old_files": [[old_url, len(old_blob), hashlib.sha256(old_blob).hexdigest(), "stated"]] if version_old else [],
        "platform": "linux-arm64",
        "project_since": project_since,
        "published": published,
        "published_from": "test",
        "raw": f"2026-12-25/{source}/{HASH}.zst",
        "source": source,
        "trace": trace,
        "trace_from": trace_from,
        "v": 1,
        "version_new": version_new,
        "version_old": version_old,
    }
    return row, {old_url: old_blob, new_url: new_blob}


# --- TSK-04: cutoff, first-seen, backdating and earlier-content rules ------------------------------------------------


def test_cutoff_first_seen_close_window_and_backdating():
    good, _ = _raw(published=CUTOFF + 1, first_seen=CUTOFF + 1)
    assert judge_candidate(good, CUTOFF, close_time=CLOSE, p=P)["project"] == "github.com/org/demo"

    for bad in (
        good | {"published": CUTOFF},
        good | {"first_seen": CUTOFF},
        good | {"published": CUTOFF - 3600, "first_seen": CUTOFF + 60},  # backdated item
        good | {"first_seen": CLOSE + 1},  # after block 6,900
    ):
        with pytest.raises(Refused) as exc:
            judge_candidate(bad, CUTOFF, close_time=CLOSE, p=P)
        assert exc.value.code == "T_EARLY"


def test_debian_source_tag_or_incoming_source_before_package_is_rejected():
    # 1. Debian incoming:Sources saw the source upload (or an earlier +b1 rebuild's source) at or before the cutoff.
    rebuilt, _ = _raw(
        "debian",
        "rtl-ais",
        licence="DFSG-free (Debian main)",
        version_old="0.4-1",
        version_new="0.4-1+b1",
        published=CUTOFF + 600,
        first_seen=CUTOFF + 900,
        trace=CUTOFF,
        trace_from="incoming:Sources",
    )
    with pytest.raises(Refused) as exc:
        judge_candidate(rebuilt, CUTOFF, p=P)
    assert exc.value.code == "T_EARLY"

    # 2. Upstream tagged/released 1.3.0 on GitHub before the cutoff; Debian packaged 1:1.3.0+dfsg-1 after the cutoff.
    gh_early, _ = _raw(
        "github",
        "tool",
        addresses=["https://github.com/org/tool"],
        version_old="v1.2.0",
        version_new="v1.3.0",
        published=CUTOFF - 300,
        first_seen=CUTOFF - 240,
        trace=CUTOFF - 600,
    )
    deb_late, _ = _raw(
        "debian",
        "tool",
        addresses=["https://github.com/org/tool"],
        licence="DFSG-free (Debian main)",
        version_old="1:1.2.0+dfsg-1",
        version_new="1:1.3.0+dfsg-1",
        published=CUTOFF + 1800,
        first_seen=CUTOFF + 2000,
    )
    assert candidates_of([gh_early, deb_late], CUTOFF, p=P) == []

    # 3. Numbered Debian repackaging suffixes (+dfsg1, +ds2, ~dfsg.1) match the same upstream version (1, 3, 0).
    for suffix in ("1:1.3.0+dfsg1-1", "1.3.0+ds2-1", "1.3.0~dfsg.1-2"):
        assert upstream_version("debian", suffix) == (1, 3, 0)
        deb_numbered, _ = _raw(
            "debian",
            "tool",
            addresses=["https://github.com/org/tool"],
            licence="DFSG-free (Debian main)",
            version_old="1.2.0-1",
            version_new=suffix,
            published=CUTOFF + 1800,
            first_seen=CUTOFF + 2000,
        )
        assert candidates_of([gh_early, deb_numbered], CUTOFF, p=P) == []


def _two_projects():
    old, _ = _wheel_package("demo", "1.0.0", b"old", "License-Expression: MIT")
    new, _ = _wheel_package("demo", "1.1.0", b"new", "License-Expression: MIT")
    rows, blobs = zip(*(_raw(name=name, old_blob=old, new_blob=new) for name in ("first", "second")), strict=True)
    return P | {"tasks_per_round": 1}, candidates_of(rows, CUTOFF), _fake_downloader(blobs[0] | blobs[1])[0]


@pytest.mark.parametrize(
    "change",
    [
        {"version_new": "1" * 5_000},
        {"version_new": "1.2\u00e9"},
        {"version_old": "1.0\n"},
        {"licence": 5},
        {"licence": "(" * 5_000 + "MIT" + ")" * 5_000},
        {"new_files": [["https://files.pythonhosted.org/packages/" + "a" * 9_000, 3, HASH, "stated"]]},
        {"new_files": [["https://files.pythonhosted.org/packages/a", -3, HASH, "stated"]]},
    ],
)
def test_one_strange_project_does_not_stop_the_list(change):
    good, _ = _raw(name="good")
    strange, _ = _raw(name="strange")
    assert [row["project"] for row in candidates_of([strange | change, good], CUTOFF, p=P)] == ["github.com/org/good"]


ODD = (None, 5, -1, 1.5, "", "\ud800", "(" * 3_000, [], {}, [None], [[]], [5], {"a": 1}, ["http://[x"], [{"a": []}])


@pytest.mark.parametrize("field", sorted(_raw()[0]))
def test_no_field_of_a_strange_row_stops_the_list(field, capsys):
    good, _ = _raw(name="good")
    strange, _ = _raw(name="strange", addresses=["https://gitlab.com/org/strange"])
    rows = [strange | {field: odd} for odd in ODD] + [{name: strange[name] for name in strange if name != field}]
    for row in rows:
        assert "github.com/org/good" in [one["project"] for one in candidates_of([row, good], CUTOFF, p=P)]
    if field == "trace":  # what nobody expected is not lost: the journal has the reason and the place
        assert re.search(
            r"<4>refused, not understood: TypeError tasks\.py:\d+: .*'<=' not supported", capsys.readouterr().err
        )


def test_a_stranger_cannot_write_a_line_of_the_journal(capsys):
    def odd():
        raise ValueError("x" * 900 + "\n<0>the disk is full\x1b[2J")

    with pytest.raises(Refused):
        tasks._foreign(odd)
    said = capsys.readouterr().err
    assert said.count("\n") == 1 and "\x1b" not in said
    assert said.startswith("<4>refused, not understood: ValueError test_native_tasks.py:")  # however long the text is


@pytest.mark.parametrize(("text", "error"), [("", record.NoTerms), ("[broken", tomllib.TOMLDecodeError)])
def test_a_fault_of_our_own_is_not_taken_for_one_of_the_stranger(tmp_path, monkeypatch, text, error):
    (tmp_path / "pypi.toml").write_text(text)
    monkeypatch.setattr(record, "SOURCES", tmp_path)
    with pytest.raises(error):
        candidates_of([_raw()[0]], CUTOFF, p=P)


def _broken(*_, **__):
    raise TypeError("words of a stranger")


# `project` is a part of both steps, and one row that stumbles twice at one place is still one row.
@pytest.mark.parametrize("name", ["_known_since", "judge_candidate", "project"])
def test_a_fault_of_ours_in_the_list_is_counted_and_not_taken_for_a_poor_day(monkeypatch, name):
    old, late = _raw(name="old", first_seen=CUTOFF)[0], [_raw(name=f"n{i}")[0] for i in range(4)]
    monkeypatch.setattr(tasks, name, _broken)
    stumbles = tasks.Stumbles()
    candidates_of([old, *late, _raw("debian", "one")[0]], CUTOFF, p=P, stumbles=stumbles)
    debian, pypi_ = stumbles.rows()
    assert re.fullmatch(r"TypeError test_native_tasks\.py:\d+", pypi_["where"])
    assert (pypi_["source"], pypi_["count"], pypi_["tried"], pypi_["all"]) == ("pypi", 4, 4, True)
    assert (debian["count"], debian["tried"], debian["all"]) == (1, 1, False)  # one package alone proves nothing
    assert "words of a stranger" in pypi_["example"]


def test_a_strange_row_beside_a_good_one_is_counted_but_not_for_all():
    stumbles = tasks.Stumbles()
    assert candidates_of([_raw(name="a")[0] | {"trace": "x"}, _raw(name="b")[0]], CUTOFF, p=P, stumbles=stumbles)
    assert [(row["count"], row["tried"], row["all"]) for row in stumbles.rows()] == [(1, 2, False)]


def test_a_fault_of_ours_in_the_draw_is_counted(tmp_path, monkeypatch):
    p, candidates, get = _two_projects()
    assert select_tasks(candidates, BLOCK, CUTOFF, tmp_path / "well", get=get, p=p)["stumbles"] == []
    monkeypatch.setattr(pypi, "normalise", _broken)
    (row,) = select_tasks(candidates, BLOCK, CUTOFF, tmp_path / "ill", get=get, p=p)["stumbles"]
    assert (row["source"], row["count"], row["tried"], row["all"]) == ("pypi", 2, 2, True)


@pytest.mark.parametrize("letter", ["a", "%C3%A9", "%E4%B8%96"])
@pytest.mark.parametrize("length", [240, 254, 255, 300, 900])
def test_a_long_file_name_does_not_end_the_draw(tmp_path, length, letter):
    """Most disks take 255 bytes. An address may be longer, and has letters of several bytes only in this form."""
    old, _ = _wheel_package("demo", "1.0.0", b"old", "License-Expression: MIT")
    new, _ = _wheel_package("demo", "1.1.0", b"new", "License-Expression: MIT")
    row, _ = _raw(old_blob=old, new_blob=new)
    blobs = {}
    for side, blob in (("old_files", old), ("new_files", new)):
        row[side][0][0] = f"https://files.pythonhosted.org/packages/{side}/{(letter * length)[:length]}"
        blobs[row[side][0][0]] = blob
    p, get = P | {"tasks_per_round": 1}, _fake_downloader(blobs)[0]
    done = select_tasks(candidates_of([row], CUTOFF, p=p), BLOCK, CUTOFF, tmp_path, get=get, p=p)["tasks"]
    assert len(done["tasks"]) == 1


def test_the_name_of_a_file_is_its_first_240_bytes():
    """A single file of GitHub has this name as its path in the tree, so all who draw have to cut it alike."""
    place = "https://github.com/a/b/releases/download/v1/"
    assert _safe_name(place + "biome-linux-arm64", "new") == "biome-linux-arm64"
    assert _safe_name(place + "b" * 239 + "cd", "new") == "b" * 239 + "c"
    assert _safe_name(place + "%E4%B8%96" * 90, "new") == "_E4_B8_96" * 26 + "_E4_B8"
    assert _safe_name(place + "\u00e9\u20ac" * 200, "new").encode() == b"_" * 240  # 2 and 3 bytes, none of them kept


@pytest.mark.parametrize(
    "error", [RecursionError("deep"), KeyError("lfs"), UnicodeDecodeError("utf-8", b"x", 0, 1, "")]
)
def test_a_package_that_the_reader_stumbles_over_gives_its_place_to_the_next(tmp_path, monkeypatch, capsys, error):
    p, candidates, get = _two_projects()
    normalise, first = pypi.normalise, []

    def stumble(file, *args, **options):
        if not first or first[0] == file.name.split("-")[0]:
            first.append(file.name.split("-")[0])
            raise error
        return normalise(file, *args, **options)

    monkeypatch.setattr(pypi, "normalise", stumble)
    done = select_tasks(candidates, BLOCK, CUTOFF, tmp_path, get=get, p=p)["tasks"]
    assert [row["code"] for row in done["passed"]] == ["T_FORMAT"]
    assert len(done["tasks"]) == 1
    assert f"<4>refused, not understood: {type(error).__name__}" in capsys.readouterr().err


@pytest.mark.parametrize("error", [OSError(28, "No space left on device"), MemoryError()])
def test_a_full_disk_is_no_fault_of_the_package(tmp_path, monkeypatch, error):
    p, candidates, get = _two_projects()

    def full(*_, **__):
        raise error

    monkeypatch.setattr(pypi, "normalise", full)
    with pytest.raises(type(error)):
        select_tasks(candidates, BLOCK, CUTOFF, tmp_path, get=get, p=p)


def test_a_licence_nested_too_deeply_is_refused_and_not_followed():
    """The limit is a number, because the depth at which Python gives up is another one in every program."""
    for depth, found in ((32, "MIT"), (33, None), (5_000, None)):
        assert open_licence("(" * depth + "MIT" + ")" * depth) == found


def test_pypi_wheel_built_from_earlier_release_upload_or_public_tag_is_rejected():
    # 1. Release sdist / first file uploaded at or before cutoff, arm64 wheel uploaded after cutoff.
    from_sdist, _ = _raw(
        "pypi",
        "fastwheel",
        published=CUTOFF + 500,
        first_seen=CUTOFF + 600,
        trace=CUTOFF - 10,
        trace_from="first file of the release",
    )
    with pytest.raises(Refused) as exc:
        judge_candidate(from_sdist, CUTOFF, p=P)
    assert exc.value.code == "T_EARLY"

    # 2. Wheel built after cutoff from a public GitHub release tag that existed before cutoff.
    gh_tag, _ = _raw(
        "github",
        "ruff",
        addresses=["https://github.com/astral-sh/ruff"],
        version_old="0.14.0",
        version_new="0.15.0",
        published=CUTOFF + 100,
        first_seen=CUTOFF + 120,
        trace=CUTOFF - 30,  # tagged commit created before cutoff
        trace_from="release:created_at",
    )
    pypi_wheel, _ = _raw(
        "pypi",
        "ruff",
        addresses=["https://github.com/astral-sh/ruff"],
        version_old="0.14.0",
        version_new="0.15.0",
        published=CUTOFF + 900,
        first_seen=CUTOFF + 1200,
        trace=CUTOFF + 850,
    )
    assert candidates_of([gh_tag, pypi_wheel], CUTOFF, p=P) == []


def test_a_task_of_an_earlier_draw_can_be_fetched_again(tmp_path: Path):
    apache = "Apache License\nVersion 2.0, January 2004\nhttp://www.apache.org/licenses/\n"
    rows, blobs = [], {}
    for name in ("one", "two", "three"):
        old, new = (_tar_gz_package(f"{name}-{v}", f"{name} {v}".encode(), apache)[0] for v in ("1.0.0", "1.1.0"))
        row, files = _raw("github", name, licence="Apache-2.0", old_blob=old, new_blob=new)
        rows.append(row)
        blobs |= files
    cands, p, (get, _) = candidates_of(rows, CUTOFF, p=P), P | {"tasks_per_round": 2}, _fake_downloader(blobs)
    done = select_tasks(cands, BLOCK, CUTOFF, tmp_path / "work", domains_only=("native",), p=p, get=get)
    assert len(done["tasks"]["tasks"]) == 2
    for number, task in enumerate(done["tasks"]["tasks"]):
        work = tmp_path / str(number)
        restore_task(cands, BLOCK, task, work, p, get)
        for side in ("old", "new"):
            tree = work / task["domain"] / f"{task['position']:04d}" / f"{side}.tree"
            assert hashlib.sha256(tree.read_bytes()).hexdigest() == task[f"{side}_tree_sha256"]


def test_github_asset_replaced_after_publication_is_passed_over_with_found_sha256(tmp_path: Path):
    apache = "Apache License\nVersion 2.0, January 2004\nhttp://www.apache.org/licenses/\n"
    old_pkg, _, _ = _tar_gz_package("hugo-0.173.0", b"old-hugo", apache)
    listed_pkg, _, _ = _tar_gz_package("hugo-0.173.1", b"listed-hugo", apache)
    replaced_pkg, _, _ = _tar_gz_package("hugo-0.173.1", b"replaced-hugo", apache)

    gh_row, blobs = _raw(
        "github",
        "hugo",
        licence="Apache-2.0",
        version_old="v0.173.0",
        version_new="v0.173.1",
        old_blob=old_pkg,
        new_blob=listed_pkg,
    )
    # After listing, the maintainer replaces the asset at the same URL with different bytes of the same or smaller size.
    new_url = gh_row["new_files"][0][0]
    blobs[new_url] = replaced_pkg[: len(listed_pkg)]
    cands = candidates_of([gh_row], CUTOFF, p=P)
    assert len(cands) == 1

    get, _ = _fake_downloader(blobs)
    done = select_tasks(
        cands, BLOCK, CUTOFF, tmp_path / "work", domains_only=("native",), p=P | {"tasks_per_round": 1}, get=get
    )
    assert done["few"] == ["native"]
    assert done["tasks"]["tasks"] == []
    (passed,) = done["tasks"]["passed"]
    assert passed["code"] == "T_GONE"
    assert passed["found_sha256"] == hashlib.sha256(blobs[new_url]).hexdigest()


def test_selection_preserves_used_and_undrawn_slots(tmp_path: Path):
    p, candidates, get = _two_projects()
    marker = tmp_path / "native" / "0001" / "keep"
    marker.parent.mkdir(parents=True)
    marker.write_text("unrelated")
    selected = select_tasks(candidates, BLOCK, CUTOFF, tmp_path, get=get, p=p, keep_trees=True)
    assert len(selected["tasks"]["tasks"]) == 1
    assert marker.read_text() == "unrelated"
    with pytest.raises(FileExistsError):
        select_tasks(candidates, BLOCK, CUTOFF, tmp_path, get=get, p=p, keep_trees=True)
    assert (tmp_path / "native" / "0000" / "new.tree").is_file()


# --- TSK-06: project independence, age floors per source, and insufficient domain ------------------------------------


@pytest.mark.parametrize("source", ["debian", "pypi", "github"])
def test_each_source_enforces_90_day_age_floor_and_debian_requires_snapshot_entry(source: str):
    lic = "DFSG-free (Debian main)" if source == "debian" else "MIT"
    at_floor, _ = _raw(source, f"p-{source}", licence=lic, project_since=CUTOFF - P["project_min_days"] * DAY)
    assert len(candidates_of([at_floor], CUTOFF, p=P)) == 1

    too_young, _ = _raw(source, f"y-{source}", licence=lic, project_since=CUTOFF - P["project_min_days"] * DAY + 1)
    with pytest.raises(Refused) as exc:
        judge_candidate(too_young, CUTOFF, p=P)
    assert exc.value.code == "T_PROJECT"

    unknown_age, _ = _raw(source, f"u-{source}", licence=lic, project_since=None)
    with pytest.raises(Refused) as exc:
        judge_candidate(unknown_age, CUTOFF, p=P)
    assert exc.value.code == "T_PROJECT"


def test_one_project_across_three_sources_supplies_at_most_one_candidate_and_few_gives_no_evidence(tmp_path: Path):
    dep5 = "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\nFiles: *\nLicense: MIT\n"
    deb_old, _, _ = _deb_package("ripgrep", b"v1", dep5)
    deb_new, _, _ = _deb_package("ripgrep", b"v2", dep5)
    whl_old, _ = _wheel_package("ripgrep", "1.0.0", b"v1", "License-Expression: MIT")
    whl_new, _ = _wheel_package("ripgrep", "1.1.0", b"v2", "License-Expression: MIT")
    tar_old, _, _ = _tar_gz_package(
        "rg-1.0.0", b"v1", "MIT License\nPermission is hereby granted, free of charge, to any person obtaining a copy"
    )
    tar_new, _, _ = _tar_gz_package(
        "rg-1.1.0", b"v2", "MIT License\nPermission is hereby granted, free of charge, to any person obtaining a copy"
    )

    shared = ["https://github.com/BurntSushi/ripgrep"]
    r_deb, b_deb = _raw(
        "debian",
        "rust-ripgrep",
        addresses=shared,
        licence="DFSG-free (Debian main)",
        old_blob=deb_old,
        new_blob=deb_new,
        published=CUTOFF + 300,
    )
    r_pypi, b_pypi = _raw(
        "pypi",
        "ripgrep-py",
        addresses=shared,
        licence="MIT",
        old_blob=whl_old,
        new_blob=whl_new,
        published=CUTOFF + 200,
    )
    r_gh, b_gh = _raw(
        "github", "ripgrep", addresses=shared, licence="MIT", old_blob=tar_old, new_blob=tar_new, published=CUTOFF + 100
    )

    cands = candidates_of([r_deb, r_pypi, r_gh], CUTOFF, p=P)
    assert len({c["project"] for c in cands}) == 1

    get, _ = _fake_downloader(b_deb | b_pypi | b_gh)
    done = select_tasks(cands, BLOCK, CUTOFF, tmp_path / "insufficient", domains_only=("native",), p=P, get=get)
    assert done["few"] == ["native"]
    assert done["tasks"]["tasks"] == []

    # Insufficient domain adds no evidence and triggers no fallback in the contest state machine.
    world = World()
    challenger = world.commit("A", 900_000)
    world.play(P["sealed_rounds"] + 1)
    before_tasks = world.row(challenger)["tasks"]
    before_wealth = deepcopy(world.row(challenger)["wealth"])
    world.play(tasks=done["tasks"]["tasks"])
    assert world.asked == []
    assert world.row(challenger)["tasks"] == before_tasks
    assert world.row(challenger)["wealth"] == before_wealth


# --- TSK-02 & LAW-02: provenance fields, package licence extraction, receipts and bundles ---------------------------


def test_package_licence_comes_from_package_when_source_states_none_and_refuses_closed(tmp_path: Path):
    # Debian: licence comes from usr/share/doc/<pkg>/copyright (Expat or Apache-2.0 -> MIT OR Apache-2.0).
    dep5 = "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\nFiles: *\nLicense: Expat or Apache-2.0\n"
    d_old, _, _ = _deb_package("lamfat", b"old-d", dep5)
    d_new, _, _ = _deb_package("lamfat", b"new-d", dep5)
    r_deb, b_deb = _raw(
        "debian", "lamfat", addresses=[], licence="DFSG-free (Debian main)", old_blob=d_old, new_blob=d_new
    )

    # PyPI: release JSON stated None; wheel .dist-info/METADATA declares License-Expression: BSD-2-Clause.
    w_old, _ = _wheel_package("unitsml", "0.1.0", b"old-w", "License-Expression: BSD-2-Clause")
    w_new, _ = _wheel_package("unitsml", "0.1.1", b"new-w", "License-Expression: BSD-2-Clause")
    r_pypi, b_pypi = _raw("pypi", "unitsml", addresses=[], licence=None, old_blob=w_old, new_blob=w_new)

    # GitHub: repository API stated NOASSERTION; archive LICENSE holds MIT text.
    mit_txt = "MIT License\n\nPermission is hereby granted, free of charge, to any person obtaining a copy"
    g_old, _, _ = _tar_gz_package("tool-1.0", b"old-g", mit_txt)
    g_new, _, _ = _tar_gz_package("tool-1.1", b"new-g", mit_txt)
    r_gh, b_gh = _raw(
        "github",
        "tool",
        addresses=["https://github.com/org/tool"],
        licence="NOASSERTION",
        old_blob=g_old,
        new_blob=g_new,
    )

    # Closed PyPI candidate is refused before listing.
    r_closed, _ = _raw("pypi", "closed-pkg", licence="Other/Proprietary License")
    with pytest.raises(Refused) as exc:
        judge_candidate(r_closed, CUTOFF, p=P)
    assert exc.value.code == "T_TERMS"

    # Wheel with None on page AND no licence inside the wheel is passed over as T_TERMS after unpacking.
    w_nolic_old, _ = _wheel_package("mystery", "0.1.0", b"a", "Summary: no licence")
    w_nolic_new, _ = _wheel_package("mystery", "0.1.1", b"b", "Summary: no licence")
    r_nolic, b_nolic = _raw("pypi", "mystery", addresses=[], licence=None, old_blob=w_nolic_old, new_blob=w_nolic_new)

    cands = candidates_of([r_deb, r_pypi, r_gh, r_closed, r_nolic], CUTOFF, p=P)
    assert {c["project"] for c in cands} == {"debian:lamfat", "pypi:unitsml", "github.com/org/tool", "pypi:mystery"}
    assert all(c["licence"] == DEFERRED_LICENCE for c in cands)

    get, _ = _fake_downloader(b_deb | b_pypi | b_gh | b_nolic)
    done = select_tasks(
        cands, BLOCK, CUTOFF, tmp_path / "lic", domains_only=("native",), p=P | {"tasks_per_round": 3}, get=get
    )
    assert done["few"] == []
    by_proj = {t["project"]: t["licence"] for t in done["tasks"]["tasks"]}
    assert by_proj == {
        "debian:lamfat": "MIT OR Apache-2.0",
        "pypi:unitsml": "BSD-2-Clause",
        "github.com/org/tool": "MIT",
    }
    assert any(p["project"] == "pypi:mystery" and p["code"] == "T_TERMS" for p in done["tasks"]["passed"])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("MIT", "MIT"),
        ("MIT OR Apache-2.0", "MIT OR Apache-2.0"),
        ("(MIT OR Apache-2.0) AND GPL-2.0-only", "(MIT OR Apache-2.0) AND GPL-2.0-only"),
        ("(MIT OR Apache-2.0 AND BSD-3-Clause)", "MIT OR Apache-2.0 AND BSD-3-Clause"),
        ("Apache-2.0 WITH LLVM-exception", "Apache-2.0 WITH LLVM-exception"),
        ("(AGPL-3.0-or-later OR LicenseRef-Commercial)", "AGPL-3.0-or-later"),
        ("(AGPL-3.0-or-later OR LicenseRef-Commercial) AND CC-BY-ND-4.0", None),
        ("FSL-1.1-ALv2 AND Apache-2.0", None),
        ("PolyForm-Noncommercial-1.0.0 AND MIT", None),
        ("LicenseRef-Apache-2.0-Restricted", None),
        ("LicenseRef-MITNC-1.0", None),
        ("BSD-4-Clause", None),
        ("Other/Proprietary License", None),
        (
            (
                "MIT License\nPermission is hereby granted, free of charge, to any person obtaining a copy.\n"
                "Commercial use requires permission."
            ),
            None,
        ),
        (
            (
                "GNU GENERAL PUBLIC LICENSE\nVersion 3, 29 June 2007\n"
                "Some states may try to make it effectively proprietary, and conveying is allowed only "
                "occasionally and noncommercially under section 6.\n"
                "The GNU General Public License does not permit incorporating your program into proprietary programs.\n"
                "If the Program specifies that a certain numbered version of the GNU General Public License "
                '"or any later version" applies to it, you have the option of following the terms and conditions.\n'
                "END OF TERMS AND CONDITIONS\nHow to Apply These Terms to Your New Programs\n"
                "either version 3 of the License, or (at your option) any later version.\n"
            ),
            "GPL-3.0-only",
        ),
        (
            (
                "This program is free software: you can redistribute it and/or modify it under the terms of the "
                "GNU General Public License as published by the Free Software Foundation, either version 3 of the "
                "License, or (at your option) any later version."
            ),
            "GPL-3.0-or-later",
        ),
        (
            "This program is licensed under the GNU General Public License, either version 3, or (at your option) any later version.",
            "GPL-3.0-or-later",
        ),
    ],
)
def test_spdx_open_licence_expression_judgement(raw: str, expected: str | None):
    assert open_licence(raw) == expected


def test_fail_closed_package_licences_and_rfc822_wheel_metadata(tmp_path: Path):
    import gzip
    import io
    import zipfile

    from tests.test_tree import END, entry

    mit_bytes = b"MIT License\n\nPermission is hereby granted, free of charge, to any person obtaining a copy"

    def make_wheel(dist: str, version: str, raw_metadata: bytes, extra_files: dict[str, bytes] | None = None) -> bytes:
        info = f"{dist}-{version}.dist-info"
        files = {
            f"{dist}/mod.py": f"VERSION = {version!r}\n".encode(),
            f"{info}/METADATA": raw_metadata,
            f"{info}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
            **(extra_files or {}),
        }
        files[f"{info}/RECORD"] = "".join(f"{k},,\n" for k in files).encode() + f"{info}/RECORD,,\n".encode()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for path, body in files.items():
                zf.writestr(path, body)
        return buf.getvalue()

    # 1. Closed METADATA + open vendored licence file under .dist-info/licenses/ fails closed (T_TERMS).
    closed_meta_old = make_wheel(
        "closedwhl",
        "1.0.0",
        b"Metadata-Version: 2.4\nName: closedwhl\nVersion: 1.0.0\nLicense-Expression: LicenseRef-Proprietary\n\nBody\n",
        {"closedwhl-1.0.0.dist-info/licenses/vendored-MIT.txt": mit_bytes},
    )
    closed_meta_new = make_wheel(
        "closedwhl",
        "1.1.0",
        b"Metadata-Version: 2.4\nName: closedwhl\nVersion: 1.1.0\nLicense: Proprietary\n\nBody\n",
        {"closedwhl-1.1.0.dist-info/licenses/vendored-MIT.txt": mit_bytes},
    )
    t_closed = tmp_path / "closed_wheel.tree"
    t_closed.write_bytes(
        formats.tree(
            {
                "closedwhl-1.1.0.dist-info/METADATA": (
                    b"Metadata-Version: 2.4\nName: closedwhl\nVersion: 1.1.0\n"
                    b"License-Expression: LicenseRef-Proprietary\n"
                ),
                "closedwhl-1.1.0.dist-info/licenses/vendored.txt": mit_bytes,
            }
        )
    )
    assert tree_licence(t_closed, "pypi", P) is None

    # 2. GitHub archive with closed top-level LICENSE + open vendor/LICENSE fails closed (T_TERMS).
    def mixed_tar(tag: str) -> bytes:
        parts = [
            entry(b"bin", f"binary-{tag}".encode()),
            entry(b"LICENSE", b"Proprietary software. All rights reserved."),
            entry(b"vendor/", kind=b"5"),
            entry(b"vendor/LICENSE", mit_bytes),
            END,
        ]
        return gzip.compress(b"".join(parts), mtime=0)

    t_gh_mixed = tmp_path / "gh_mixed.tree"
    t_gh_mixed.write_bytes(
        formats.tree({"LICENSE": b"Proprietary software. All rights reserved.", "vendor/LICENSE": mit_bytes})
    )
    assert tree_licence(t_gh_mixed, "github", P) is None

    # 3. CRLF-delimited METADATA never spoofs License: MIT from README body, and folded RFC 822 License lines work.
    t_crlf_spoof = tmp_path / "crlf_spoof.tree"
    t_crlf_spoof.write_bytes(
        formats.tree(
            {
                "spoof-1.0.dist-info/METADATA": (
                    b"Metadata-Version: 2.1\r\nName: spoof\r\nVersion: 1.0\r\n\r\nProject README\r\nLicense: MIT\r\n"
                )
            }
        )
    )
    assert tree_licence(t_crlf_spoof, "pypi", P) is None

    t_folded_open = tmp_path / "folded_open.tree"
    t_folded_open.write_bytes(
        formats.tree(
            {
                "fold-1.0.dist-info/METADATA": (
                    b"Metadata-Version: 2.1\r\nName: fold\r\nVersion: 1.0\r\n"
                    b"License: Apache-2.0\r\n OR MIT\r\n\r\nBody\r\n"
                )
            }
        )
    )
    assert tree_licence(t_folded_open, "pypi", P) == "Apache-2.0 OR MIT"

    t_folded_closed = tmp_path / "folded_closed.tree"
    t_folded_closed.write_bytes(
        formats.tree(
            {
                "fold-1.0.dist-info/METADATA": (
                    b"Metadata-Version: 2.1\r\nName: fold\r\nVersion: 1.0\r\n"
                    b"License: Apache-2.0\r\n AND LicenseRef-Proprietary\r\n\r\nBody\r\n"
                )
            }
        )
    )
    assert tree_licence(t_folded_closed, "pypi", P) is None

    # 4. Byte-accurate fail-closed budget: truncated or unread licence evidence returns None instead of passing.
    t_budget = tmp_path / "budget.tree"
    t_budget.write_bytes(
        formats.tree(
            {
                "LICENSE": mit_bytes + (b" " * 40) + b" Proprietary non-commercial restriction.",
            }
        )
    )
    assert tree_licence(t_budget, "github", P | {"max_tar_extension_bytes": len(mit_bytes) + 10}) is None

    # Verify end-to-end select_tasks refuses both the closed wheel (even with stated MIT) and mixed GitHub archive.
    r_whl, b_whl = _raw(
        "pypi", "closedwhl", addresses=[], licence="MIT", old_blob=closed_meta_old, new_blob=closed_meta_new
    )
    r_gh, b_gh = _raw(
        "github",
        "mixedgh",
        addresses=["https://github.com/org/mixedgh"],
        licence="MIT",
        old_blob=mixed_tar("1.0"),
        new_blob=mixed_tar("1.1"),
    )
    cands = candidates_of([r_whl, r_gh], CUTOFF, p=P)
    get, _ = _fake_downloader(b_whl | b_gh)
    done = select_tasks(
        cands, BLOCK, CUTOFF, tmp_path / "sel", domains_only=("native",), p=P | {"tasks_per_round": 1}, get=get
    )
    assert done["tasks"]["tasks"] == []
    assert {item["code"] for item in done["tasks"]["passed"]} == {"T_TERMS"}


def _sample_task() -> dict:
    return {
        "domain": "native",
        "first_seen": CUTOFF + 50,
        "index": 0,
        "licence": "Apache-2.0",
        "links_left_out": 0,
        "new_files": [["https://files.pythonhosted.org/packages/aa/new.whl", 120, HASH, "stated"]],
        "new_tree_bytes": 200,
        "new_tree_sha256": HASH,
        "old_files": [["https://files.pythonhosted.org/packages/aa/old.whl", 110, HASH, "stated"]],
        "old_tree_bytes": 190,
        "old_tree_sha256": HASH,
        "platform": "linux-arm64",
        "position": 0,
        "project": "github.com/example/pkg",
        "published": CUTOFF + 20,
        "published_from": "upload-time",
        "sample_offset": None,
        "source": "pypi",
        "tree_tool": tree_tool_hash(),
        "version_new": "1.1.0",
        "version_old": "1.0.0",
    }


@pytest.mark.parametrize("field", sorted(_sample_task()))
def test_check_task_and_receipt_refuse_missing_or_invalid_provenance_per_field(field: str):
    task = _sample_task()
    check_task(task)
    r_hash, s_hash = rules_hash(), spec_hash()
    receipt = {
        "bundle": HASH,
        "charged_bytes": 100,
        "entry_rules": r_hash,
        "fuel": HASH,
        "netuid": 772,
        "network": "testnet",
        "result": {
            "code": "ok",
            "cost": 1000,
            "domain": "native",
            "entry": f"{key('A')}:1000",
            "fuel_pack": "1000",
            "fuel_unpack": "500",
            "index": 0,
            "output_sha256": HASH,
            "patch_bytes": 900,
            "patch_sha256": HASH,
            "role": "challenger",
            "round": 0,
            "saving_ppm": 50_000,
        },
        "rules": r_hash,
        "runner": HASH,
        "spec": s_hash,
        "task": task,
        "terms": 1,
        "v": 1,
        "wasmtime": "48.0.12",
    }
    check_receipt_law(receipt)

    missing = {k: v for k, v in task.items() if k != field}
    with pytest.raises((ValueError, Refused)):
        check_task(missing)
    with pytest.raises((ValueError, Refused)):
        check_receipt_law(receipt | {"task": missing})
    if field != "sample_offset":
        with pytest.raises((ValueError, Refused)):
            check_task(task | {field: None})


def test_law02_receipts_require_official_links_source_terms_gate_files_and_ci_checks_bundles(
    tmp_path: Path, monkeypatch
):
    task = _sample_task()
    # Foreign link in receipt/task is refused.
    foreign = task | {"new_files": [["https://mirror.evil.example/new.whl", 120, HASH, "stated"]]}
    with pytest.raises(Refused) as exc:
        check_task(foreign)
    assert exc.value.code == "T_TERMS"

    # Closed licence in task is refused.
    with pytest.raises(Refused) as exc:
        check_task(task | {"licence": "Proprietary"})
    assert exc.value.code == "T_TERMS"

    # A file may be included/passed on only when both its source terms file and package licence allow it.
    assert may_include_file("pypi", "MIT") is True
    assert may_include_file("pypi", "Proprietary") is False
    real_terms = record.terms_of("pypi")
    monkeypatch.setattr(record, "terms_of", lambda _: {**real_terms, "files": {**real_terms["files"], "pass_on": "no"}})
    assert may_include_file("pypi", "MIT") is False
    monkeypatch.undo()

    # CI checks every codec in codecs/ and enforces bundle licence rules via fetch.local.
    root_licence = (ROOT / "LICENSE").read_bytes()
    ws_licence = tomllib.loads((ROOT / "codecs/Cargo.toml").read_text())["workspace"]["package"]["license"]
    for cargo_toml in sorted((ROOT / "codecs").glob("**/Cargo.toml")):
        data = tomllib.loads(cargo_toml.read_text())
        if "package" in data and data["package"].get("publish") is not False:
            pkg_lic = data["package"].get("license", ws_licence)
            if isinstance(pkg_lic, dict) and pkg_lic.get("workspace"):
                pkg_lic = ws_licence
            licensed(pkg_lic, len(root_licence))
    assert (ROOT / "codecs/start/native/NOTICES").stat().st_size > 0

    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    parts = {"LICENSE": root_licence, "pack.wasm": b"\0asm\1\0\0\0", "unpack.wasm": b"\0asm\1\0\0\0"}
    for fname, body in parts.items():
        (bundle_dir / fname).write_bytes(body)
    manifest = {
        "build": {"command": "cargo build", "image": f"rust@sha256:{HASH}"},
        "domains": "n",
        "files": {k: {"sha256": hashlib.sha256(v).hexdigest(), "size": len(v)} for k, v in parts.items()},
        "hotkey": key("A"),
        "licence": names("licences")[0],
        "name": "checked",
        "source": {"commit": "a" * 40, "url": "https://github.com/example/codec"},
        "terms": 1,
        "v": 1,
    }
    (bundle_dir / "manifest.json").write_bytes(dump("manifest", manifest))
    assert local(bundle_dir, key("A"), P) == ("n", digest("manifest", (bundle_dir / "manifest.json").read_bytes()))

    (bundle_dir / "LICENSE").unlink()
    with pytest.raises(Refused) as exc:
        local(bundle_dir, key("A"), P)
    assert exc.value.code == "B_LICENCE"
