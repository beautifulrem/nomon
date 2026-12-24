"""docs/dependencies.md has a line for everything that we chose to depend on, and none for what is gone (SEC-04).

Every program is one exact version with a hash, nothing in a lock file is younger than a week, and the licences fit
the rule for codecs (SEC-09). deploy/test_locks.py shows that the tools keep to the lock files.
"""

import json
import re
import tomllib
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from spec.params import names
from tests.test_links import ROOT, SKIP

MACHINES = ("linux-x64", "linux-arm64", "macos-arm64")
ROW = re.compile(r"^\| ([\w./-]+) \| ([^|\s][^|]*) \|(?: [^|\s][^|]*\|){2}$", re.MULTILINE)
LISTS = ("pyproject.toml", "mise.toml", "package.json", "Cargo.toml", "fetch.sh", ".github/workflows/*.yml")


def chosen(page: Path) -> set[str]:
    """Names of the packages, programs, sources or actions that one of these files asks for."""
    text = page.read_text()
    if page.suffix == ".yml":
        return set(re.findall(r"uses: ([\w.-]+/[\w.-]+)", text))
    if page.suffix == ".sh":
        return set(re.findall(r"^([\w-]+)\)", text, re.MULTILINE))  # the cases that it can download
    data = json.loads(text) if page.suffix == ".json" else tomllib.loads(text)
    if page.name == "mise.toml":
        return {name.split("/")[-1] for name in data["tools"]}
    if page.name == "pyproject.toml":
        lists = [data["project"].get("dependencies", []), *data["dependency-groups"].values()]
        return {re.split(r"[^\w.-]", wish)[0] for wishes in lists for wish in wishes}
    tables = [data, data.get("workspace", {}), *data.get("target", {}).values()]
    found = [wishes for table in tables for kind, wishes in table.items() if kind.lower().endswith("dependencies")]
    return {name for wishes in found for name, wish in wishes.items() if "path" not in wish}


def listed() -> dict[str, dict[str, str]]:
    """{section of docs/dependencies.md: {name: licence}}."""
    sections = (ROOT / "docs" / "dependencies.md").read_text().split("\n## ")
    return {text.split("\n")[0]: dict(ROW.findall(text)[1:]) for text in sections}


def test_every_dependency_has_a_line():
    used = defaultdict(set)
    for page in [page for name in LISTS for page in ROOT.rglob(name)]:
        place = page.relative_to(ROOT).parts
        if not SKIP & set(place):
            used[place[0]] |= chosen(page)
    # A part that is not in this repository may have its section already.
    assert used == {place: set(listed().get(place, {})) for place in used}


def test_every_program_is_one_version_with_a_hash():
    tools = tomllib.loads((ROOT / "mise.toml").read_text())["tools"]
    rust = tomllib.loads((ROOT / "rust-toolchain.toml").read_text())["toolchain"]["channel"]
    pins = tools | {"python": (ROOT / ".python-version").read_text().strip(), "rust": rust}
    assert {name: pin for name, pin in pins.items() if not re.fullmatch(r"\d+\.\d+\.\d+", pin)} == {}

    locked = tomllib.loads((ROOT / "mise.lock").read_text())["tools"]
    hashes = {
        name: [entry.get(f"platforms.{machine}", {}).get("checksum") for machine in MACHINES]
        for name in tools
        for entry in locked[name]
    }
    assert {name: found for name, found in hashes.items() if not all(found)} == {}
    assert {name: locked[name][0]["version"] for name in tools} == tools


def test_no_python_package_in_the_lock_file_is_younger_than_a_week():
    """uv waits when it chooses a version. This also sees a version that came into the lock file another way."""
    wait = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]
    assert wait["exclude-newer"] == "7 days"
    youngest = (datetime.now(UTC) - timedelta(days=7)).isoformat()
    young = {
        package["name"]: file["upload-time"]
        for package in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
        for file in [package.get("sdist", {}), *package.get("wheels", [])]
        # One that closes a hole may come sooner, and is then named in pyproject.toml.
        if file.get("upload-time", "") > youngest and package["name"] not in wait.get("exclude-newer-package", {})
    }
    assert young == {}


def test_the_programs_of_the_checks_wait_a_week_too():
    """Only read: mise asks GitHub and other hosts for its releases, and no server of a test can play them all."""
    assert tomllib.loads((ROOT / "mise.toml").read_text())["settings"]["minimum_release_age"] == "7d"


def test_our_licence_and_those_of_the_first_codecs_are_on_the_list():
    """A codec may carry only a licence of `list.licences`. Our own code and what our first codecs link must fit too."""
    allowed = set(names("licences"))
    assert tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["license"] == "Apache-2.0"
    assert "Apache-2.0" in allowed
    assert (ROOT / "LICENSE").read_text().split()[:4] == ["Apache", "License", "Version", "2.0,"]

    linked = listed()["codecs"]
    assert set(linked) >= {"xz", "brotli"}
    # An exception of LLVM only allows more. "or" means that we may choose.
    fits = {
        name: allowed & set(licence.removesuffix(" WITH LLVM-exception").split(" or "))
        for name, licence in linked.items()
    }
    assert [name for name, found in fits.items() if not found] == []
