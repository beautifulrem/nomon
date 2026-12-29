"""The comparison of two versions before a release (TST-08), on a small part of what a release compares."""

import shutil
import subprocess
from itertools import cycle, islice

import pytest

from deploy import compare_versions
from tests.test_checker import archive
from vectors.cases import OPERATIONS, cases
from vectors.compare import stored


@pytest.fixture
def old(tmp_path):
    """An older version: this one, in another folder."""
    folder = tmp_path / "old"
    for name in ("nomon", "rules", "spec", "vectors"):
        shutil.copytree(compare_versions.ROOT / name, folder / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("networks.toml", "rules.toml"):
        shutil.copy(compare_versions.ROOT / name, folder)
    return folder


def test_two_versions_that_do_the_same_have_no_difference(old, tmp_path):
    archive(tmp_path / "rounds")
    assert compare_versions.differences(old, islice(cases(), 300)) == (0, 300)
    assert compare_versions.differences(old, stored(tmp_path / "rounds")) == (0, 7)


def test_a_version_that_pays_otherwise_is_found_on_the_stored_rounds(old, tmp_path, capsys):
    archive(tmp_path / "rounds")
    file = old / "spec/weights.py"
    text = file.read_text()
    assert text.count('"burned"') >= 1
    file.write_text(text.replace('"burned"', '"team"'))
    wrong, count = compare_versions.differences(old, stored(tmp_path / "rounds"))
    assert (wrong > 0, count) == (True, 7) and "checker differs" in capsys.readouterr().out


def test_an_operation_that_this_version_dropped_is_a_difference(old, capsys):
    assert compare_versions.dropped(old) == (0, len(OPERATIONS))
    file = old / "vectors/make.py"
    text = file.read_text()
    assert text.count("\nFUNCTIONS = {\n") == 1
    file.write_text(text.replace("\nFUNCTIONS = {\n", "\nFUNCTIONS = {\n    'gone': lambda given: 1,\n"))
    assert compare_versions.dropped(old) == (1, len(OPERATIONS) + 1)
    assert "gone" in capsys.readouterr().out


def test_a_version_is_not_compared_with_itself(tmp_path, monkeypatch, capsys):
    runner, link = tmp_path / "runner", tmp_path / "link"
    runner.write_bytes(b"x")
    link.symlink_to(runner)
    monkeypatch.setattr(compare_versions, "changed", lambda _: True)
    assert compare_versions.main("old", "rounds", str(runner), str(link), "jobs") == 1
    monkeypatch.setattr(compare_versions, "changed", lambda _: False)
    assert compare_versions.main("old", "rounds") == 1
    assert capsys.readouterr().err.count("with itself") == 2


def test_only_the_commit_of_this_checkout_is_this_version(tmp_path, monkeypatch):
    def git(*command):
        subprocess.run(["git", "-C", tmp_path, "-c", "user.name=a", "-c", "user.email=a@b", *command], check=True)

    (tmp_path / "file").write_text("1")
    git("init", "-q")
    git("add", "file")
    git("commit", "-qm", "one")
    monkeypatch.setattr(compare_versions, "ROOT", tmp_path)
    assert not compare_versions.changed("HEAD")
    (tmp_path / "file").write_text("2")
    assert compare_versions.changed("HEAD")
    with pytest.raises(subprocess.CalledProcessError):
        compare_versions.changed("no-such-tag")


@pytest.mark.parametrize(
    ("version", "examples", "rounds", "code", "without"),
    [
        (1, 0, 0, 0, 2),
        (1, 1, 0, 1, 1),
        (1, 0, 1, 1, 1),
        (2, 0, 0, 0, 2),
        (2, 1, 0, 3, 2),
        (2, 0, 1, 1, 1),
        (2, 1, 1, 1, 1),
    ],
)
def test_only_a_change_of_the_rules_explains_a_difference(
    monkeypatch, capsys, version, examples, rounds, code, without
):
    """A difference under a higher version is 3: somebody still has to compare it with the proposal. Without the two
    runners the hostile jobs are not compared, and that is said first, also beside such a difference."""
    metas = cycle([{"version": 1, "scoring": 1}, {"version": version, "scoring": 1}])
    counts = cycle([(examples, 9), (0, 9), (rounds, 9)])
    monkeypatch.setattr(compare_versions, "changed", lambda _: True)
    monkeypatch.setattr(compare_versions, "dropped", lambda _: (0, 9))
    monkeypatch.setattr(compare_versions, "unpack", lambda *_: None)
    monkeypatch.setattr(compare_versions, "meta", lambda _: next(metas))
    monkeypatch.setattr(compare_versions, "differences", lambda *_: next(counts))
    monkeypatch.setattr(compare_versions, "hostile", lambda *_: (0, 9))
    monkeypatch.setattr(compare_versions.Path, "samefile", lambda *_: False)
    for runners, wanted in ((), without), (("a", "b", "jobs"), code):
        assert compare_versions.main("old", "rounds", *runners) == wanted
        said = capsys.readouterr().err
        assert ("not compared: hostile jobs" in said) == (not runners)
        assert ("with the proposal" in said) == (code == 3)
