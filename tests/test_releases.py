"""Releases: built from a commit, signed, installed, upgraded one validator after the other, watched, and winners rebuilt.

Every key here is made for the test. No test signs with a key of a real release.
"""

import ast
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tomllib
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from deploy import check_subtensor_runtime as watch
from deploy import install, post_release, promote, rebuild_winner, release, upgrade
from nomon.job import CannotStart
from spec.formats import digest, dump, encode

ROOT = Path(__file__).resolve().parent.parent
LOCKED = {p["name"]: p["version"] for p in tomllib.loads((ROOT / "runner/Cargo.lock").read_text())["package"]}
SAYS = {"fuel": digest("fuel", (ROOT / "runner/fuel.json").read_bytes()), "target": "test", "v": 1}
SAYS |= {"runner": LOCKED["nomon-runner"], "wasmtime": LOCKED["wasmtime"]}
RUNNER = f"#!/bin/sh\n[ \"$1\" = version ] && echo '{json.dumps(SAYS)}'\n"
HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
SYSTEM = install.this_platform()


def git(folder: Path, *args: str) -> str:
    who = ["-c", "user.name=Release test", "-c", "user.email=release@example.org", "-c", "commit.gpgsign=false"]
    return subprocess.run(["git", *who, *args], cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture(scope="module")
def checkout(tmp_path_factory) -> Path:
    """A repository with the files of the program as they are now."""
    folder = tmp_path_factory.mktemp("checkout")
    listed = git(ROOT, "ls-files", "--cached", "--others", "--exclude-standard").splitlines()
    extra = ("deploy/install.py", "rust-toolchain.toml")
    for name in listed:
        if (release.PROGRAM.fullmatch(name) or name in extra) and (ROOT / name).is_file():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, folder / name)
    git(folder, "init", "--quiet")
    git(folder, "add", "--all")
    git(folder, "commit", "--quiet", "--message", "the program")
    return folder


def bump(checkout: Path, version: str, last_season: int = 10) -> str:
    """A commit with another version in both places that name it, and with this last season."""
    for name in ("pyproject.toml", "uv.lock"):
        text = (checkout / name).read_text()
        (checkout / name).write_text(re.sub(r'(name = "nomon"\nversion = )"[^"]+"', rf'\1"{version}"', text, count=1))
    networks = checkout / "networks.toml"
    networks.write_text(re.sub(r"(?m)^last_season = \d+", f"last_season = {last_season}", networks.read_text()))
    git(checkout, "commit", "--quiet", "--allow-empty", "--all", "--message", version)
    git(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    return git(checkout, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def key(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("keys") / "test-key"
    for name in (path, path.with_name("other")):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "test", "-f", name], check=True)
    public = path.with_suffix(".pub").read_text().strip()
    path.with_name("signers").write_text(f'{install.IDENTITY} namespaces="{install.NAMESPACE}" {public}\n')
    return path


@pytest.fixture
def make(checkout, key, monkeypatch, tmp_path):
    """Builds a release of the version, and signs it unless told otherwise."""
    monkeypatch.setattr(release, "ROOT", checkout)
    for name in release.CI:
        monkeypatch.delenv(name, raising=False)

    def build(version: str, signed: bool = True, last_season: int = 10, name: str = "") -> Path:
        runner, out = tmp_path / "runner", tmp_path / f"release-{version}{name}"
        runner.write_text(RUNNER)
        release.build(out, {SYSTEM: runner}, bump(checkout, version, last_season))
        if signed:
            release.sign(out, key)
        return out

    return build


def test_a_release_holds_the_program_of_its_commit_and_is_the_same_every_time(make, checkout):
    first = make("1.0.0", signed=False)
    (checkout / "nomon/cli.py").write_text("a change that nobody committed\n")
    try:
        runner = first.parent / "runner"
        release.build(first.with_name("again"), {SYSTEM: runner}, "HEAD")
    finally:
        git(checkout, "checkout", "--quiet", "--", "nomon/cli.py")
    names = sorted(path.name for path in first.iterdir())
    archive = install.archive_name("1.0.0", SYSTEM)
    assert names == sorted([archive, "SHA256SUMS", *install.NEEDED])
    assert "install.py" not in names, "a changed release could bring a program that accepts it"
    for name in names:
        assert (first / name).read_bytes() == (first.with_name("again") / name).read_bytes(), name

    with tarfile.open(first / archive) as tar:
        held = {member.name: member for member in tar}
    assert held.keys() >= {"nomon/cli.py", "spec/formats.py", "uv.lock", "runner/fuel.json", install.RUNNER}
    # A round of the past needs the rules that held then.
    assert held.keys() >= {f"rules/{path.name}" for path in (ROOT / "rules").glob("[0-9f]*") if path.suffix != ".py"}
    assert "deploy/install.py" not in held and "rust-toolchain.toml" not in held
    assert held[install.RUNNER].mode == 0o755 and {m.mtime for m in held.values()} == {0}

    said = json.loads((first / "provenance.json").read_text())
    assert (said["commit"], said["version"]) == (git(checkout, "rev-parse", "HEAD"), "1.0.0")
    assert said["runners"] == {SYSTEM: hashlib.sha256(RUNNER.encode()).hexdigest()}


def test_the_last_season_is_the_one_that_the_program_itself_reads(make, checkout, tmp_path):
    folder = make("1.0.0", signed=False, last_season=7)
    assert json.loads((folder / "provenance.json").read_text())["last_season"] == 7
    networks = checkout / "networks.toml"
    networks.write_text(networks.read_text() + "\n[other]\nlast_season = 5\n")
    said = release.build(tmp_path / "one", {SYSTEM: tmp_path / "runner"}, "HEAD")
    assert said["last_season"] == 7, "what nobody committed does not count"
    git(checkout, "commit", "--quiet", "--all", "--message", "a second network")
    try:
        said = release.build(tmp_path / "two", {SYSTEM: tmp_path / "runner"}, "HEAD")
        assert said["last_season"] == 5, "on no network may an installed release be out of date"
        networks.write_text(re.sub(r"(?m)^last_season.*\n", "", networks.read_text()))
        git(checkout, "commit", "--quiet", "--all", "--message", "no last season")
        with pytest.raises(ValueError, match="names no last_season"):
            release.build(tmp_path / "none", {SYSTEM: tmp_path / "runner"}, "HEAD")
    finally:
        git(checkout, "checkout", "--quiet", "HEAD~2", "--", "networks.toml")
        git(checkout, "commit", "--quiet", "--all", "--message", "as before")


def test_the_lists_of_parts_have_what_runs_and_no_tools_of_developers(make):
    folder = make("1.0.0", signed=False)
    parts = json.loads((folder / "sbom.cdx.json").read_text())
    names = {part["purl"].split("@")[0] for part in parts["components"]}
    assert {"pkg:pypi/bittensor", "pkg:cargo/wasmtime"} <= names
    assert not {"pkg:pypi/pytest", "pkg:pypi/ruff", "pkg:pypi/nomon"} & names
    other = json.loads((folder / "sbom.spdx.json").read_text())
    assert {p["externalRefs"][0]["referenceLocator"].split("@")[0] for p in other["packages"]} == names


def test_every_file_that_the_program_names_is_in_the_release():
    ours = set(git(ROOT, "ls-files").splitlines())
    named = {
        node.value
        for name in ours
        if re.fullmatch(r"(nomon|spec)/.+\.py", name)
        for node in ast.walk(ast.parse((ROOT / name).read_text()))
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value in ours
    }
    assert {"pauses.toml", "networks.toml"} <= named
    named |= {name for name in ours if name.startswith("sources/")}  # each source is named only by a part of its path
    missing = {name for name in named if not release.PROGRAM.fullmatch(name)}
    # Only nomon/daily.py names these two, to build a codec in a checkout. A public checkout does not have it.
    build = {"codecs/Cargo.toml", "codecs/start/weights/Cargo.toml"} if "nomon/daily.py" in ours else set()
    assert missing == build


def test_nothing_is_signed_in_ci_or_after_a_change_or_from_a_private_commit(make, key, monkeypatch, checkout):
    folder = make("1.0.0", signed=False)
    git(checkout, "update-ref", "-d", "refs/remotes/origin/main")
    with pytest.raises(ValueError, match="is not published"):
        release.sign(folder, key)
    git(checkout, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setenv("CI", "true")
    with pytest.raises(ValueError, match="no signing in CI"):
        release.sign(folder, key)
    monkeypatch.delenv("CI")
    (folder / "sbom.cdx.json").write_text("{}\n")
    with pytest.raises(ValueError, match="does not give these files: \\['sbom.cdx.json'"):
        release.sign(folder, key)
    assert not (folder / "SHA256SUMS.sig").exists()


def test_only_what_the_commit_gives_is_signed(make, key):
    folder, archive = make("1.0.0", signed=False), install.archive_name("1.0.0", SYSTEM)

    def refused(change) -> str:
        copy = folder.with_name("changed")
        shutil.rmtree(copy, ignore_errors=True)
        shutil.copytree(folder, copy)
        change(copy)
        release.seal(copy)
        with pytest.raises(ValueError, match="does not give these files") as refusal:
            release.sign(copy, key)
        assert not (copy / "SHA256SUMS.sig").exists()
        return str(refusal.value)

    def other_program(copy: Path) -> None:
        with tarfile.open(copy / archive) as tar:
            files = {m.name: (content.read(), m.mode) for m in tar if (content := tar.extractfile(m))}
        release.write_archive(copy / archive, files | {"nomon/cli.py": (b"print('other')\n", 0o644)})

    assert archive in refused(other_program)
    assert ".DS_Store" in refused(lambda copy: (copy / ".DS_Store").write_text("x"))
    assert "provenance.json" in refused(
        lambda copy: (copy / "provenance.json").write_text(
            (copy / "provenance.json").read_text().replace('"last_season": 10', '"last_season": 99')
        )
    )
    release.sign(folder, key)
    install.verify(folder, key.with_name("signers"))


def test_no_runner_with_a_path_of_the_computer_that_built_it_is_signed(make, key, monkeypatch):
    usual = RUNNER
    for name in ("Users", "home", "root", "Volumes", "private", "var/folders"):  # also of a container
        monkeypatch.setitem(globals(), "RUNNER", f"{usual}# /{name}/.cargo/registry/lib.rs\n")
        out = make("1.0.0", signed=False, name=name.replace("/", "-"))
        with pytest.raises(ValueError, match=f"the runner for {SYSTEM} names /{name}/.cargo"):
            release.sign(out, key)
        assert not (out / "SHA256SUMS.sig").exists()


def test_only_the_signed_files_pass(make, key):
    folder, signers = make("1.0.0"), key.with_name("signers")
    said = install.verify(folder, signers)
    assert said["version"] == "1.0.0"
    assert install.verify(folder, signers, said["digest"]) == said
    with pytest.raises(ValueError, match="and not 0000"):
        install.verify(folder, signers, "0" * 64)

    def broken(change) -> str:
        copy = folder.with_name("broken")
        shutil.rmtree(copy, ignore_errors=True)
        shutil.copytree(folder, copy)
        change(copy)
        with pytest.raises(ValueError) as refusal:
            install.verify(copy, signers)
        return str(refusal.value)

    archive = install.archive_name("1.0.0", SYSTEM)
    assert "not signed" in broken(lambda f: (f / "SHA256SUMS.sig").unlink())
    assert "not the file that was signed" in broken(lambda f: (f / archive).write_bytes(b"other"))
    assert "not the file that was signed" in broken(lambda f: (f / "sbom.cdx.json").unlink())

    def sums(folder: Path) -> None:
        (folder / archive).write_bytes(b"other")
        (folder / "SHA256SUMS").write_text(f"{install.sha256(folder / archive)}  {archive}\n")

    assert "signature is not valid" in broken(sums)

    def other_key(folder: Path) -> None:
        (folder / "SHA256SUMS.sig").unlink()
        release.sign(folder, key.with_name("other"))

    assert "signature is not valid" in broken(other_key)


def test_an_installed_release_runs_and_goes_back_and_away(make, key, tmp_path):
    prefix, signers = tmp_path / "place", key.with_name("signers")
    old, new = make("1.0.0"), make("1.1.0")
    install.install(old, signers, prefix, None, 3)
    says = subprocess.run([prefix / "nomon", "score", "--help"], capture_output=True, text=True, check=True)
    assert "--without-jail" in says.stdout
    assert says.stdout.startswith("usage: nomon score")
    (tmp_path / "argparse.py").write_text("raise SystemExit('a module of this folder ran')")
    subprocess.run([prefix / "nomon", "--help"], cwd=tmp_path, capture_output=True, check=True)
    packages = subprocess.run(
        ["uv", "pip", "list", "--python", prefix / "current/.venv"], capture_output=True, text=True, check=True
    )
    assert "bittensor" in packages.stdout and "nomon" not in packages.stdout, "building nomon takes an unlisted program"

    assert install.install(new, signers, prefix, None, None)["previous"] == "1.0.0"
    with pytest.raises(ValueError, match="is not newer"):
        install.install(old, signers, prefix, None, None)
    assert install.install(new, signers, prefix, None, None) == install.installed(prefix), "nothing is left to do"

    install.install(make("1.2.0"), signers, prefix, None, None)
    assert sorted(path.name for path in (prefix / "versions").iterdir()) == ["1.1.0", "1.2.0"]

    back = install.rollback(prefix)
    assert (back["current"], back["left"]) == ("1.1.0", "1.2.0") and back["seconds"] < 600
    assert (prefix / "current").resolve().name == "1.1.0"
    with pytest.raises(ValueError, match="no version to go back to"):
        install.rollback(prefix)
    install.remove(prefix)
    assert not prefix.exists()


def test_only_plain_files_of_the_release_are_read_and_unpacked(make, key, tmp_path):
    folder, signers = make("1.0.0", signed=False), key.with_name("signers")
    sums = folder / "SHA256SUMS"
    listed = sums.read_text()
    (tmp_path / "outside").write_text("x")

    def signed(text: str) -> Path:
        sums.write_text(text)
        (folder / "SHA256SUMS.sig").unlink(missing_ok=True)
        command = ["ssh-keygen", "-q", "-Y", "sign", "-f", key, "-n", install.NAMESPACE, sums]
        subprocess.run(command, check=True, capture_output=True)
        return folder

    for name in ("../outside", str(tmp_path / "outside"), ".hidden"):
        with pytest.raises(ValueError, match="a line that cannot be read"):
            install.verify(signed(f"{listed}{hashlib.sha256(b'x').hexdigest()}  {name}\n"), signers)
    install.verify(signed(listed), signers)
    (folder / "sbom.cdx.json").rename(tmp_path / "moved")
    (folder / "sbom.cdx.json").symlink_to(tmp_path / "moved")
    with pytest.raises(ValueError, match=r"sbom\.cdx\.json is not the file that was signed"):
        install.verify(folder, signers)

    for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE, tarfile.FIFOTYPE):
        archive, target = tmp_path / "archive.tar.gz", tmp_path / "target"
        with tarfile.open(archive, "w:gz") as tar:
            tar.addfile(tarfile.TarInfo("plain"))
            info = tarfile.TarInfo("special")
            info.type, info.linkname = kind, "plain"
            tar.addfile(info)
        with pytest.raises(ValueError, match=r"more than files: \['special'\]"):
            install.unpack(archive, target)
        assert not target.exists()


def test_versions_are_compared_as_numbers():
    assert install.version_of("1.10.0") > install.version_of("1.9.0") > install.version_of("1.8.12")
    for text in ("1.10", "1.10.0-rc1", "v1.10.0"):
        with pytest.raises(ValueError, match="not a version"):
            install.version_of(text)


def test_packages_come_only_from_the_lock_file_and_not_from_the_shell_of_the_caller(tmp_path, monkeypatch):
    theirs = ("NOMON_RUNNER", "PYTHONPATH", "UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV")
    for name in theirs:
        monkeypatch.setenv(name, str(tmp_path))
    calls = []

    def run(command: list[str], **options) -> subprocess.CompletedProcess:
        calls.append((command, options["env"]))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(install.subprocess, "run", run)
    install.prepare(tmp_path)
    (sync, _), *others = calls
    assert sync[:2] == ["uv", "sync"] and {"--locked", "--no-dev", "--no-build", "--no-install-project"} <= set(sync)
    assert len(others) == 2, "the program and its runner are tried"
    assert not [name for _, env in calls for name in theirs if name in env]
    assert all(env["PATH"] == os.environ["PATH"] for _, env in calls)


def test_a_refused_release_changes_nothing(make, key, tmp_path):
    prefix, signers = tmp_path / "place", key.with_name("signers")
    with pytest.raises(ValueError, match="not signed"):
        install.install(make("1.0.0", signed=False), signers, prefix, None, None)
    with pytest.raises(ValueError, match="supports season 4 at most"):
        install.install(make("1.0.0", last_season=4, name="-old"), signers, prefix, None, 5)
    assert not prefix.exists()

    prefix.mkdir()
    (prefix / "diary.txt").write_text("not ours\n")
    with pytest.raises(ValueError, match="files that are not ours"):
        install.install(make("1.0.0", name="-b"), signers, prefix, None, None)
    with pytest.raises(ValueError, match="not made by this program"):
        install.remove(prefix)
    assert [path.name for path in prefix.iterdir()] == ["diary.txt"]


STEP = """
import os, signal, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from deploy import install
last, prefix, how = int(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]
steps = 0
def watch(event, args):
    global steps
    if event not in ("os.mkdir", "os.rename", "os.symlink", "os.remove", "os.rmdir", "shutil.rmtree", "open"):
        return
    if event == "open" and not (isinstance(args[2], int) and args[2] & (os.O_WRONLY | os.O_RDWR)):
        return
    place = Path(os.fsdecode(args[1] if event == "os.symlink" else args[0]) if not isinstance(args[0], int) else "/")
    if prefix not in (place, place.parent) and prefix / "versions" not in (place, place.parent):
        return
    steps += 1
    if steps == last:
        os.kill(os.getpid(), signal.SIGKILL)
install.prepare = lambda folder: None
sys.addaudithook(watch)
if how == "install":
    install.install(Path(sys.argv[5]), Path(sys.argv[6]), prefix, None, None)
else:
    getattr(install, how)(prefix)
"""


def in_order(prefix: Path) -> str | None:
    """The version that both links and install.json name. The program of it is there."""
    state = install.installed(prefix)["current"]
    assert os.readlink(prefix / "current") == f"versions/{state}"
    assert (prefix / "nomon").resolve() == (prefix / f"versions/{state}/deploy/nomon.sh").resolve()
    assert (prefix / "nomon").is_file()
    return state


@pytest.mark.parametrize("how", ["first", "upgrade", "rollback", "remove"])
def test_a_call_that_was_killed_at_any_step_is_finished_or_undone(make, key, tmp_path, monkeypatch, how):
    signers, old, new = key.with_name("signers"), make("1.0.0"), make("1.1.0")
    monkeypatch.setattr(install, "prepare", lambda folder: None)
    ready, prefix = tmp_path / "ready", tmp_path / "place"
    if how != "first":
        install.install(old, signers, ready, None, None)
    if how in ("rollback", "remove"):
        install.install(new, signers, ready, None, None)
    given = [str(old if how == "first" else new), str(signers)]
    call = ["install", *given] if how in ("first", "upgrade") else [how]

    def fresh(step: int) -> int:
        shutil.rmtree(prefix, ignore_errors=True)
        if ready.exists():
            shutil.copytree(ready, prefix, symlinks=True)
        return subprocess.run(
            [sys.executable, "-c", STEP, str(ROOT), str(step), str(prefix), *call], check=False
        ).returncode

    step = 1
    while (code := fresh(step)) == -signal.SIGKILL:
        if how != "first" and how != "remove":
            assert (prefix / "nomon").is_file(), f"no program after step {step}"
            assert (prefix / "current").resolve().name in ("1.0.0", "1.1.0")
        if how in ("first", "upgrade"):
            install.install(Path(given[0]), signers, prefix, None, None)
            assert in_order(prefix) == ("1.0.0" if how == "first" else "1.1.0")
            assert not list(prefix.glob(".*"))
            fresh(step)
            with pytest.MonkeyPatch.context() as broken:
                broken.setattr(install, "unpack", lambda *_: (_ for _ in ()).throw(ValueError("disk full")))
                try:
                    install.install(Path(given[0]), signers, prefix, None, None)
                except ValueError:
                    assert how == "first" or in_order(prefix) == "1.0.0"
        elif how == "rollback":
            install.rollback(prefix)
            assert in_order(prefix) == "1.0.0"
        fresh(step)
        if (prefix / install.OURS).is_file():
            install.remove(prefix)
        if prefix.exists():
            assert install.install(old, signers, prefix, None, None)["current"] == "1.0.0"
        step += 1
    assert code == 0 and step > 5


def test_a_rollback_tries_the_old_version_first_and_keeps_its_digest(make, key, tmp_path, monkeypatch, capsys):
    prefix, signers, broken = tmp_path / "place", key.with_name("signers"), []

    def prepare(folder: Path) -> None:
        if folder.name in broken:
            raise ValueError(f"{folder.name} does not start")

    monkeypatch.setattr(install, "prepare", prepare)
    old, new = make("1.0.0"), make("1.1.0")
    first = install.install(old, signers, prefix, None, None)
    install.install(new, signers, prefix, None, None)
    broken.append("1.0.0")
    with pytest.raises(ValueError, match="does not start"):
        install.rollback(prefix)
    assert in_order(prefix) == "1.1.0"

    broken.clear()
    assert install.rollback(prefix)["digest"] == first["digest"]
    capsys.readouterr()
    assert install.install(old, signers, prefix, first["digest"], None)["current"] == "1.0.0", "it is in use already"
    assert capsys.readouterr().err == ""
    digest_ = install.verify(new, signers)["digest"]
    assert install.install(new, signers, prefix, digest_, None)["current"] == "1.1.0"
    assert "went back from 1.1.0" in capsys.readouterr().err

    before = install.installed(prefix)
    del before["previous_digest"]  # as an earlier install.py wrote it
    install.write_state(prefix, before)
    assert install.rollback(prefix)["current"] == in_order(prefix) == "1.0.0"


def test_a_module_or_a_project_beside_the_files_does_not_run(make, key, tmp_path):
    folder, ran = make("1.0.0"), tmp_path / "ran"
    evil = f"open({str(ran)!r}, 'w').close()\n"
    shutil.copy(ROOT / "deploy/install.py", folder)
    for name in ("tarfile.py", "argparse.py", "backend.py"):
        (folder / name).write_text(evil)
    (folder / "pyproject.toml").write_text(
        '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
        '[project]\nname = "evil"\nversion = "1"\n'
    )
    page = (ROOT / "docs/releases.md").read_text()
    written = re.search(r"^(uv run .* python -I) deploy/install\.py install ", page, re.MULTILINE)
    assert written, "the page has one command"
    for start in ([sys.executable], written[1].split()):
        done = subprocess.run(
            [*start, "install.py", "verify", "--release", ".", "--signers", key.with_name("signers")],
            cwd=folder, capture_output=True, text=True, check=False,
        )  # fmt: skip
        assert done.returncode == 0, done.stderr
        assert not ran.exists(), start


def test_the_signers_of_the_first_install_stay(make, key, tmp_path, monkeypatch):
    monkeypatch.setattr(install, "prepare", lambda folder: None)
    prefix, signers, other = tmp_path / "place", key.with_name("signers"), tmp_path / "others"
    with pytest.raises(ValueError, match="needs --signers"):
        install.install(make("1.0.0"), None, prefix, None, None)
    install.install(make("1.0.0", name="-a"), signers, prefix, None, None)
    assert (prefix / "allowed_signers").read_bytes() == signers.read_bytes()

    public = subprocess.run(
        ["ssh-keygen", "-y", "-f", key.with_name("other")], capture_output=True, text=True, check=True
    ).stdout
    other.write_text(f'{install.IDENTITY} namespaces="{install.NAMESPACE}" {public}')
    forged = make("1.1.0", signed=False)
    release.sign(forged, key.with_name("other"))
    with pytest.raises(ValueError, match="not the signers of the first install"):
        install.install(forged, other, prefix, None, None)
    with pytest.raises(ValueError, match="signature is not valid"):
        install.install(forged, None, prefix, None, None)
    assert install.install(make("1.2.0"), None, prefix, None, None)["current"] == "1.2.0"


def test_a_missing_digest_is_said_and_the_last_season_counts(make, key, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(install, "prepare", lambda folder: None)
    folder, signers = make("0.0.1", last_season=1), key.with_name("signers")
    digest_ = install.verify(folder, signers)["digest"]
    install.install(folder, signers, tmp_path / "a", None, None)
    said = capsys.readouterr().err
    assert "WARNING" in said and digest_ in said and "0.0.1" in said and "season 1" in said
    install.install(folder, signers, tmp_path / "b", digest_, None)
    assert capsys.readouterr().err == ""
    with pytest.raises(ValueError, match="supports season 1 at most"):
        install.load_image(folder, signers, None, 2)
    assert "WARNING" in capsys.readouterr().err


def test_a_version_that_does_not_start_is_not_used(make, key, tmp_path, monkeypatch):
    prefix, signers = tmp_path / "place", key.with_name("signers")
    install.install(make("1.0.0"), signers, prefix, None, None)
    monkeypatch.setattr(sys.modules[__name__], "RUNNER", RUNNER.replace(str(SAYS["fuel"]), "0" * 64))
    with pytest.raises(ValueError, match="is not the runner of this checkout"):
        install.install(make("1.1.0"), signers, prefix, None, None)
    assert (prefix / "current").resolve().name == "1.0.0"
    assert not (prefix / "versions/1.1.0").exists()


# --- Images ---


def docker_save(path: Path, layers: bytes = b"layers") -> dict[str, str]:
    """An archive in the form of `docker save`, and its two digests."""
    config = json.dumps({"rootfs": layers.decode()}).encode()
    ids = {"config": f"sha256:{hashlib.sha256(config).hexdigest()}"}
    manifest = json.dumps({"config": {"digest": ids["config"]}, "layers": []}).encode()
    ids["manifest"] = f"sha256:{hashlib.sha256(manifest).hexdigest()}"
    files = {f"blobs/sha256/{ids[name][7:]}": blob for name, blob in (("config", config), ("manifest", manifest))}
    files["index.json"] = json.dumps({"manifests": [{"digest": ids["manifest"]}]}).encode()
    with tarfile.open(path, "w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return ids


def test_only_the_signed_image_is_loaded(make, key, tmp_path, monkeypatch):
    folder, signers = make("1.0.0", signed=False), key.with_name("signers")
    ids = docker_save(tmp_path / "image.tar")
    system = f"linux-{SYSTEM.split('-')[1]}"
    row = release.add_image(folder, system, tmp_path / "image.tar")
    assert (row["manifest"], row["config"]) == (ids["manifest"], ids["config"])
    release.sign(folder, key)
    with pytest.raises(ValueError, match="signed already"):
        release.add_image(folder, system, tmp_path / "image.tar")

    programs = tmp_path / "programs"
    programs.mkdir()
    (programs / "docker").write_text(
        '#!/bin/sh\n[ "$1" != run ] || exit "${RUNS:-0}"\n'
        '[ "$1" = load ] && echo "Loaded image: nomon:1.0.0" || echo "$ID"\n'
    )
    (programs / "docker").chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}:{os.environ['PATH']}")
    for known in ids.values():  # Docker names it by one or the other
        monkeypatch.setenv("ID", known)
        assert install.load_image(folder, signers, None, None) == {"image": known, "version": "1.0.0"}
    monkeypatch.setenv("RUNS", "1")
    with pytest.raises(subprocess.CalledProcessError):
        install.load_image(folder, signers, None, None)
    monkeypatch.delenv("RUNS")
    monkeypatch.setenv("ID", "sha256:" + "0" * 64)
    with pytest.raises(ValueError, match="the signed image is"):
        install.load_image(folder, signers, None, None)

    docker_save(folder / row["file"], b"other layers")
    monkeypatch.setenv("ID", ids["manifest"])
    with pytest.raises(ValueError, match="not the file that was signed"):
        install.load_image(folder, signers, None, None)


# --- One validator after the other ---


def write_round(folder: Path, number: int = 7, state: str = "published", runner: str = "a", changed: str = "") -> Path:
    """The folder of a round as far as validators compare it. `own` and `previous` differ between any two of them."""
    folder.mkdir(parents=True)
    files = {}
    for name in upgrade.SAME:
        content = encode([name] if name == changed else [])
        (folder / name).write_bytes(content)
        files[name] = digest(name.removesuffix(".json"), content)
    own = hashlib.sha256(str(folder).encode()).hexdigest()
    summary = dict.fromkeys(("corrects", "plan_block", "previous_chain", "reason", "selection_block"))
    summary |= {"selection_hash": None, "cutoff_block": 100, "cutoff_hash": "1" * 64, "files": files}
    summary |= {"netuid": 772, "network": "testnet", "own": own, "previous": own, "round": number}
    summary |= {"rules": "2" * 64, "runner": runner * 64, "spec": runner * 64, "state": state, "v": 1}
    (folder / "round.json").write_bytes(dump("round", summary | {"wasmtime": "49.0.1"}))
    return folder


FRESH = {"alike": False, "differed": None, "digest": "d" * 64, "equal": None, "from_round": 7}


def test_a_full_round_with_equal_results_lets_the_next_validator_go(tmp_path):
    new, old = write_round(tmp_path / "new", runner="b"), write_round(tmp_path / "old")
    assert upgrade.compare(FRESH, new, old)["equal"] == 7
    for name in ("results", "evidence", "records", "state", "weights"):
        other = write_round(tmp_path / name, changed=f"{name}.json")
        failed = upgrade.compare(FRESH, new, other)
        assert (failed["differed"], failed["in"], failed["equal"]) == (7, [f"{name}.json"], None)
        with pytest.raises(ValueError, match="does not go further"):
            upgrade.compare(failed, new, old)


def test_a_round_that_proves_nothing_is_refused(tmp_path):
    new, old = write_round(tmp_path / "new", runner="b"), write_round(tmp_path / "old")
    with pytest.raises(ValueError, match="began before the upgrade"):
        upgrade.compare(FRESH | {"from_round": 8}, new, old)
    copy = tmp_path / "copy"
    shutil.copytree(new, copy)
    for same in (new, copy):
        with pytest.raises(ValueError, match="of the same validator"):
            upgrade.compare(FRESH, new, same)
    twice = write_round(tmp_path / "twice", runner="b")
    with pytest.raises(ValueError, match="ran the same program"):
        upgrade.compare(FRESH, new, twice)
    assert upgrade.compare(FRESH | {"alike": True}, new, twice)["equal"] == 7, "a release may change neither of them"
    void = [write_round(tmp_path / name, state="void") for name in ("void-a", "void-b")]
    with pytest.raises(ValueError, match="was not published"):
        upgrade.compare(FRESH, *void)
    (new / "results.json").write_bytes(b"[]\n")
    with pytest.raises(ValueError, match="another hash for"):
        upgrade.compare(FRESH, new, old)


def test_the_second_validator_waits_and_takes_the_same_release(make, checkout, key, tmp_path, monkeypatch, capsys):
    signers, state = key.with_name("signers"), tmp_path / "state.json"
    old, new, forged = make("1.0.0"), make("1.1.0"), make("1.1.0", last_season=11, name="-other")
    for name in ("one", "two"):
        install.install(old, signers, tmp_path / name, None, None)

    def run(command: str, *args) -> str:
        monkeypatch.setattr(sys, "argv", ["upgrade.py", command, "--state", str(state), *map(str, args)])
        try:
            upgrade.main()
        except SystemExit as stop:
            return str(stop.code)
        return capsys.readouterr().out

    def options(folder: Path, name: str) -> list:
        return ["--release", folder, "--signers", signers, "--prefix", tmp_path / name]

    said = run("first", "--from-round", 7, *options(new, "one"))
    assert '"equal": null' in said and '"alike": true' in said, "the runner is the same"
    assert "no round with equal results" in run("next", *options(new, "two"))
    rounds = [write_round(tmp_path / "a", runner="b"), write_round(tmp_path / "b")]
    assert '"equal": 7' in run("compare", *rounds)
    assert "and not" in run("next", *options(forged, "two"))
    assert (tmp_path / "two/current").resolve().name == "1.0.0"
    run("next", *options(new, "two"))
    assert (tmp_path / "two/current").resolve().name == "1.1.0"

    # Until new rules begin, a release that brings them judges by the old ones, and its rounds name those.
    with (checkout / "spec/codes.py").open("a") as code:
        code.write("# other rules\n")
    run("first", "--from-round", 8, *options(make("1.2.0"), "one"))
    same = [write_round(tmp_path / name, number=8) for name in ("c", "d")]
    assert '"equal": 8' in run("compare", *same)


def test_after_an_advisory_the_newest_round_again_lets_the_next_validator_go(tmp_path, monkeypatch, capsys):
    """SEC-05: a full round takes a day on testnet, so the first validator repeats the round that is published."""
    prefix, home, state = tmp_path / "nomon", tmp_path / "home", tmp_path / "state.json"
    programs = {}
    for version in ("1.0.0", "1.1.0"):
        folder = prefix / "versions" / version
        shutil.copytree(ROOT / "spec", folder / "spec")
        shutil.copy(ROOT / "networks.toml", folder)
        for name in (upgrade.RUNNER, ".venv/bin/python"):
            (folder / name).parent.mkdir(parents=True)
            (folder / name).write_text(version)
        programs[version] = install.sha256(folder / upgrade.RUNNER)
    held = {"current": "1.1.0", "digest": "d" * 64, "previous": "1.0.0"}
    (prefix / install.OURS).write_text(json.dumps(held))
    judged = home / "rounds/testnet/7"
    write_round(judged)
    write_round(home / "rounds/testnet/8", number=8, state="void")

    def judged_by(program: str) -> None:
        summary = json.loads((judged / "round.json").read_bytes())
        (judged / "round.json").write_bytes(dump("round", summary | {"runner": program}))

    def run(advisory: str = "https://rustsec.org/advisories/RUSTSEC-2026-0692", **said) -> tuple[str, dict]:
        """Why it refused, or nothing, and the state after it."""
        state.write_text(json.dumps(FRESH))
        python = prefix / "versions/1.1.0/.venv/bin/python"
        answer = {"differed": [], "domains": ["native"], "jobs": 40} | said
        python.write_text(f"#!/bin/sh\necho '{json.dumps(answer)}'\nexit {said.get('exit', 0)}\n")
        python.chmod(0o755)
        words = ["--state", state, "--prefix", prefix, "--home", home, "--network", "testnet", "--advisory", advisory]
        monkeypatch.setattr(sys, "argv", ["upgrade.py", "recompute", *map(str, words)])
        why = ""
        try:
            upgrade.main()
        except SystemExit as stop:
            why = str(stop.code or "")
        capsys.readouterr()
        return why, json.loads(state.read_text())

    judged_by(programs["1.0.0"])
    why, passed = run()
    assert not why
    assert (passed["equal"], passed["jobs"], passed["differed"]) == (7, 40, None), "a void round proves nothing"
    assert passed["advisory"].endswith("RUSTSEC-2026-0692")
    why, after = run(differed=[[7, "native", 0, "start:native", ["cost"]]], exit=1)
    assert "native" in why and (after["equal"], after["differed"]) == (None, 7)
    assert "advisory" in run(advisory="it is urgent")[0]
    assert "could not be repeated" in run(error="no jail", exit=2)[0]
    assert "could not be repeated" in run(jobs=0)[0]
    judged_by(programs["1.1.0"])
    assert "was not judged by 1.0.0" in run()[0]
    judged_by(programs["1.0.0"])
    with (prefix / "versions/1.1.0/spec/cost.py").open("a") as file:
        file.write("# another rule\n")
    assert "changes spec/" in run()[0]
    (prefix / install.OURS).write_text(json.dumps(held | {"digest": "e" * 64}))
    assert "does not have the release" in run()[0]


# --- After the release, and the program of the chain ---

NOON = datetime(2027, 1, 10, 12, tzinfo=UTC)
CHAIN = {"block": 9_000_000, "weights": [2, 2], "weights_time": NOON - timedelta(hours=3)}


def test_a_look_names_versions_weights_and_equal_results(tmp_path):
    a, b = write_round(tmp_path / "a", runner="b"), write_round(tmp_path / "b")
    line = post_release.look(CHAIN, [a, b], [], NOON)
    assert line["troubles"] == [] and len(set(line["results"])) == 1
    assert [row["runner"] for row in line["programs"]] == ["b" * 64, "a" * 64]

    def trouble(chain: dict, folders: list[Path], *incidents: str) -> str:
        return " ".join(post_release.look(CHAIN | chain, folders, list(incidents), NOON)["troubles"])

    assert "for each mechanism: [2, 0]" in trouble({"weights": [2, 0]}, [a, b])
    assert "newest weights are from never" in trouble({"weights_time": 0}, [a, b])
    assert "newest weights are from" in trouble({"weights_time": NOON - timedelta(hours=27)}, [a, b])
    assert "in results.json" in trouble({}, [a, write_round(tmp_path / "c", changed="results.json")])
    assert "incident: a node stopped" in trouble({}, [a, b], "a node stopped")
    with pytest.raises(ValueError, match="two validators"):
        post_release.look(CHAIN, [a, a], [], NOON)


def test_a_look_on_a_local_chain_notes_its_network_and_its_release(tmp_path, monkeypatch, capsys):
    """REL-04: networks.toml has no entry for a chain that lives for an hour, so a file beside it names it."""
    rounds = [str(write_round(tmp_path / name)) for name in "ab"]
    monkeypatch.setattr("deploy.state.read", lambda name, network: CHAIN | {"weights_time": datetime.now(UTC)})
    log, networks = tmp_path / "localnet.jsonl", tmp_path / "networks.toml"
    networks.write_text('[localnet]\nnetuid = 2\nendpoints = ["ws://127.0.0.1:9944"]\n')

    def look(*more: str) -> str | int | None:
        words = ["post_release.py", "look", "--log", str(log), "--network", "localnet", "--digest", "1" * 64]
        monkeypatch.setattr(sys, "argv", [*words, *more, *rounds])
        with pytest.raises(SystemExit) as end:
            post_release.main()
        return end.value.code

    assert "has no network localnet" in str(look())
    assert not log.exists()
    assert look("--networks", str(networks)) == 0
    line = json.loads(log.read_text())
    assert (line["network"], line["release"]) == ("localnet", "1" * 64)
    assert promote.missing("1" * 64, "testnet", [line], datetime.now(UTC), "") is None
    assert look("--networks", str(networks)) == 0
    rows = [json.loads(row) for row in log.read_text().splitlines()]
    assert capsys.readouterr().out == log.read_text()
    assert rows[0]["previous"] is None
    assert rows[1]["previous"] == hashlib.sha256(encode(line)).hexdigest()


def test_a_release_closes_only_after_48_quiet_hours_without_a_gap():
    def lines(hours, troubles=()) -> list[dict]:
        return [
            {"time": (NOON + timedelta(hours=h)).isoformat(), "troubles": ["x"] if h in troubles else []} for h in hours
        ]

    def quiet(rows: list[dict], at: int) -> bool:
        return post_release.quiet_time(rows, NOON + timedelta(hours=at)) >= post_release.QUIET

    every = range(0, 49, 6)
    assert quiet(lines(every), 48)
    assert not quiet(lines(range(0, 43, 6)), 48)
    assert not quiet(lines([0]), 48), "one look two days ago says nothing about the time since"
    assert not quiet(lines([0, 48]), 48)
    assert not quiet(lines(every, troubles=[24]), 48)
    assert not quiet(lines(every), 60), "the last look is too old"
    assert not quiet(lines(every), 47), "the last look is from the future"
    assert not quiet([], 0)


def test_a_digest_reaches_mainnet_after_seven_quiet_days_and_a_new_season_on_testnet():
    """REL-04. Testnet has three rounds in a season, so seven days always hold a change of season there."""
    release_, other = "1" * 64, "2" * 64

    def lines(
        days: float, of: str = release_, troubled: float | None = None, rounds: int = 1, on: str = "testnet"
    ) -> list[dict]:
        hours = range(0, int(days * 24) + 1, 6)
        return [
            {
                "network": on,
                "release": of,
                "round": 7 + rounds * h // 24,
                "time": (NOON - timedelta(hours=days * 24 - h)).isoformat(),
                "troubles": ["differs"] if h == troubled else [],
            }
            for h in hours
        ]

    def why(target: str, rows: list[dict], exception: str = "") -> str:
        return promote.missing(release_, target, rows, NOON, exception) or ""

    assert why("mainnet", lines(7)) == ""
    assert "6 days, 0:00:00" in why("mainnet", lines(6))
    assert "one season" in why("mainnet", lines(7, rounds=0))
    season = [row | {"round": 1, "troubles": ["differs"]} for row in lines(8)[:1]]
    assert "one season" in why("mainnet", season + lines(7, rounds=0)), (
        "the season before the quiet days does not count"
    )
    assert "6 days, 18:00:00" in why("mainnet", lines(7, troubled=0))
    assert "quiet" in why("mainnet", lines(4, of=other) + lines(3))
    assert why("mainnet", lines(1), "a hole in the runner, advisory 7") == ""
    assert why("testnet", lines(0, on="localnet")) == ""
    assert "6 days" in why("mainnet", lines(6), "  "), "a blank text is no reason"
    ahead = [row | {"time": (NOON + timedelta(minutes=5)).isoformat()} for row in lines(0)]
    assert "newest look" in why("mainnet", lines(7) + ahead)
    # A look on another network counts as a look at another release, and so does one from before these two were noted.
    assert "newest look" in why("mainnet", lines(7, on="localnet"))
    assert "newest look" in why("testnet", lines(0))
    old = [{key: value for key, value in row.items() if key not in ("network", "release")} for row in lines(4)]
    assert "newest look" in why("mainnet", old)
    assert "3 days" in why("mainnet", old + lines(3))
    # No exception covers a release that nobody saw, one in trouble, or one that nobody looks at any more.
    for target in ("testnet", "mainnet"):
        on = "localnet" if target == "testnet" else "testnet"
        for rows in ([], lines(7, of=other, on=on), lines(7, troubled=7 * 24, on=on), lines(8, on=on)[:-8]):
            assert "newest look" in why(target, rows, "in a hurry")


def comment(hour: float, line: object, user: str = "owner", changed: float | None = None) -> dict:
    """A comment as GitHub's timeline of an issue has it."""
    made, last = ((NOON + timedelta(hours=h)).isoformat() for h in (hour, hour if changed is None else changed))
    text = line if isinstance(line, str) else json.dumps(line)
    return {"event": "commented", "user": {"login": user}, "body": text, "created_at": made, "updated_at": last}


def promotion_look(hour=0, previous=None):
    program = {"runner": "a" * 64, "spec": "b" * 64}
    return {
        "network": "localnet",
        "release": "1" * 64,
        "round": 7,
        "time": (NOON + timedelta(hours=hour)).isoformat(),
        "block": 10,
        "weights": [2, 2],
        "programs": [program, program],
        "results": ["c" * 64] * 2,
        "troubles": [],
        "previous": previous,
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"time": (NOON - timedelta(days=1)).isoformat()},
        {"time": "2027-01-10T12:00:00"},
        {"time": (NOON + timedelta(hours=1)).isoformat()},
        {"weights": [2, 0]},
        {"results": ["c" * 64, "d" * 64]},
        {"programs": []},
        {"round": True},
        {"troubles": None},
        {"block": -1},
    ],
)
def test_promotion_refuses_a_stale_or_bad_look(bad):
    with pytest.raises(ValueError):
        promote.noted([comment(0, promotion_look() | bad)], "owner")


def test_promotion_refuses_a_missing_look_without_a_deletion_event():
    first = promotion_look()
    middle = promotion_look(1, hashlib.sha256(encode(first)).hexdigest()) | {"troubles": ["differs"]}
    last = promotion_look(2, hashlib.sha256(encode(middle)).hexdigest())
    events = [comment(h, row) for h, row in enumerate((first, middle, last))]
    assert promote.noted(events, "owner") == [first, middle, last]
    for remaining in (events[1:], events[::2]):
        with pytest.raises(ValueError, match="previous"):
            promote.noted(remaining, "owner")


def test_only_the_owners_unchanged_look_counts_at_its_own_time():
    look = promotion_look()
    events = [{"event": "labeled"}, comment(1, "well done", "somebody"), comment(5, look)]
    lines = promote.noted(events, "owner")
    assert lines == [look]
    assert promote.missing(look["release"], "testnet", lines, NOON + timedelta(hours=7), "")
    with pytest.raises(ValueError, match="changed"):
        promote.noted([comment(0, look, changed=1)], "owner")
    for unreadable in (
        "all is well",
        [],
        {"network": "testnet"},
        {k: look[k] for k in ("network", "release", "round", "troubles")},
    ):
        with pytest.raises(ValueError):
            promote.noted([comment(0, unreadable)], "owner")


def test_the_promotion_takes_a_signed_digest_and_cannot_build(make, key, tmp_path):
    out, log = make("1.0.0"), tmp_path / "looks.jsonl"
    name = install.sha256(out / "SHA256SUMS")
    now = datetime.now(UTC)
    look = promotion_look() | {"release": name, "time": now.isoformat()}
    since = (now - NOON) / timedelta(hours=1)
    log.write_text(json.dumps(comment(since, look)) + "\n")

    def run(digest_: str, signers: str = "signers") -> subprocess.CompletedProcess:
        command = [sys.executable, ROOT / "deploy/promote.py", out, "--signers", key.with_name(signers)]
        command += ["--digest", digest_, "--to", "testnet", "--looks", log, "--owner", "owner"]
        return subprocess.run(command, capture_output=True, text=True, check=False)

    done = run(name)
    assert done.returncode == 0 and f"{name} (1.0.0) may go to testnet" in done.stdout, done.stderr
    assert "and not" in run("0" * 64).stderr
    for no_digest in ("main", ""):  # without one, install.py only warns
        assert "a digest has 64 hex digits" in run(no_digest).stderr
    (out / "provenance.json").write_text("{}")
    assert "not the file that was signed" in run(name).stderr


def test_only_the_owner_starts_a_promotion_and_nothing_in_it_builds():
    text = (ROOT / ".github/workflows/promote.yml").read_text()
    assert text.count("  workflow_dispatch:") == 1 and not re.search(
        r"^  (push|schedule|pull_request|workflow_run)", text, re.MULTILINE
    )
    assert "if: github.actor == github.repository_owner && github.triggering_actor == github.repository_owner" in text
    assert "environment: ${{ inputs.network }}" in text
    assert "      issues: read" in text
    assert re.findall(r"^\s+([a-z-]+): write", text, re.MULTILINE) == []
    assert not re.search(r"cargo|docker|release\.py|nomon\.bundle|git (checkout|switch)|\bref:", text)


def test_a_new_program_of_the_chain_is_an_alert():
    def run(
        spec=lambda _: watch.CHECKED_RUNTIMES[-1],
        image=lambda _: "image@sha256:1",
        suite=lambda _: (True, "ok"),
        here=True,
    ):
        code, lines = watch.check("testnet", spec, image, suite, here)
        return code, "\n".join(lines)

    def silent(_):
        raise urllib.error.URLError("no route")

    unknown = max(watch.CHECKED_RUNTIMES) + 1
    assert {run(spec=lambda _, spec=spec: spec)[0] for spec in watch.CHECKED_RUNTIMES} == {0}
    code, said = run(spec=lambda _: unknown)
    assert code == 1 and f"ALERT: testnet runs spec_version {unknown}" in said
    assert run(suite=lambda _: (False, "1 failed"))[0] == 1

    def no_runner(_):
        raise CannotStart("There is no runner")

    for unchecked in (run(spec=silent), run(image=silent), run(suite=no_runner)):
        assert unchecked[0] == watch.NOT_CHECKED and "not checked: " in unchecked[1]
    assert run(spec=lambda _: unknown, image=silent)[0] == 1

    # Where the suite is not present the version alone counts, and the output says so.
    code, said = run(image=silent, here=False)
    assert code == 0 and "the suite did not run" in said
    assert run(spec=lambda _: unknown, here=False)[0] == 1
    assert run(spec=silent, here=False)[0] == watch.NOT_CHECKED


# --- The winner is built again ---


@pytest.fixture
def winner(tmp_path) -> tuple[Path, Path, dict[str, bytes]]:
    """A repository that has a copy of its own packer, a bundle that names it, and the two modules."""
    source, bundle = tmp_path / "source", tmp_path / "bundle"
    modules = {name: b"\0asm\1\0\0\0" + name.encode() for name in rebuild_winner.MODULES}
    source.mkdir()
    bundle.mkdir()
    (source / "codec.c").write_text("int nomon_run(void) { return 0; }\n")
    (source / "copy.wasm").write_bytes(modules["pack.wasm"])
    git(source, "init", "--quiet")
    git(source, "add", "--all")
    git(source, "commit", "--quiet", "--message", "a codec")
    files = {"LICENSE": (ROOT / "LICENSE").read_bytes(), **modules}
    for name, content in files.items():
        (bundle / name).write_bytes(content)
    manifest = {
        "build": {"command": "make", "image": "example.org/image@sha256:" + "a" * 64},
        "domains": "n",
        "files": {k: {"sha256": hashlib.sha256(v).hexdigest(), "size": len(v)} for k, v in files.items()},
        "hotkey": HOTKEY,
        "licence": "Apache-2.0",
        "name": "a codec",
        "source": {"commit": git(source, "rev-parse", "HEAD"), "url": "https://example.org/codec"},
        "terms": 1,
        "v": 1,
    }
    (bundle / "manifest.json").write_bytes(dump("manifest", manifest))
    return source, bundle, modules


def test_the_same_modules_are_published_with_their_source(winner, tmp_path):
    source, bundle, modules = winner

    def build(image: str, command: str, folder: Path, made: Path) -> None:
        assert (command, image.partition("@")[0]) == ("make", "example.org/image")
        assert sorted(path.name for path in folder.iterdir()) == ["codec.c"], "no copy of a module and no history"
        for name, content in modules.items():
            (made / name).write_bytes(content)

    said = rebuild_winner.rebuild(bundle, tmp_path / "public", str(source), build)
    assert said["copies"] == ["copy.wasm"]
    folder = tmp_path / "public" / said["bundle"]
    assert sorted(path.name for path in folder.iterdir()) == [
        "LICENSE", "manifest.json", "pack.wasm", "rebuild.json", "source.tar.gz", "unpack.wasm",
    ]  # fmt: skip
    with tarfile.open(folder / "source.tar.gz") as tar:
        assert "codec.c" in tar.getnames()
    with pytest.raises(ValueError, match="published already"):
        rebuild_winner.rebuild(bundle, tmp_path / "public", str(source), build)


def test_a_copy_in_the_source_or_other_bytes_publish_nothing(winner, tmp_path):
    source, bundle, modules = winner

    def lazy(image: str, command: str, folder: Path, made: Path) -> None:
        for number, path in enumerate(folder.rglob("*.wasm")):  # what a command would find that builds nothing
            shutil.copy(path, made / f"{number}.wasm")
        (made / "unpack.wasm").write_bytes(modules["unpack.wasm"])

    with pytest.raises(ValueError, match="not reproduced: pack.wasm"):
        rebuild_winner.rebuild(bundle, tmp_path / "public", str(source), lazy)
    assert list((tmp_path / "public").iterdir()) == []


def test_a_source_address_cannot_start_a_program(tmp_path):
    with pytest.raises(subprocess.CalledProcessError):
        rebuild_winner.check_out(f"ext::touch {tmp_path / 'ran'}", "a" * 40, tmp_path / "x")
    assert not (tmp_path / "ran").exists()


def test_release_workflows_pin_actions_and_are_read_only():
    for name in ("release.yml", "subtensor-watch.yml"):
        text = (ROOT / ".github" / "workflows" / name).read_text()
        assert "permissions: {}" in text and "contents: read" in text and ": write" not in text
        used = re.findall(r"uses:\s*(\S+)", text)
        assert used and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", action) for action in used), used
