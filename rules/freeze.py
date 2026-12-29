"""Freeze the active rules.toml as rules/<version>.toml and record its hash and the hash of spec/.

    uv run rules/freeze.py

Any edit to rules.toml or spec/ without updating `[meta] version` and running this command fails the test suite.
Older frozen files rules/<version>.toml are kept unchanged so earlier entries keep the rules of their cutoff.
"""

import hashlib
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rules.changes import problems
from spec.formats import decode, encode, fits, rules_hash, spec_hash
from spec.params import meta

COMMAND = "uv run rules/freeze.py"
LIMIT = 65_536
ENTRY_KEYS = {"from_round", "fuel", "rules", "scoring", "spec"}
META_KEYS = {"from_round", "scoring", "version"}


def _unexpected_spec_files(spec_dir: Path) -> list[str]:
    bad = []
    for path in sorted(spec_dir.rglob("*")):
        if not path.is_file():
            continue
        in_cache = "__pycache__" in path.parts
        if (in_cache and path.suffix != ".pyc") or (not in_cache and path.suffix != ".py"):
            bad.append(path.relative_to(spec_dir).as_posix())
    return bad


def _fuel_hash(root: Path) -> str:
    return hashlib.sha256((root / "runner/fuel.json").read_bytes()).hexdigest()


def _refuse_change(rules_dir: Path, k: int, new: Path, prev: dict, entry: dict) -> None:
    if found := problems(rules_dir / f"{k - 1}.toml", new, prev, entry):
        raise ValueError(f"version {k} needs new code first: {'; '.join(found)}")


def _verify_archived_entry(rules_dir: Path, k: int, entry: dict, prev: dict | None) -> None:
    archived = rules_dir / f"{k}.toml"
    if not archived.exists():
        raise ValueError(f"missing frozen rules/{k}.toml")
    if (
        not isinstance(entry, dict)
        or set(entry) != ENTRY_KEYS
        or not (fits("hash", entry["spec"]) and fits("hash", entry["fuel"]))
    ):
        raise ValueError(f"corrupt frozen entry for version {k}")
    expected_meta = {"from_round": entry["from_round"], "scoring": entry["scoring"], "version": k}
    if meta(archived) != expected_meta or rules_hash(archived) != entry["rules"]:
        raise ValueError(f"frozen rules/{k}.toml does not match its recorded metadata or hash")
    if prev is not None and (entry["from_round"] < prev["from_round"] or entry["scoring"] < prev["scoring"]):
        raise ValueError(f"from_round or scoring moved backwards at version {k}")
    if prev is not None:
        _refuse_change(rules_dir, k, archived, prev, entry)


def freeze(root: Path = ROOT) -> dict:
    """Write `rules/<version>.toml` and `rules/frozen.json` for the current `[meta]` version of `rules.toml`."""
    if stray := _unexpected_spec_files(root / "spec"):
        raise ValueError(f"unexpected files in spec/: {stray}")
    rules_file = root / "rules.toml"
    rules_dir = root / "rules"
    rules_dir.mkdir(exist_ok=True)
    info = meta(rules_file)
    if set(info) != META_KEYS or info["version"] < 1 or info["scoring"] < 1 or info["from_round"] < 0:
        raise ValueError("invalid [meta] numbers in rules.toml")
    ver, from_round, scoring = info["version"], info["from_round"], info["scoring"]

    frozen_path = rules_dir / "frozen.json"
    versions: dict[str, dict] = {}
    if frozen_path.exists():
        previous = decode(frozen_path.read_bytes(), LIMIT)
        prev_ver = previous["version"]
        if ver < prev_ver:
            raise ValueError(f"[meta] version {ver} is lower than frozen version {prev_ver}")
        if ver > prev_ver + 1:
            raise ValueError(f"[meta] version {ver} skips version {prev_ver + 1}")
        versions = dict(previous["versions"])
        if set(versions) != {str(k) for k in range(1, prev_ver + 1)}:
            raise ValueError("corrupt version table in rules/frozen.json")

    expected_files = {f"{k}.toml" for k in range(1, ver + 1)}
    if not {p.name for p in rules_dir.glob("*.toml")} <= expected_files:
        raise ValueError("unrecorded rules/*.toml file present in rules/")

    for k in range(1, ver):
        if str(k) not in versions:
            raise ValueError(f"missing frozen rules/{k}.toml")
        _verify_archived_entry(rules_dir, k, versions[str(k)], versions[str(k - 1)] if k > 1 else None)

    r_hash = rules_hash(rules_file)
    s_hash = spec_hash(root / "spec")
    current = {"from_round": from_round, "fuel": _fuel_hash(root), "rules": r_hash, "scoring": scoring, "spec": s_hash}
    target_copy = rules_dir / f"{ver}.toml"
    if ver > 1:
        prev = versions[str(ver - 1)]
        if from_round < prev["from_round"] or scoring < prev["scoring"]:
            raise ValueError("from_round or scoring moved backwards")
        if str(ver) in versions and (
            versions[str(ver)] != current
            or not target_copy.exists()
            or target_copy.read_bytes() != rules_file.read_bytes()
        ):
            raise ValueError(f"version {ver} is already frozen; raise [meta] version to {ver + 1}")
        _refuse_change(rules_dir, ver, rules_file, prev, current)

    target_copy.write_bytes(rules_file.read_bytes())
    versions[str(ver)] = current
    record = {"rules": r_hash, "scoring": scoring, "spec": s_hash, "v": 1, "version": ver, "versions": versions}
    frozen_path.write_bytes(encode(record))
    return record


def check_frozen(root: Path = ROOT) -> None:
    """Assert that `rules.toml`, `rules/<version>.toml`, `spec/` and `rules/frozen.json` agree."""
    rules_file = root / "rules.toml"
    rules_dir = root / "rules"
    frozen_path = rules_dir / "frozen.json"
    hint = f"raise [meta] version in rules.toml (or re-freeze before round 0) and run `{COMMAND}`"
    assert not (stray := _unexpected_spec_files(root / "spec")), f"unexpected files in spec/: {stray}"
    assert frozen_path.exists(), f"missing rules/frozen.json; {hint}"
    frozen = decode(frozen_path.read_bytes(), LIMIT)
    info = meta(rules_file)
    ver = info["version"]
    assert set(info) == META_KEYS and ver >= 1 and info["scoring"] >= 1 and info["from_round"] >= 0, "invalid [meta]"
    assert ver == frozen["version"] and info["scoring"] == frozen["scoring"], f"[meta] version mismatch; {hint}"

    expected_versions = {str(k) for k in range(1, ver + 1)}
    assert {p.name for p in rules_dir.glob("*.toml")} == {f"{k}.toml" for k in range(1, ver + 1)}, (
        f"unexpected or missing rules/*.toml; {hint}"
    )
    active_copy = rules_dir / f"{ver}.toml"
    assert active_copy.read_bytes() == rules_file.read_bytes(), f"rules.toml differs from rules/{ver}.toml; {hint}"
    assert rules_hash(rules_file) == frozen["rules"], f"rules.toml hash changed; {hint}"
    assert spec_hash(root / "spec") == frozen["spec"], f"spec/ hash changed; {hint}"

    versions = frozen["versions"]
    assert set(versions) == expected_versions, f"incomplete version table; {hint}"
    assert versions[str(ver)] == {
        "from_round": info["from_round"],
        "fuel": _fuel_hash(root),
        "rules": frozen["rules"],
        "scoring": frozen["scoring"],
        "spec": frozen["spec"],
    }, f"active version entry disagrees with top-level frozen.json; {hint}"
    for k in range(1, ver + 1):
        try:
            _verify_archived_entry(rules_dir, k, versions[str(k)], versions[str(k - 1)] if k > 1 else None)
        except ValueError as error:
            raise AssertionError(f"{error}; {hint}") from None


if __name__ == "__main__":
    done = freeze()
    print(f"version {done['version']}  rules {done['rules']}  spec {done['spec']}")
