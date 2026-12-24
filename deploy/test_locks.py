"""What the lock files promise holds (SEC-04): an install refuses another hash, and no tool takes a young version.

For the second, a server on this machine plays the package index of each tool. It offers a package `waits` in two
versions: 1.0.0 came out an hour more than seven days ago, 2.0.0 an hour less. The tools read our own settings.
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

from tests.test_links import ROOT

AGES = {"1.0.0": timedelta(days=7, hours=1), "2.0.0": timedelta(days=7, hours=-1)}
NPMRC = ROOT / "website" / ".npmrc"


def run(folder: Path, *command: str, **settings: str) -> subprocess.CompletedProcess:
    """Run a tool in a folder, without the proxy that would keep it from reaching this machine."""
    env = {name: value for name, value in os.environ.items() if "proxy" not in name.lower()} | settings
    return subprocess.run(command, check=False, cwd=folder, env=env, capture_output=True, text=True)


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
def index():
    """An index on this machine: its address, {path: (type, content)}, and {version of `waits`: when it came out}."""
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


def package(version: str) -> bytes:
    """An empty JavaScript package."""
    data, content = io.BytesIO(), json.dumps({"name": "waits", "version": version}).encode()
    with tarfile.open(fileobj=data, mode="w:gz") as file:
        about = tarfile.TarInfo("package/package.json")
        about.size = len(content)
        file.addfile(about, io.BytesIO(content))
    return data.getvalue()


@pytest.mark.skipif(not NPMRC.exists(), reason="this copy of the repository has no home page, so nothing for npm")
def test_npm_waits_a_week(index, tmp_path):
    address, pages, times = index
    versions = {}
    for version in times:
        content = package(version)
        pages[f"/waits-{version}.tgz"] = ("application/octet-stream", content)
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(content).digest()).decode()
        place = {"tarball": f"{address}/waits-{version}.tgz", "integrity": integrity}
        versions[version] = {"name": "waits", "version": version, "dist": place}
    page = {"name": "waits", "dist-tags": {"latest": "2.0.0"}, "versions": versions, "time": times}
    pages["/waits"] = ("application/json", json.dumps(page).encode())

    (tmp_path / ".npmrc").write_text(NPMRC.read_text() + f"registry={address}\n")
    (tmp_path / "package.json").write_text('{"name": "scratch"}')
    install = ("npm", "install", "--no-audit", "--no-fund", f"--cache={tmp_path / 'cache'}")

    def chosen() -> str:
        return json.loads((tmp_path / "package-lock.json").read_text())["packages"]["node_modules/waits"]["version"]

    assert run(tmp_path, *install, "waits").returncode == 0
    assert chosen() == "1.0.0"
    assert run(tmp_path, *install, "waits@2.0.0").returncode != 0
    assert chosen() == "1.0.0"
    # What docs/dependencies.md says for a fix that cannot wait.
    assert run(tmp_path, *install, "--min-release-age=0", "waits@2.0.0").returncode == 0
    assert chosen() == "2.0.0"


def test_cargo_waits_a_week(index, tmp_path):
    address, pages, times = index
    # A lock file needs no file of the package, so the hash of one is never compared.
    entry = {"name": "waits", "deps": [], "cksum": "0" * 64, "features": {}, "yanked": False}
    lines = [entry | {"vers": version, "pubtime": time} for version, time in times.items()]
    pages["/index/config.json"] = ("application/json", json.dumps({"dl": f"{address}/crates"}).encode())
    pages["/index/wa/it/waits"] = ("text/plain", "\n".join(map(json.dumps, lines)).encode())

    here = f'\n[source.crates-io]\nreplace-with = "here"\n\n[source.here]\nregistry = "sparse+{address}/index/"\n'
    (tmp_path / ".cargo").mkdir()
    (tmp_path / ".cargo" / "config.toml").write_text((ROOT / ".cargo" / "config.toml").read_text() + here)
    (tmp_path / "rust-toolchain.toml").write_bytes((ROOT / "rust-toolchain.toml").read_bytes())
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "lib.rs").touch()
    project = '[package]\nname = "scratch"\nversion = "0.0.0"\nedition = "2024"\n\n[dependencies]\nwaits = "{}"\n'
    home = {"CARGO_HOME": str(tmp_path / "home")}

    (tmp_path / "Cargo.toml").write_text(project.format("*"))
    assert run(tmp_path, "cargo", "generate-lockfile", **home).returncode == 0
    assert 'name = "waits"\nversion = "1.0.0"' in (tmp_path / "Cargo.lock").read_text()

    (tmp_path / "Cargo.toml").write_text(project.format("=2.0.0"))
    assert run(tmp_path, "cargo", "generate-lockfile", **home).returncode != 0

    # What docs/dependencies.md says for a fix that cannot wait.
    (tmp_path / "Cargo.toml").write_text(project.format("*"))
    allow = home | {"CARGO_RESOLVER_INCOMPATIBLE_PUBLISH_AGE": "allow"}
    assert run(tmp_path, "cargo", "update", "--package", "waits", "--precise", "2.0.0", **allow).returncode == 0
    assert 'name = "waits"\nversion = "2.0.0"' in (tmp_path / "Cargo.lock").read_text()
