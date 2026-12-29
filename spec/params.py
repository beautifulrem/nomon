"""Load rules.toml, the only place where a rule constant may be written."""

import tomllib
from pathlib import Path
from typing import Any

SPEC_DIR = Path(__file__).resolve().parent
RULES = SPEC_DIR.with_name("rules.toml")
RULES_DIR = SPEC_DIR.with_name("rules")
PPM = 1_000_000


def meta(path: Path = RULES) -> dict[str, int]:
    """Return `[meta]` (`version`, `from_round`, `scoring`) from a rules file."""
    return {name: int(value) for name, value in tomllib.loads(path.read_text())["meta"].items()}


def version_path(version: int, folder: Path = RULES_DIR) -> Path:
    """Path to the frozen copy `rules/<version>.toml`."""
    return folder.joinpath(f"{version}.toml")


def load(network: str, path: Path = RULES) -> dict[str, Any]:
    """Return {parameter: value} for one network."""
    table = tomllib.loads(path.read_text())["param"]
    return {name: entry.get(network, entry.get("value")) for name, entry in table.items()}


def domains(path: Path = RULES) -> dict[str, int]:
    """Return {domain: base weight in ppm}. The weights must sum to one."""
    weights = {name: d["weight_ppm"] for name, d in tomllib.loads(path.read_text())["domain"].items()}
    if sum(weights.values()) != PPM or min(weights.values()) < 0:
        raise ValueError("domain weights must be non-negative and sum to 1,000,000 ppm")
    return weights


def sources(path: Path = RULES) -> dict[str, list[str]]:
    """Return {domain: names of the sources that may supply its tasks}."""
    return {name: d["sources"] for name, d in tomllib.loads(path.read_text())["domain"].items()}


def names(which: str, path: Path = RULES) -> list[str]:
    """Return one of the lists of names: subnets, code_hosts, licences or weights_licences."""
    return tomllib.loads(path.read_text())["list"][which]["value"]


def aliases(which: str, path: Path = RULES) -> dict[str, str]:
    """Return {lower-case spelling or phrase: canonical SPDX name} from `[alias.<which>]`."""
    return tomllib.loads(path.read_text())["alias"][which]


def subnet(name: str, path: Path = RULES) -> dict:
    """Return what a listed subnet fixes: `since`, the age of its project, and `parents`, {pool: [repository, revision]}."""
    return tomllib.loads(path.read_text())["subnet"][name]
