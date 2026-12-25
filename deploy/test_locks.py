"""What the lock files promise holds (SEC-04): an install refuses another file, and no tool takes a young version.

A server on this machine plays the package index of each tool. It offers a package `waits` in two versions: 1.0.0 came
out an hour more than seven days ago, 2.0.0 an hour less. The tools read our own settings. deploy/ages.py, which lists
what is young in a lock file, reads the lock files that the tools wrote here.
"""

import base64
import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
import zipfile
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest

from deploy import ages
from tests.test_links import ROOT

AGES = {"1.0.0": timedelta(days=7, hours=1), "2.0.0": timedelta(days=7, hours=-1)}
NPMRC = ROOT / "website" / ".npmrc"


def run(folder: Path, *command: str, **settings: str) -> subprocess.CompletedProcess:
    return subprocess.run(command, check=False, cwd=folder, env=os.environ | settings, capture_output=True, text=True)


def test_an_install_refuses_another_hash(tmp_path):
    for name in ("pyproject.toml", "uv.lock", ".python-version"):
        (tmp_path / name).write_bytes((ROOT / name).read_bytes())
    lock, install = tmp_path / "uv.lock", ("uv", "sync", "--locked", "--only-group", "dev")
    good = lock.read_text()
    first_digit = r'(name = "pytest"\n(?:.+\n)*?wheels = \[\n.*hash = "sha256:)(.)'
    changed, count = re.subn(first_digit, lambda found: found[1] + ("1" if found[2] == "0" else "0"), good)
    assert count == 1

    lock.write_text(changed)
    refused = run(tmp_path, *install)
    assert refused.returncode != 0
    assert "Hash mismatch for `pytest==" in refused.stderr
    lock.write_text(good)
    assert run(tmp_path, *install).returncode == 0  # so nothing but the hash stood in the way


@pytest.fixture
def index(monkeypatch):
    """An index on this machine: its address, {path: (type, content)}, and {version of `waits`: when it came out}.

    It is asked without the proxy, which may be another machine. The install above needs the proxy where there is one.
    """
    for name in [name for name in os.environ if "proxy" in name.lower()]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("no_proxy", "127.0.0.1")  # without any such name, Python on macOS takes the proxy of the system
    pages: dict[str, tuple[str, bytes]] = {}

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            kind, content = pages.get(self.path, ("text/plain", None))
            self.send_response(404 if content is None else 200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(content or b"")))
            self.end_headers()
            if self.command == "GET":
                self.wfile.write(content or b"")

        do_HEAD = do_GET  # uv asks first whether it may read a part of a file

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Page)
    Thread(target=server.serve_forever, daemon=True).start()
    now = datetime.now(UTC)
    times = {version: f"{now - age:%Y-%m-%dT%H:%M:%SZ}" for version, age in AGES.items()}
    yield f"http://127.0.0.1:{server.server_port}", pages, times
    server.shutdown()
    server.server_close()


def test_only_the_index_on_this_machine_is_asked_without_the_proxy(monkeypatch, request, tmp_path):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:3128")
    assert run(tmp_path, "printenv", "HTTPS_PROXY").stdout == "http://proxy.example:3128\n"
    request.getfixturevalue("index")
    assert run(tmp_path, "printenv", "HTTPS_PROXY").returncode == 1


def wheel(version: str) -> bytes:
    """An empty Python package."""
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as file:
        file.writestr(
            f"waits-{version}.dist-info/METADATA", f"Metadata-Version: 2.1\nName: waits\nVersion: {version}\n"
        )
    return data.getvalue()


def test_uv_waits_a_week(index, tmp_path):
    address, pages, times = index
    files = []
    for version, time in times.items():
        name, content = f"waits-{version}-py3-none-any.whl", wheel(version)
        pages[f"/files/{name}"] = ("application/zip", content)
        digest = {"sha256": hashlib.sha256(content).hexdigest()}
        files.append({"filename": name, "url": f"{address}/files/{name}", "hashes": digest, "upload-time": time})
    page = {"meta": {"api-version": "1.1"}, "name": "waits", "files": files, "versions": list(times)}
    pages["/simple/waits/"] = ("application/vnd.pypi.simple.v1+json", json.dumps(page).encode())

    (ours,) = re.findall(r"^\[tool\.uv\]\n(?:[^\[\n].*\n)+", (ROOT / "pyproject.toml").read_text(), re.MULTILINE)
    project = '[project]\nname = "scratch"\nversion = "0"\nrequires-python = ">=3.14"\ndependencies = ["waits{}"]\n\n'
    lock = ("uv", "lock", "--default-index", f"{address}/simple")

    (tmp_path / "pyproject.toml").write_text(project.format("") + ours)
    assert run(tmp_path, *lock).returncode == 0
    assert 'name = "waits"\nversion = "1.0.0"' in (tmp_path / "uv.lock").read_text()

    (tmp_path / "pyproject.toml").write_text(project.format("==2.0.0") + ours)
    assert run(tmp_path, *lock).returncode != 0

    # What docs/dependencies.md says for a fix that cannot wait.
    (tmp_path / "pyproject.toml").write_text(project.format("") + ours + "exclude-newer-package = { waits = false }\n")
    assert run(tmp_path, *lock, "--upgrade-package", "waits").returncode == 0
    assert 'name = "waits"\nversion = "2.0.0"' in (tmp_path / "uv.lock").read_text()


def archive(files: dict[str, str]) -> bytes:
    """A .tar.gz with these files."""
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as file:
        for name, content in files.items():
            about = tarfile.TarInfo(name)
            about.size = len(content.encode())
            file.addfile(about, io.BytesIO(content.encode()))
    return data.getvalue()


@pytest.fixture
def npm(index, tmp_path):
    """Runs npm in a project that takes `waits` from the index on this machine, under the settings of the home page."""
    if not NPMRC.exists():
        pytest.skip("this copy of the repository has no home page, so nothing for npm")
    address, pages, times = index
    versions = {}
    for version in times:
        content = archive({"package/package.json": json.dumps({"name": "waits", "version": version})})
        pages[f"/waits-{version}.tgz"] = ("application/octet-stream", content)
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(content).digest()).decode()
        place = {"tarball": f"{address}/waits-{version}.tgz", "integrity": integrity}
        versions[version] = {"name": "waits", "version": version, "dist": place}
    page = {"name": "waits", "dist-tags": {"latest": "2.0.0"}, "versions": versions, "time": times}
    pages["/waits"] = ("application/json", json.dumps(page).encode())
    (tmp_path / ".npmrc").write_text(NPMRC.read_text() + f"registry={address}\n")
    (tmp_path / "package.json").write_text('{"name": "scratch"}')

    def run_npm(*command: str, cache: str = "cache") -> subprocess.CompletedProcess:
        once = "--fetch-retries=0"  # or a file that is refused is asked for again, for two minutes
        return run(tmp_path, "npm", *command, "--no-audit", "--no-fund", once, f"--cache={tmp_path / cache}")

    return run_npm


def test_npm_waits_a_week(index, npm, tmp_path):
    lock = tmp_path / "package-lock.json"

    def chosen() -> str:
        return json.loads(lock.read_text())["packages"]["node_modules/waits"]["version"]

    assert npm("install", "waits").returncode == 0
    assert chosen() == "1.0.0"
    assert npm("install", "waits@2.0.0").returncode != 0
    assert chosen() == "1.0.0"
    assert ages.young(ages.packages(lock, index[0]), datetime.now(UTC)) == {}
    # What docs/dependencies.md says for a fix that cannot wait. The lock file does not show it, deploy/ages.py does.
    assert npm("install", "--min-release-age=0", "waits@2.0.0").returncode == 0
    assert chosen() == "2.0.0"
    assert list(ages.young(ages.packages(lock, index[0]), datetime.now(UTC))) == ["waits 2.0.0"]


def test_npm_refuses_another_file(index, npm):
    assert npm("install", "--package-lock-only", "waits").returncode == 0
    kind, locked = index[1]["/waits-1.0.0.tgz"]
    index[1]["/waits-1.0.0.tgz"] = (kind, archive({"package/package.json": '{"name": "waits", "version": "1.0.1"}'}))
    refused = npm("ci", cache="first")
    assert refused.returncode != 0
    assert "EINTEGRITY" in refused.stderr
    index[1]["/waits-1.0.0.tgz"] = (kind, locked)
    assert npm("ci", cache="second").returncode == 0  # so nothing but the hash stood in the way


@pytest.fixture
def cargo(index, tmp_path):
    """Runs cargo in a project that asks for a version of `waits` from the index on this machine, under our settings."""
    address, pages, times = index
    lines = []
    for version, time in times.items():
        about = f'[package]\nname = "waits"\nversion = "{version}"\nedition = "2024"\n'
        content = archive({f"waits-{version}/Cargo.toml": about, f"waits-{version}/src/lib.rs": ""})
        pages[f"/crates/waits/{version}/download"] = ("application/gzip", content)
        entry = {"name": "waits", "vers": version, "deps": [], "features": {}, "yanked": False, "pubtime": time}
        lines.append(entry | {"cksum": hashlib.sha256(content).hexdigest()})
    pages["/index/config.json"] = ("application/json", json.dumps({"dl": f"{address}/crates"}).encode())
    pages["/index/wa/it/waits"] = ("text/plain", "\n".join(map(json.dumps, lines)).encode())

    here = f'\n[source.crates-io]\nreplace-with = "here"\n\n[source.here]\nregistry = "sparse+{address}/index/"\n'
    (tmp_path / ".cargo").mkdir()
    (tmp_path / ".cargo" / "config.toml").write_text((ROOT / ".cargo" / "config.toml").read_text() + here)
    (tmp_path / "rust-toolchain.toml").write_bytes((ROOT / "rust-toolchain.toml").read_bytes())
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").touch()
    project = '[package]\nname = "scratch"\nversion = "0.0.0"\nedition = "2024"\n\n[dependencies]\nwaits = "{}"\n'

    def run_cargo(wish: str, *command: str, **settings: str) -> subprocess.CompletedProcess:
        (tmp_path / "Cargo.toml").write_text(project.format(wish))
        return run(tmp_path, "cargo", *command, CARGO_HOME=str(tmp_path / "home"), **settings)

    return run_cargo


def test_cargo_waits_a_week(index, cargo, tmp_path):
    lock = tmp_path / "Cargo.lock"
    assert cargo("*", "generate-lockfile").returncode == 0
    assert 'name = "waits"\nversion = "1.0.0"' in lock.read_text()
    assert cargo("=2.0.0", "generate-lockfile").returncode != 0
    assert ages.young(ages.crates(lock, f"{index[0]}/index"), datetime.now(UTC)) == {}

    # What docs/dependencies.md says for a fix that cannot wait. The lock file does not show it, deploy/ages.py does.
    allow = {"CARGO_RESOLVER_INCOMPATIBLE_PUBLISH_AGE": "allow"}
    assert cargo("*", "update", "--package", "waits", "--precise", "2.0.0", **allow).returncode == 0
    assert 'name = "waits"\nversion = "2.0.0"' in lock.read_text()
    assert list(ages.young(ages.crates(lock, f"{index[0]}/index"), datetime.now(UTC))) == ["waits 2.0.0"]


def test_mise_refuses_another_file(index, tmp_path):
    """One program of the checks, under our settings. mise.lock names the place and the hash of each file."""
    address, pages, _ = index
    settings, tools = (ROOT / "mise.toml").read_text().split("[tools]\n")
    (wish,) = re.findall(r"^shfmt = .*\n", tools, re.MULTILINE)  # a single small file
    (tmp_path / "mise.toml").write_text(f"{settings}[tools]\n{wish}")
    ours = (ROOT / "mise.lock").read_text()
    (entry,) = re.findall(r"^\[\[tools\.shfmt\]\]\n(?:(?!\[\[).*\n)*", ours, re.MULTILINE)
    content = b"#!/bin/sh\n"  # stands for the program: mise stores it and does not run it

    def here(found: re.Match) -> str:
        pages[f"/{found[1]}"] = ("application/octet-stream", content)
        return f'url = "{address}/{found[1]}"'

    # mise takes a file from the place in the lock file only if it has the name that the release gives it.
    entry = re.sub(r"^url_api = .*\n", "", entry, flags=re.MULTILINE)
    entry = re.sub(r'^url = ".*/(.+)"$', here, entry, flags=re.MULTILINE)
    folders = {f"MISE_{kind}_DIR": str(tmp_path / kind.lower()) for kind in ("DATA", "CACHE", "STATE", "CONFIG")}

    def install(file: bytes) -> subprocess.CompletedProcess:
        digest = hashlib.sha256(file).hexdigest()
        locked = re.sub(r'(?<=^checksum = "sha256:)\w+', digest, entry, flags=re.MULTILINE)
        (tmp_path / "mise.lock").write_text(ours[: ours.index("[[")] + locked)
        return run(tmp_path, "mise", "install", **folders, MISE_TRUSTED_CONFIG_PATHS=str(tmp_path))

    refused = install(b"another file")
    assert refused.returncode != 0
    assert "Checksum mismatch" in refused.stderr
    assert install(content).returncode == 0  # so nothing but the hash stood in the way


def test_a_version_without_a_date_counts_as_young():
    """A registry may leave the date out. Then nothing shows that the version has waited."""
    assert ages.young({"waits 1.0.0": None}, datetime.now(UTC)) == {"waits 1.0.0": "the registry gives no date"}


def test_cargo_refuses_another_file(index, cargo):
    assert cargo("*", "generate-lockfile").returncode == 0
    kind, locked = index[1]["/crates/waits/1.0.0/download"]
    index[1]["/crates/waits/1.0.0/download"] = (kind, archive({"waits-1.0.0/src/lib.rs": "pub fn more() {}"}))
    refused = cargo("*", "fetch", "--locked")
    assert refused.returncode != 0
    assert "failed to verify the checksum of `waits v1.0.0" in refused.stderr
    index[1]["/crates/waits/1.0.0/download"] = (kind, locked)
    assert cargo("*", "fetch", "--locked").returncode == 0  # so nothing but the hash stood in the way
