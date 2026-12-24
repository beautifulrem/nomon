"""Load rules.toml, the only place where a rule constant may be written."""

import hashlib
import tomllib
from pathlib import Path

RULES = Path(__file__).resolve().parent.parent / "rules.toml"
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


def digest(path: Path = RULES) -> str:
    """Hash recorded in every round receipt, so a silent rule change is visible."""
    return hashlib.sha256(path.read_bytes()).hexdigest()
