"""Run the proof of every claim in claims.toml (DOC-08).

    uv run deploy/claims.py                   all of them
    uv run deploy/claims.py state             only these
    uv run deploy/claims.py --record state    keeps what the command of a step printed, for the judging guide

A command proves its claim with exit code 0. With exit code 75 it could not be checked, and that is no pass. A receipt
is a non-empty file of this repository whose asserted contents stand in it; a URL must answer 200 and hold its asserted
contents as well. `deploy/check.sh links` opens every address on the pages, and tests/test_claims.py reads the form.
Exit code: 0 every proof holds, 1 at least one is broken, 75 none is broken but at least one was not checked.
With --record the first command that does not pass ends the run, with 1 or with 75 in the same way.
"""

import argparse
import http.client
import os
import shlex
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOUND_SECONDS = 600
URL_TIMEOUT = 20
TRIES = 3


def ran(claim: dict) -> subprocess.CompletedProcess:
    command = shlex.split(claim["command"])
    return subprocess.run(command, check=False, cwd=ROOT, capture_output=True, text=True, timeout=BOUND_SECONDS)


def missing_content(body: str, expected: list[str]) -> str:
    if not body.strip():
        return "the content is empty"
    for item in expected:
        if item not in body:
            return f"lacks {item!r}"
    return ""


def recorded_problem(claim: dict) -> str:
    kept = ROOT / claim["recorded"]
    if not kept.is_file():
        return "the recorded file is missing"
    header = f"$ {claim['command']}\n"
    text = kept.read_text()
    if not text.startswith(header):
        return "the recorded command header does not match"
    problem = missing_content(text.removeprefix(header), claim.get("contains", []))
    return f"recorded output: {problem}" if problem else ""


def fetch_text(url: str) -> tuple[int | None, str]:
    """(HTTP status or None when unreachable, body or error). Transient 5xx and transport failures get 3 tries."""
    request = urllib.request.Request(url, headers={"User-Agent": "nomon-claims/1.0"})
    last = "no answer"
    for number in range(1, TRIES + 1):
        try:
            with urllib.request.urlopen(request, timeout=URL_TIMEOUT) as reply:
                return reply.status, reply.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            if error.code < 500:
                return error.code, f"HTTP {error.code}"
            last = f"HTTP {error.code}"
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as error:
            reason = getattr(error, "reason", error)
            last = str(reason)
            if number == TRIES:
                return None, last
        if number < TRIES:
            print(f"no answer from {url}, try {number} of {TRIES}: {last}", flush=True)
    return 503, last


def verdict(claim: dict) -> tuple[str, str]:
    """ok, BROKEN, not checked or waits (not yet), and what a failed proof printed."""
    if "command" in claim:
        try:
            done = ran(claim)
        except subprocess.TimeoutExpired:
            return "BROKEN", f"no end after {BOUND_SECONDS} seconds"
        said = (done.stdout + done.stderr).strip()
        if done.returncode == os.EX_TEMPFAIL:
            return "not checked", said
        if done.returncode != 0:
            return "BROKEN", said
        if "recorded" in claim and (problem := recorded_problem(claim)):
            return "BROKEN", problem
        return "ok", ""
    if "receipt" in claim:
        path = ROOT / claim["receipt"]
        if not path.is_file():
            return "BROKEN", "the file is missing"
        problem = missing_content(path.read_text(), claim.get("contains", []))
        return ("BROKEN", problem) if problem else ("ok", "")
    if "url" in claim:
        status, body = fetch_text(claim["url"])
        if status is None:
            return "not checked", f"not checked: {body}"
        if status != 200:
            return "BROKEN", f"HTTP {status}"
        problem = missing_content(body, claim.get("contains", []))
        return ("BROKEN", problem) if problem else ("ok", "")
    return "waits", ""


def run(claims: dict[str, dict]) -> int:
    found = set()
    for name, claim in claims.items():
        result, said = verdict(claim)
        how = next(str(claim[kind]) for kind in ("command", "receipt", "url", "not_yet") if kind in claim)
        print(f"{result:<11} {name}: {how}", said, sep="\n" if said else "", flush=True)
        found.add(result)
    return 1 if "BROKEN" in found else os.EX_TEMPFAIL if "not checked" in found else 0


def record(claim: dict) -> None:
    """Keep what the command of a step printed, for a reader who does not run it. Anything but a pass ends the run."""
    done = ran(claim)
    if done.returncode:
        unchecked = done.returncode == os.EX_TEMPFAIL
        why = "not checked" if unchecked else "the proof does not hold"
        print(f"{claim['id']}: {why}, so nothing is kept\n{done.stdout}{done.stderr}", end="", file=sys.stderr)
        sys.exit(os.EX_TEMPFAIL if unchecked else 1)
    (ROOT / claim["recorded"]).write_text(f"$ {claim['command']}\n{done.stdout}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--record", action="store_true", help="keep what the commands of the steps printed")
    parser.add_argument("names", nargs="*", help="claims of claims.toml; all if none is given")
    args = parser.parse_args()
    claims = {claim["id"]: claim for claim in tomllib.loads((ROOT / "claims.toml").read_text())["claim"]}
    if set(args.names) - claims.keys():
        sys.exit(f"No claim is called {', '.join(sorted(set(args.names) - claims.keys()))}")
    chosen = {name: claims[name] for name in args.names or claims}
    if not args.record:
        return run(chosen)
    for claim in chosen.values():
        if "recorded" in claim:
            record(claim)
            print(f"kept        {claim['id']}: {claim['recorded']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
