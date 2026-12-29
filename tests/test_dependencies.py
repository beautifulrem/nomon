"""docs/dependencies.md has a line for everything that we chose to depend on, and none for what is gone (SEC-04).

Every program is one exact version, the tools of the checks with a hash, a container image has the hash of its content,
no Python package in the lock file is younger than a week, and the licences fit the rule for codecs (SEC-09).
deploy/test_locks.py shows that the tools keep to the lock files.
"""

import json
import re
import subprocess
import tomllib
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

from deploy.ages import young
from spec.params import names
from tests.test_links import ROOT, SKIP

MACHINES = ("linux-x64", "linux-arm64", "macos-arm64")
ROW = re.compile(r"^\| ([\w./-]+) \| ([^|\s][^|]*) \|(?: [^|\s][^|]*\|){2}$", re.MULTILINE)
LISTS = ("pyproject.toml", "mise.toml", "package.json", "Cargo.toml", "fetch.sh", ".github/workflows/*.yml")
# What a module of ours may link beside the licences of `list.licences`. The exception of LLVM only allows more than
# Apache-2.0 does, and CC0-1.0 gives up every right, so neither asks for anything that our own licence does not give.
ALSO_LINKED = {"Apache-2.0 WITH LLVM-exception", "CC0-1.0"}
IMAGES = {  # {kind of file: how a line of it asks for a container image; the group is where the name of it stands}
    r"(^|/)(Docker|Container)file[^/]*$": r"(?i)^\s*FROM\s+(?:--\S+\s+)*(?!scratch\b)(\S+)",
    r"\.ya?ml$": r"(?:^\s*-?\s*(?:image|container):\s*|docker://)(\S+)",
    r"\.container$": r"(?i)^\s*Image\s*=\s*(\S+)",
    # A command has options before the name, so its place is all of the command, up to the next one of the line.
    r"\.(sh|service|ya?ml)$|(^|/)Makefile$": r"\b(?:docker|podman)\s+(?:run|pull|create)\b([^;&|]*)",
    # Nothing but the registry in front tells the name of an image from any other text. One with a hash is not matched.
    r"\.py$": r"""["']((?:docker|ghcr|quay)\.io/[^"'@\s]+)["']""",
}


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
        lists.append(data.get("build-system", {}).get("requires", []))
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


def test_every_program_is_one_version_and_the_tools_have_a_hash():
    """Python has its hash inside uv and Rust in the list of its release, so the repository holds none for these two."""
    tools = tomllib.loads((ROOT / "mise.toml").read_text())["tools"]
    rust = tomllib.loads((ROOT / "rust-toolchain.toml").read_text())["toolchain"]["channel"]
    pins = tools | {"python": (ROOT / ".python-version").read_text().strip(), "rust": rust}
    assert {name: pin for name, pin in pins.items() if not re.fullmatch(r"\d+\.\d+\.\d+", pin)} == {}
    # An installer that does not read .python-version has only this line to stop it on an older Python.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert project["requires-python"] == f">={pins['python']}"

    locked = tomllib.loads((ROOT / "mise.lock").read_text())["tools"]
    hashes = {
        name: [entry.get(f"platforms.{machine}", {}).get("checksum") for machine in MACHINES]
        for name in tools
        for entry in locked[name]
    }
    assert {name: found for name, found in hashes.items() if not all(found)} == {}
    assert {name: locked[name][0]["version"] for name in tools} == tools

    # mise brings these tools. The workflow installs it: one version, and for each machine the hash of the program.
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert re.search(r"^ +version: \d+\.\d+\.\d+\n +sha256: \$\{\{ matrix\.mise \}\}$", workflow, re.MULTILINE)
    assert len(re.findall(r'^ +- \{ machine: [\w.-]+, mise: "[0-9a-f]{64}" \}$', workflow, re.MULTILINE)) == len(
        MACHINES
    )


def loose_images(name: str, text: str) -> list[str]:
    """Lines of a file that ask for a container image without the hash of its content."""
    asks = [how for kind, how in IMAGES.items() if re.search(kind, name)]
    pinned = re.compile(r"@sha256:[0-9a-f]{64}\b")
    return [
        line.strip()
        for line in text.splitlines()
        # Without its comment: a hash there pins nothing.
        if any(not pinned.search(place) for how in asks for place in re.findall(how, re.sub(r"(^|\s)#.*", "", line)))
    ]


def test_every_image_is_pinned_by_the_hash_of_its_content():
    """A tag can be moved to another image. The one image that we use is in tests/localnet/localnet.py."""
    listing = ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]  # as deploy/check.sh lists them
    files = subprocess.run(listing, cwd=ROOT, check=True, capture_output=True, text=True).stdout.split("\0")
    files = [name for name in files if any(re.search(kind, name) for kind in IMAGES) and (ROOT / name).exists()]
    assert {name: found for name in files if (found := loose_images(name, (ROOT / name).read_text()))} == {}

    pinned = "debian@sha256:" + 64 * "0"
    assert loose_images("deploy/Dockerfile", f"FROM {pinned}\nFROM scratch\nRUN make") == []
    assert loose_images("deploy/Dockerfile", "FROM debian:13 AS build") == ["FROM debian:13 AS build"]
    assert loose_images("deploy/compose.yaml", f"  db:\n    image: postgres:18\n  cache:\n    image: {pinned}") == [
        "image: postgres:18"
    ]
    assert loose_images(".github/workflows/ci.yml", "    container: ubuntu:24.04\n      - uses: docker://alpine:3") == [
        "container: ubuntu:24.04",
        "- uses: docker://alpine:3",
    ]
    assert loose_images("deploy/install.sh", f"podman run {pinned}\ndocker pull debian:13") == ["docker pull debian:13"]
    # The hash has to stand in the name of the image that is asked for, not somewhere on its line.
    for name, line in {
        "deploy/Dockerfile": "from debian:13",
        "deploy/compose.yaml": f"image: postgres:18 # was {pinned}",
        "deploy/install.sh": f"docker pull {pinned} && docker run --rm alpine:3",
        "deploy/nomon.container": "Image=docker.io/library/debian:13",
    }.items():
        assert loose_images(name, line) == [line]
    assert loose_images("deploy/install.sh", f"docker run --rm -v data:/data {pinned} make") == []
    assert loose_images("deploy/nomon.container", f"Image=docker.io/library/{pinned}") == []
    registry = "docker.io"  # apart from the name, because this file is read as well
    for line in f'IMAGE = "{registry}/library/debian:13"', f"docker('run', '{registry}/library/debian')":
        assert loose_images("tests/chain.py", line) == [line]
    assert loose_images("tests/chain.py", f'IMAGE = "{registry}/library/{pinned}"') == []
    assert loose_images("docs/formats.md", "docker run debian:13") == []  # a page installs nothing


def uploaded(packages: list[dict]) -> dict[str, str | None]:
    """{"name version": when its last file was uploaded} for what uv.lock takes from an index.

    None if one of its files has no date: nothing shows that it has waited.
    """
    found = {}
    for package in packages:
        if "registry" in package["source"]:
            files = [*([package["sdist"]] if "sdist" in package else []), *package.get("wheels", [])]
            times = [file.get("upload-time") for file in files]
            last = max(times, key=datetime.fromisoformat) if all(times) else None
            found[f"{package['name']} {package['version']}"] = last
    return found


def test_no_python_package_in_the_lock_file_is_younger_than_a_week():
    """uv waits when it chooses a version. This also sees a version that came into the lock file another way.

    The rule itself is the one of deploy/ages.py, which reads the lock files that have no dates.
    """
    wait = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["uv"]
    assert wait["exclude-newer"] == "7 days"
    packages = tomllib.loads((ROOT / "uv.lock").read_text())["package"]
    # One that closes a hole may come sooner, and is then named in pyproject.toml.
    fixes = wait.get("exclude-newer-package", {})
    assert young(uploaded([package for package in packages if package["name"] not in fixes]), datetime.now(UTC)) == {}

    index = {"registry": "https://pypi.org/simple"}
    before, after = {"upload-time": "2026-12-01T00:00:00Z"}, {"upload-time": "2026-12-03T00:00:00Z"}
    examples = [
        {"name": "waited", "version": "1", "source": index, "sdist": before, "wheels": [before, before]},
        {"name": "came-later", "version": "2", "source": index, "sdist": before, "wheels": [before, after]},
        {"name": "has-no-date", "version": "3", "source": index, "wheels": [before, {"url": "a.whl"}]},
        {"name": "ours", "source": {"virtual": "."}},
    ]
    assert young(uploaded(examples), datetime(2026, 12, 9, tzinfo=UTC)) == {
        "came-later 2": "a week old on 2026-12-10 00:00 UTC",
        "has-no-date 3": "the registry gives no date",
    }


def test_the_programs_of_the_checks_wait_a_week_too():
    """Only read: mise asks GitHub and other hosts for its releases, and no server of a test can play them all."""
    assert tomllib.loads((ROOT / "mise.toml").read_text())["settings"]["minimum_release_age"] == "7d"


def test_our_licence_and_those_of_the_first_codecs_are_on_the_list():
    """A codec may carry only a licence of `list.licences`. Ours does, and every part that our first codecs link fits."""
    allowed = set(names("licences"))
    assert tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["license"] == "Apache-2.0"
    assert "Apache-2.0" in allowed
    assert (ROOT / "LICENSE").read_text().split()[:4] == ["Apache", "License", "Version", "2.0,"]

    linked = listed().get("codecs", {}) | listed().get("native codec (planned)", {})
    assert set(linked) >= {"xz", "brotli"}
    # "and" joins the parts, which all have to fit; "or" means that we may choose.
    unfit = {
        (name, part)
        for name, licence in linked.items()
        for part in licence.split(" and ")
        if not (allowed | ALSO_LINKED) & set(part.split(" or "))
    }
    assert unfit == set()


def test_known_holes_are_looked_for_every_six_hours():
    """SEC-05: a critical fix has 24 hours from the day on which the hole is known, so the look may not eat them up."""
    workflow = (ROOT / ".github/workflows/advisories.yml").read_text()
    (hours,) = re.findall(r'- cron: "\d+ \*/(\d+) \* \* \*"', workflow)
    assert int(hours) <= 6
    assert "run: deploy/check.sh dependencies" in workflow
