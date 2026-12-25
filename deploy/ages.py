"""List what in the lock files of cargo and npm came out less than a week ago (SEC-04).

    uv run deploy/ages.py

cargo and npm wait a week when they choose a version, and deploy/test_locks.py tries that out. But their lock files have
no dates, so nothing in the repository tells how old a version is that came in another way: by hand, by a tool without
our settings, or as a fix that could not wait. This asks crates.io and the registry of npm for every version in every
Cargo.lock and package-lock.json that Git knows, one request at a time.
Exit code: 0 all are a week old, 1 at least one is not.
"""

import json
import subprocess
import sys
import time
import tomllib
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
WAIT = timedelta(days=7)  # as .cargo/config.toml, website/.npmrc and pyproject.toml say


def ask(address: str, tries: int = 4) -> bytes:
    """What a host answers. A connection through a proxy breaks now and then, so it is tried four times."""
    try:
        # A new opener each time: `urlopen` would keep the proxy that it found at its first call.
        with urllib.request.build_opener().open(address, timeout=30) as reply:
            return reply.read()
    except OSError:
        if tries == 1:
            raise
        time.sleep(2)
        return ask(address, tries - 1)


def crates(lock: Path, index: str = "https://index.crates.io") -> dict[str, str | None]:
    """{"name version": when it came out} for what a Cargo.lock takes from a registry."""
    found = {}
    for package in tomllib.loads(lock.read_text())["package"]:
        if package.get("source", "").startswith("registry+"):
            name = package["name"].lower()
            folder = {1: "1", 2: "2", 3: f"3/{name[0]}"}.get(len(name), f"{name[:2]}/{name[2:4]}")
            lines = [json.loads(line) for line in ask(f"{index}/{folder}/{name}").decode().splitlines()]
            (line,) = [line for line in lines if line["vers"] == package["version"]]
            found[f"{package['name']} {package['version']}"] = line.get("pubtime")
    return found


def packages(lock: Path, registry: str = "https://registry.npmjs.org") -> dict[str, str | None]:
    """The same for what a package-lock.json takes from a registry."""
    found = {}
    for place, package in json.loads(lock.read_text())["packages"].items():
        if "resolved" in package:
            name = package.get("name", place.rpartition("node_modules/")[2])
            times = json.loads(ask(f"{registry}/{quote(name, safe='@')}"))["time"]
            found[f"{name} {package['version']}"] = times.get(package["version"])
    return found


def young(times: dict[str, str | None], now: datetime) -> dict[str, str]:
    """{"name version": when it is a week old} for what is not at the moment `now`.

    A version without a date counts as young. tests/test_dependencies.py judges uv.lock by the same rule.
    """
    late = {}
    for name, came_out in sorted(times.items()):
        old = datetime.fromisoformat(came_out) + WAIT if came_out else None
        if old is None or old > now:
            late[name] = f"a week old on {old:%Y-%m-%d %H:%M} UTC" if old else "the registry gives no date"
    return late


def main() -> None:
    listing = ["git", "-C", str(ROOT), "ls-files", "-z", "--", "*Cargo.lock", "*package-lock.json"]
    refused = False
    for name in filter(None, subprocess.run(listing, check=True, capture_output=True, text=True).stdout.split("\0")):
        times = crates(ROOT / name) if name.endswith("Cargo.lock") else packages(ROOT / name)
        late = young(times, datetime.now(UTC))
        print(f"{name}: {len(times)} versions, {len(late)} of them not a week old")
        for version, when in late.items():
            print(f"  {version}: {when}")
        refused |= bool(late)
    sys.exit(int(refused))


if __name__ == "__main__":
    main()
