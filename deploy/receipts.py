"""Open every receipt that our public pages show, and compare its hash (DSH-01).

    uv run --locked python -m deploy.receipts    ends with 1 and one line for each receipt that is missing or differs

.github/workflows/receipts.yml asks for a run every hour. GitHub starts it when it has time (docs/decisions.md, D540).
"""

import re
import sys
import tempfile
import time
import tomllib
from collections.abc import Callable
from pathlib import Path

from deploy.rounds import ROOT, SHORT
from nomon.fetch import download
from spec.codes import Refused
from spec.formats import digest
from spec.formats import load as read_file
from spec.params import load as parameters

# A receipt as website/build.mjs writes it: the page of the round, its name and the first characters of its hash.
SHOWN = re.compile(rf'href="[^"#]*?rounds/[\w-]+/([\w-]+)\.html"[^>]*>round [\w-]+, <code>([0-9a-f]{{{SHORT}}})<')


def _get(url: str, limit: int, p: dict) -> bytes:
    with tempfile.TemporaryDirectory(prefix="nomon-receipts-") as scratch:
        target = Path(scratch) / "file"
        download(url, target, limit, time.monotonic() + p["max_first_byte_seconds"], p)
        return target.read_bytes()


def faults(network: dict, p: dict, get: Callable[[str, int, dict], bytes] = _get) -> tuple[int, list[str]]:
    """(receipts opened, what is wrong): every receipt that a public page shows, and each file that its round names."""
    limit, shown_at, wrong = p["max_round_file_bytes"], {}, []
    for name, url in network.get("pages", {}).items():
        try:
            html = get(url, limit, p).decode()
        except (Refused, UnicodeDecodeError) as error:
            wrong.append(f"{name}: {error}")
            continue
        if not (found := SHOWN.findall(html)):
            wrong.append(f"{name}: the page shows no receipt")
        for receipt in found:
            shown_at.setdefault(receipt, name)
    for (folder, short), name in shown_at.items():
        said = f"{name}: round {folder}, {short}"
        try:
            raw = get(f"{network['rounds']}/{folder}/round.json", limit, p)
            if not digest("round", raw).startswith(short):
                wrong.append(f"{said}: round.json has another hash")
                continue
            for file, sha256 in read_file("round", raw, limit)["files"].items():
                if digest(file.removesuffix(".json"), get(f"{network['rounds']}/{folder}/{file}", limit, p)) != sha256:
                    wrong.append(f"{said}: {file} has another hash")
        except (Refused, ValueError) as error:
            wrong.append(f"{said}: {error}")
    return len(shown_at), wrong


def main() -> int:
    wrong = []
    for name, network in tomllib.loads((ROOT / "networks.toml").read_text()).items():
        if "rounds" not in network or "pages" not in network:
            print(f"{name}: not checked, networks.toml has no address of the rounds and the pages")
            continue
        opened, found = faults(network, parameters(name))
        print(f"{name}: {opened} receipts opened, {len(found)} faults")
        wrong += found
    print("\n".join(wrong), file=sys.stderr)
    return int(bool(wrong))


if __name__ == "__main__":
    sys.exit(main())
