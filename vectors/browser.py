"""uv run -m vectors.browser prints what the checker needs inside a page of the site, as one JSON object.

`schema` and `toml` are the two files that checker/ reads. `rules` has the parameters of every version by the hash of
its rules.toml, for each network. `networks` is the part of networks.toml that a check of a round reads.
"""

import tomllib

from spec import formats, params

from .export import schema
from .make import HERE, raw


def data() -> dict:
    networks = tomllib.loads((HERE.parent / "networks.toml").read_text())
    versions = [params.RULES, *sorted(params.RULES_DIR.glob("*.toml"))]
    return {
        "networks": {
            name: {
                "endpoints": entry["endpoints"],
                "miners": [miner["hotkey"] for miner in entry.get("miners", [])],
                "netuid": entry["netuid"],
                "rounds": entry.get("rounds"),
                "validators": [validator["hotkey"] for validator in entry.get("validators", [])],
            }
            for name, entry in networks.items()
        },
        "rules": {name: {formats.rules_hash(p): params.load(name, p) for p in versions} for name in networks},
        "schema": schema(),
        "toml": params.RULES.read_text(),
    }


if __name__ == "__main__":
    print(raw(data()))
