"""What the four experiments share: the result file, and the intervals and tables of X15."""

import json

from contest import HERE, P, lower, table  # noqa: F401  (the experiments take them from here)

from spec.formats import digest
from spec.params import RULES

# Read when the run starts: a result names the rules that it began with, whatever happens to the file meanwhile.
STARTED = digest("rules", RULES.read_bytes())


def save(name, result):
    """Write the result with the rules it was made with: the hash of the file and every value, so that a result can
    still be compared when another value of the file has changed."""
    rules = {"sha256": STARTED, "values": P}
    (HERE / f"{name}.json").write_text(json.dumps({"rules": rules} | result) + "\n")
    print(f"rules.toml: {rules['sha256']}")
