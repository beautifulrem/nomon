"""Compare an older version with this one before a release (TST-08).

    uv run --locked python deploy/compare_versions.py OLD ROUNDS [OLD_RUNNER NEW_RUNNER JOBS]

OLD is a commit or a tag. Its own code, in the environment of this one, answers the exported examples, 10,000 invented
histories and every stored round in ROUNDS (vectors/compare.py). JOBS is what `research/runner/fuel.py jobs` collected
from the hostile modules; both runners run each of them once.

Exit code 0: everything was compared, and nothing differs.
1: something differs without a change of the rules, or a version was compared with itself.
2: a part was not compared, whatever the others say. Its name is printed.
3: everything was compared, the version of the rules went up, and answers differ. Each is printed, and somebody has to
compare them with the proposal before the release: this program cannot tell a wanted difference from another one.

An operation that the older version had and this one lacks is a difference like one in an example. A stored round may
never differ, because a finished round keeps its rules, and a hostile job only with another version of the scoring.
"""

import json
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Iterable
from itertools import batched
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from vectors.cases import OPERATIONS, cases
from vectors.compare import batch, random_histories, stored
from vectors.make import raw

FUEL = ROOT / "research/runner/fuel.py"
# The number in [meta] of rules.toml that has to go up before a part may differ. A stored round never may.
EXPLAINED_BY = {"operations": "version", "examples": "version", "histories": "version", "hostile jobs": "scoring"}
# The older code gets nothing from this checkout, not even this program.
ANSWER = """
import json, sys
sys.path.insert(0, sys.argv[1])
import spec
from vectors.cases import OPERATIONS
from vectors.make import evaluate
assert spec.__path__[0].startswith(sys.argv[1]), spec.__path__
for line in sys.stdin:
    row = json.loads(line)
    operation = OPERATIONS.get(row["fn"])
    said = evaluate(operation, row["in"]) if operation else {"error": "the older version does not know this"}
    print(json.dumps({"id": row["id"]} | said))
"""
NAMES = """
import json, sys
sys.path.insert(0, sys.argv[1])
from vectors.cases import OPERATIONS
print(json.dumps(list(OPERATIONS)))
"""


def unpack(ref: str, folder: Path) -> None:
    """The files of a commit, without touching this checkout."""
    archive = folder / "old.tar"
    subprocess.run(["git", "-C", ROOT, "archive", "-o", archive, ref], check=True)
    subprocess.run(["tar", "-xf", archive, "-C", folder], check=True)
    archive.unlink()


def differences(old: Path, rows: Iterable[dict]) -> tuple[int, int]:
    """(how many differ, how many were compared). Prints each difference."""
    command = [sys.executable, "-I", "-c", ANSWER, str(old.resolve())]
    count = wrong = 0
    for group in batched(rows, 256):
        broken = [row for row in group if "problem" in row]
        ready = [row for row in group if "problem" not in row]
        for row in broken:
            print(raw(row))
        wrong += len(broken) + (batch(command, ready) if ready else 0)
        count += len(ready)
    return wrong, count


def dropped(old: Path) -> tuple[int, int]:
    """(how many operations of the older version are gone, how many it had). The examples come from this version."""
    command = [sys.executable, "-I", "-c", NAMES, str(old.resolve())]
    known = json.loads(subprocess.run(command, stdout=subprocess.PIPE, check=True).stdout)
    gone = sorted(set(known) - OPERATIONS.keys())
    for name in gone:
        print(raw({"id": name, "problem": "this version does not know this"}))
    return len(gone), len(known)


def changed(ref: str) -> bool:
    """Whether a tracked file of this checkout differs from that commit."""
    done = subprocess.run(["git", "-C", ROOT, "diff", "--quiet", ref, "--"], check=False)
    if done.returncode > 1:
        done.check_returncode()
    return done.returncode == 1


def meta(tree: Path) -> dict:
    return tomllib.loads((tree / "rules.toml").read_text())["meta"]


def hostile(old: str, new: str, jobs: str, folder: Path) -> tuple[int, int]:
    """(1 if a hostile job ends differently, uses other fuel or writes something else, how many jobs there are)."""
    files = [folder / "old.csv", folder / "new.csv"]
    for runner, file in zip((old, new), files, strict=True):
        with file.open("w") as out:
            subprocess.run([sys.executable, "-I", FUEL, "run", jobs, runner, "1"], stdout=out, check=True)
    said = subprocess.run([sys.executable, "-I", FUEL, "same", *files], check=False)
    return said.returncode, len(list(Path(jobs).glob("*/job")))


def main(ref: str, rounds: str, *runners: str) -> int:
    if not changed(ref) or (runners and Path(runners[0]).samefile(runners[1])):
        print("REFUSED: a version was compared with itself", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory() as name:
        old = Path(name).resolve() / "tree"
        old.mkdir()
        unpack(ref, old)
        before, now = meta(old), meta(ROOT)
        found = {
            "operations": dropped(old),
            "examples": differences(old, cases()),
            "histories": differences(old, random_histories()),
            "stored rounds": differences(old, stored(Path(rounds))),
            "hostile jobs": hostile(*runners, Path(name)) if runners else (0, 0),
        }
    for part, (wrong, count) in found.items():
        print(f"{part}: {count} compared, {wrong} differences", file=sys.stderr)
    if missing := ", ".join(part for part, (_, count) in found.items() if not count):
        print(f"REFUSED: not compared: {missing}", file=sys.stderr)
    explained = {part for part, number in EXPLAINED_BY.items() if before[number] != now[number]}
    if any(wrong for part, (wrong, _) in found.items() if part not in explained):
        print("REFUSED: the versions differ without a change of the rules", file=sys.stderr)
        return 1
    if any(wrong for wrong, _ in found.values()):
        print("The rules changed. Compare each difference with the proposal", file=sys.stderr)
    if missing:
        return 2
    return 3 if any(wrong for wrong, _ in found.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
