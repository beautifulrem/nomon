"""Look every night whether the program of the chain has changed (REL-07).

    uv run deploy/check_subtensor_runtime.py testnet|main

It asks the public chain for its `spec_version` and looks for it in CHECKED_RUNTIMES of nomon/chain.py, the versions that
we have checked. Then it runs tests/localnet against the image that the makers of subtensor call by the name of that
network now. Those tests start chains in Docker and need the runner, built. The public repository may lack that folder.
Then only the version is compared, and the output says so. After an alert, do what docs/dependencies.md says under "A new
runtime of the chain", and only then add the version.
Exit code: 0 no alert, 1 alert, 75 something did not answer.
"""

import argparse
import json
import os
import subprocess
import sys
import urllib.request
from collections.abc import Callable
from pathlib import Path

import bittensor as bt

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nomon.chain import CHECKED_RUNTIMES, connect
from nomon.job import CannotStart, find_runner

CHAINS = {"testnet": "wss://test.finney.opentensor.ai:443", "main": "wss://entrypoint-finney.opentensor.ai:443"}
REPOSITORY = "raofoundation/subtensor-localnet"
KINDS = "application/vnd.oci.image.index.v1+json, application/vnd.docker.distribution.manifest.list.v2+json"
NOT_CHECKED = 75  # "try again later" in sysexits.h


def live_spec(network: str) -> int:
    return connect(CHAINS[network]).spec_version


def image(network: str) -> str:
    """The image behind the name of a network, by the hash of its content."""
    with urllib.request.urlopen(f"https://ghcr.io/token?scope=repository:{REPOSITORY}:pull", timeout=30) as reply:
        headers = {"Authorization": f"Bearer {json.load(reply)['token']}", "Accept": KINDS}
    asked = urllib.request.Request(
        f"https://ghcr.io/v2/{REPOSITORY}/manifests/{network}", headers=headers, method="HEAD"
    )
    with urllib.request.urlopen(asked, timeout=30) as reply:
        return f"ghcr.io/{REPOSITORY}@{reply.headers['Docker-Content-Digest']}"


def suite(name: str) -> tuple[bool, str]:
    """Whether tests/localnet passes with an image, and the end of what it says."""
    find_runner()  # without one, tests fail and say nothing about the chain
    done = subprocess.run(
        ["uv", "run", "--locked", "pytest", "-q", "--tb=short", "tests/localnet"],
        cwd=ROOT,
        env=os.environ | {"NOMON_LOCALNET_IMAGE": name},
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode == 0, (done.stdout + done.stderr)[-9000:]


def check(
    network: str,
    live_spec: Callable[[str], int] = live_spec,
    image: Callable[[str], str] = image,
    suite: Callable[[str], tuple[bool, str]] = suite,
    suite_is_here: bool = (ROOT / "tests/localnet").is_dir(),
) -> tuple[int, list[str]]:
    """The exit code and what to print. An alert wins over something that could not be checked."""
    alerts, unchecked, said = [], [], []
    try:
        found = live_spec(network)
        said.append(f"{network} runs spec_version {found}")
        if found not in CHECKED_RUNTIMES:
            known = ", ".join(map(str, CHECKED_RUNTIMES))
            alerts.append(f"ALERT: {network} runs spec_version {found}, and we have checked {known}")
    except (bt.BittensorError, OSError) as error:
        unchecked.append(f"not checked: {network} did not answer: {error}")
    if suite_is_here:
        try:
            name = image(network)
            said.append(f"the image of {network} is {name}")
            passed, end = suite(name)
            said.append(end)
            if not passed:
                alerts.append(f"ALERT: tests/localnet fails with {name}")
        except (OSError, CannotStart) as error:
            unchecked.append(f"not checked: tests/localnet with the image of {network}: {error}")
    else:
        said.append("the suite did not run: tests/localnet is not in this repository. Only the version was compared")
    return (1 if alerts else NOT_CHECKED if unchecked else 0), said + unchecked + alerts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("network", choices=sorted(CHAINS))
    code, lines = check(parser.parse_args().network)
    print(*lines, sep="\n")
    sys.exit(code)


if __name__ == "__main__":
    main()
