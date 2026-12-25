"""Load rules.toml, the only place where a rule constant may be written."""

import tomllib
from pathlib import Path

RULES = Path(__file__).resolve().parent.with_name("rules.toml")
PPM = 1_000_000


def load(network: str, path: Path = RULES) -> dict[str, int]:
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


def subnet(name: str, path: Path = RULES) -> dict:
    """Return what a listed subnet fixes: `since`, the age of its project, and `parents`, {pool: [repository, revision]}."""
    return tomllib.loads(path.read_text())["subnet"][name]
