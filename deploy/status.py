"""Turn what the outside monitor saw into history, the status page P6 and alerts (WEB-03, OBS-04).

    python3 deploy/status.py FOLDER [--alert]    reads the last line of `python -m nomon.monitor` from $LOOK

FOLDER is a checkout of the branch `status`, which .github/workflows/monitor.yml publishes. An alert is one public issue
for each fault: opened once, closed when the fault is seen to be over. Without --alert it only says what it would do.

This runs with a token that can write, so it uses nothing but the standard library, of the Python that a runner has.
"""

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from html import escape
from itertools import groupby, pairwise, takewhile
from pathlib import Path

DAYS = 90
STALE_MINUTES = 60  # three looks in a row that did not happen
AHEAD_SECONDS = 60  # by which two clocks may differ. A time further ahead is wrong, and nothing is known from it
FOREIGN = ("endpoint ", "canary ")  # faults of hosts that are not ours: a short failure of one is nobody's work
FOREIGN_MINUTES = 60
READ_CODE = "alert engine entry_unread"  # work for a person and no failure, so it makes no day red
LABEL = "monitor"
EXPLORER = "https://polkadot.js.org/apps/?rpc=wss%3A%2F%2Ftest.finney.opentensor.ai%3A443#/explorer/query/"
HELP = 'What to do first stands in docs/monitoring.md, under "When an alert fires".'


# --- What is wrong ---


def _key(validator: dict, row: dict) -> str:
    return f"weights {validator['hotkey']} {row['mechanism']}"


def _rows(look: dict) -> list[tuple[dict, dict]]:
    """Every validator with each of its mechanisms."""
    return [(validator, row) for validator in look["validators"] for row in validator["weights"]]


def _weights(look: dict, had: dict[str, int]) -> str | None:
    said = []
    for validator in look["validators"]:
        name = f"Validator `{validator['hotkey']}`"
        if validator["uid"] is None:
            said.append(f"{name} has no UID on the subnet.")
        for row in validator["weights"]:
            if row["state"] == "late":
                said.append(
                    f"{name}, mechanism {row['mechanism']}: the last weights are from block {row['block']:,}, "
                    f"{row['age']} blocks before block {look['block']:,}. A tempo is {look['tempo']} blocks."
                )
            elif row["state"] == "none" and (block := had.get(_key(validator, row))):
                said.append(
                    f"{name}, mechanism {row['mechanism']}: there were weights in block {block:,}, and now there are none."
                )
    return "\n".join(said) or None


CHAIN = {
    "ok": None,
    "differ": "The endpoints of the chain disagree about a final block. No validator is judged until they agree.",
    "unseen": "No endpoint of the chain shows us a new block, so we cannot see the validator.",
}


def _rounds(newest: dict | None, had: dict[str, int]) -> dict[str, str | None]:
    if newest is None or (newest["number"] is None and "round" not in had):
        return {}  # there is no address yet, or no round so far
    due, number = newest["due"], newest["number"]
    if number is None:
        lost = f"None of the last rounds can be read, and round {due} is due. The newest that we saw was round {had['round']}."
        return {"round files": lost}
    late = f"Round {due} is due and not published. The newest is round {number}."
    wrong = f"`records.json` of round {number} is missing or does not match `round.json`."
    return {
        "round": late if newest["state"] == "late" else None,
        "files": None if newest["files"] == "ok" else wrong,
        "round files": None,
    }


def _programs(programs: list[dict] | None, had: dict[str, int]) -> dict[str, str | None]:
    """The programs of our validator, which cannot reach a person themselves, and each kind of alert that they have."""
    if programs is None:  # there is no address yet, or no round so far
        lost = "`alerts.json` cannot be read any more, so nobody hears of an alert of the validator's own programs."
        return {"programs": lost} if "programs" in had else {}
    found: dict[str, str | None] = {"programs": None} | {key: None for key in had if key.startswith("alert ")}
    for row in programs:
        name, since = row["name"], when(row["at"]) if row["at"] else "it was installed"
        silent = f"The program `{name}` of our validator has written nothing since {since}."
        found[f"program {name}"] = silent if row["state"] == "silent" else None
        for code in sorted({alert["code"] for alert in row["alerts"]}):
            rounds = sorted(
                {alert["round"] for alert in row["alerts"] if alert["code"] == code and alert["round"] is not None}
            )
            of = f" for round {', '.join(map(str, rounds))}" if rounds else ""
            found[f"alert {name} {code}"] = (
                f"The program `{name}` of our validator reports `{code}`{of}. The details are in its file on the machine."
            )
    return found


def judged(look: dict, had: dict[str, int]) -> dict[str, str | None]:
    """{fault: what is wrong, or None if we saw that it is well}. What could not be seen is not in it.

    `had` is what earlier looks saw at least once: what was never there is not lost."""
    found: dict[str, str | None] = {"chain": CHAIN[look["chain"]]} | _rounds(look["round"], had)
    found |= _programs(look["programs"], had)

    def each(kind: str, name: str, rows: list[dict], text: str) -> None:
        for row in rows:
            found[f"{kind} {row[name]}"] = None if row["state"] == "ok" else text.format(**row)

    if look["chain"] == "ok":
        found["weights"] = _weights(look, had)
        new = (
            f"The chain runs spec_version {look['runtime']}, which we have not checked. "
            "Our numbers and weights can mean something else there."
        )
        found["runtime"] = None if look["runtime_checked"] else new
    if look["chain"] != "unseen":  # else all of them are silent, and "chain" says so
        each(
            "endpoint",
            "url",
            look["endpoints"],
            "The endpoint `{url}` is {state}. Only the others tell us about the chain.",
        )
    if look["block"]:
        wrong = "`pauses.toml` is wrong. Nobody can say which domains are paused."
        found["pauses"] = wrong if look["pauses"] is None else None
    each("page", "name", look["pages"], "{url} does not answer.")
    each(
        "canary",
        "url",
        look["canaries"],
        "The test file `{url}` of the host `{host}` does not come: {why}. A draw needs it.",
    )
    return found


def certain(look: dict, found: dict[str, str | None], history: list[dict]) -> set[str]:
    """The faults that somebody has to hear of now. Weights, rounds and the chain's program are read at final blocks,
    so one look is enough. A host that does not answer has to be silent in two looks: the way to it can fail as well.
    One endpoint among others, or a test file of a source, has to be silent for an hour."""
    once = {"weights", "round", "runtime"} | ({"chain"} if look["chain"] == "differ" else set())

    def lasts(key: str) -> bool:
        row = list(takewhile(lambda old: key in old["faults"], reversed(history)))
        least = FOREIGN_MINUTES * 60 if key.startswith(FOREIGN) else 0
        return bool(row) and look["time"] - row[-1]["time"] >= least

    return {key for key, text in found.items() if text and (key in once or key.startswith("alert ") or lasts(key))}


def compact(look: dict, found: dict[str, str | None], sure: set[str]) -> dict:
    """What the history keeps of a look. `short` are the faults that make no day red."""
    ages = [row["age"] for _, row in _rows(look) if row["age"] is not None]
    return {
        "time": look["time"],
        "block": look["block"],
        "chain": look["chain"],
        "age": max(ages, default=None),
        "faults": sorted(key for key, text in found.items() if text),
        "short": sorted(
            key
            for key, text in found.items()
            if key == READ_CODE and text or text and key.startswith(FOREIGN) and key not in sure
        ),
    }


# --- Alerts ---


def github(*arguments: str) -> str:
    return subprocess.run(["gh", "api", *arguments], check=True, capture_output=True, text=True, timeout=60).stdout


def silent(*_: str) -> str:
    """In place of github(): there are no issues, and nothing is sent."""
    return "[]"


def _about(key: str, issues: str) -> list[dict]:
    return [issue for issue in json.loads(issues) if f"<!-- monitor: {key} -->" in (issue["body"] or "")]


def alert(
    found: dict[str, str | None],
    sure: set[str],
    seen: dict[str, int],
    repository: str,
    run: Callable[..., str] = silent,
) -> list[str]:
    """Open an issue for a fault that has none, and close that of a fault that is over.

    The open issues themselves say what was raised. So a run that is repeated, or one after a run that died before it
    kept its history, raises nothing a second time. An issue that somebody closed by hand stays closed until the fault
    was seen to be over: `seen` has the last time at which each thing was well.
    """
    place, said = f"repos/{repository}/issues", []

    def listed(state: str) -> str:
        return run(f"{place}?labels={LABEL}&state={state}&per_page=100")

    opened = listed("open")
    for key, text in found.items():
        issues = _about(key, opened)
        if key in sure and not issues:
            since = f"{datetime.fromtimestamp(seen.get(key, 0), UTC):%Y-%m-%dT%H:%M:%SZ}"  # as GitHub writes it
            if any(issue["created_at"] > since for issue in _about(key, listed("closed"))):
                continue
            said.append(f"raise {key}: {text}")
            over = "The monitor closes this issue when it sees that the fault is over."
            body = f"{text}\n\n{HELP} {over}\n\n<!-- monitor: {key} -->"
            who = repository.split("/")[0]
            fields = (f"title=Monitor: {key}", f"body={body}", f"labels[]={LABEL}", f"assignees[]={who}")
            run(place, *(part for field in fields for part in ("-f", field)))
        elif text is None:
            for number in (issue["number"] for issue in issues):
                said.append(f"close {key}: issue {number}")
                run(f"{place}/{number}/comments", "-f", "body=All clear: the monitor sees that this is over.")
                run(f"{place}/{number}", "-X", "PATCH", "-f", "state=closed")
    return said


# --- The page ---

SCRIPT = f"""
const page = document.body, checked = Number(page.dataset.checked) * 1000;
function tell() {{
  const seconds = (Date.now() - checked) / 1000, behind = seconds < -{AHEAD_SECONDS};
  const minutes = Math.max(0, Math.round(seconds / 60));
  document.getElementById("age").textContent =
    behind ? ", and your clock is behind that" : minutes < 120 ? `, ${{minutes}} minutes ago` : `, ${{Math.round(minutes / 60)}} hours ago`;
  if (behind || minutes > {STALE_MINUTES}) {{
    page.classList.add("stale");
    document.querySelector("h1").textContent = "This page is stale";
    document.getElementById("words").hidden = true;
    document.getElementById("stale").hidden = false;
  }}
}}
tell();
setInterval(tell, 30000);
"""
STYLE = """
:root { color-scheme: light dark; --ink: #11152b; --paper: #f6f4f2; --good: #1d6b45; --bad: #a92318; --dim: #5b5f73;
  --rule: #cfcbc6; }
@media (prefers-color-scheme: dark) { :root { --ink: #f6f4f2; --paper: #0c1026; --good: #7ed3a5; --bad: #ff9b8f;
  --dim: #a9adc2; --rule: #343a5c; } }
* { box-sizing: border-box; }
body { margin: 0 auto; max-width: 62rem; padding: 2rem clamp(1rem, 4vw, 3rem) 4rem; background: var(--paper);
  color: var(--ink); font: 1rem/1.5 system-ui, sans-serif; overflow-wrap: anywhere; }
h1 { font-size: clamp(1.8rem, 5vw, 3rem); line-height: 1.1; margin: 1.5rem 0 .5rem; }
h1 small { display: block; margin-top: .5rem; font-size: 1.1rem; font-weight: 600; }
h2 { font-size: 1.2rem; margin: 2.5rem 0 .5rem; }
a { color: inherit; }
:is(a, .wide):focus-visible { outline: 2px solid; outline-offset: 3px; }
.wide { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; min-width: 30rem; font-variant-numeric: tabular-nums; }
th, td { text-align: left; vertical-align: top; padding: .5rem 1rem .5rem 0; border-bottom: 1px solid var(--rule); }
tbody th { font-weight: 400; }
.good { color: var(--good); font-weight: 600; } .bad { color: var(--bad); font-weight: 600; } .dim { color: var(--dim); }
.stale h1, #stale { color: var(--bad); } .stale .state { color: var(--dim); } .stale .state::before { content: "unknown now, then: "; }
.days { display: grid; grid-template-columns: repeat(30, minmax(0, 1fr)); gap: 3px; padding: 0; list-style: none; }
@media (max-width: 40rem) { .days { grid-template-columns: repeat(15, minmax(0, 1fr)); } }
.days li { height: 1.6rem; border: 1px solid var(--rule); display: grid; place-items: center; font-size: .7rem; }
.days .ok { background: var(--good); color: var(--paper); } .days .fault { background: var(--bad); color: var(--paper); }
"""
SIGNS = {"ok": "✓", "fault": "!", "partly": "~", "unwatched": "–"}


def when(moment: int) -> str:
    return f"{datetime.fromtimestamp(moment, UTC):%Y-%m-%d %H:%M} UTC"


def span(seconds: int) -> str:
    minutes = seconds // 60
    return f"{minutes} min" if minutes < 120 else f"{minutes // 60} h {minutes % 60} min"


def _day(rows: list[dict], gaps: list[tuple[int, int]], start: int, end: int) -> tuple[str, str]:
    """(kind, words) of one day, from its looks and from the times between two looks."""
    if not rows:
        return "unwatched", "nobody looked"
    unseen = max(min(b, end) - max(a, start) for a, b in gaps if b > start and a < end)
    faults = ", ".join(sorted({key for row in rows for key in row["faults"]}))
    lasting = any(set(row["faults"]) - set(row.get("short", [])) for row in rows)
    kind = "fault" if lasting else "partly" if unseen > STALE_MINUTES * 60 else "ok"
    return kind, f"looks: {len(rows)}, faults: {escape(faults) or 'none'}, longest time without a look {span(unseen)}"


def days(history: list[dict], now: int) -> list[tuple[str, str, str]]:
    """(day, kind, words) of the last 90 days. A time in which nobody looked is never counted as good."""
    gaps, out = list(pairwise([0, *(row["time"] for row in history), now])), []
    today = now // 86_400 * 86_400
    for start in range(today - (DAYS - 1) * 86_400, today + 1, 86_400):
        rows = [row for row in history if start <= row["time"] < start + 86_400]
        day = f"{datetime.fromtimestamp(start, UTC):%Y-%m-%d}"
        out.append((day, *_day(rows, gaps, start, min(start + 86_400, now))))
    return out


def _headline(state: dict) -> tuple[str, str]:
    look, faults = state["look"], {key for key, text in state["found"].items() if text}
    if look["chain"] != "ok":
        return "We cannot see the chain", "This says nothing about the validator. The last good look is below."
    if "weights" in faults:
        return "Weights are late", "The validator has not set weights in time. It is us, not you."
    if faults == {"runtime"}:
        return "The chain runs a new program", f"We have not checked spec_version {look['runtime']} yet."
    if faults and all(key.startswith("alert ") for key in faults):
        return "A person has to look", f"The validator's own programs say so: {escape(', '.join(sorted(faults)))}."
    if faults:
        return "Something does not answer", f"Seen from outside: {escape(', '.join(sorted(faults)))}."
    if any(row["state"] == "none" for _, row in _rows(look)):
        return "No weights yet", "The validator has not set weights so far. Nothing has failed."
    return "Weights are fresh", "Everything that we look at from outside answers."


def _round(newest: dict | None, had: dict[str, int]) -> tuple[str, str, str]:
    """(class, state, fault whose last good look counts) of the newest round."""
    if newest and newest["number"] is not None:
        kind = "good" if (newest["state"], newest["files"]) == ("fresh", "ok") else "bad"
        words = f"round {newest['number']} is published, round {newest['due']} is due"
        return kind, f"{words}, its records are {newest['files']}", "round"
    if newest and "round" in had:
        return "bad", f"cannot be read; round {had['round']} was the last that we saw", "round files"
    return "dim", "none published so far", "round"


def _lines(state: dict) -> list[tuple[str, str, str, str]]:
    """(what, class, state, last good look) of each line of the table. All of it is HTML already."""
    look, good, seen = state["look"], state["good"], state["seen"]

    def last(key: str) -> str:
        return when(seen[key]) if key in seen else "not yet"

    lines = []

    def add(what: str, well: bool, words: str, key: str) -> None:
        lines.append((what, "good" if well else "bad", words, last(key)))

    for validator in good["validators"] if good else []:
        who = f"Validator <code>{escape(validator['hotkey'][:8])}…</code>"
        if validator["uid"] is None:
            add(who, False, "has no UID on the subnet", "weights")
        for row in validator["weights"]:
            what = f"{who}, weights of mechanism {row['mechanism']}"
            if row["age"] is None:
                lines.append((what, "dim", "none so far", last("weights")))
            else:
                words = f"{row['state']}: {row['age']} blocks old, from block {row['block']:,}"
                add(what, row["state"] == "fresh", words, "weights")
    kind, words, key = _round(good["round"] if good else None, state["had"])
    lines.append(("Last round", kind, words, last(key)))
    if look["chain"] != "ok":  # all of this comes from the last good look, or there was none
        lines = [
            (what, "dim", f"unknown. At {when(good['time'])}: {words}" if good else "unknown", ago)
            for what, _, words, ago in lines
        ]
    for end in look["endpoints"]:
        words = end["state"] + (f", final block {end['block']:,}" if end["block"] else "")
        add(f"Chain, <code>{escape(end['url'])}</code>", end["state"] == "ok", words, f"endpoint {end['url']}")
    for row in look["programs"] or []:
        codes = ", ".join(sorted({alert["code"] for alert in row["alerts"]}))
        well = row["state"] == "ok" and not codes
        words = "works" if well else "does not write" if row["state"] == "silent" else f"reports {codes}"
        add(f"Our program <code>{escape(row['name'])}</code>", well, escape(words), f"program {row['name']}")
    for page in look["pages"]:
        link, well = f'<a href="{escape(page["url"])}">{escape(page["name"])}</a>', page["state"] == "ok"
        add(f"Page: {link}", well, "answers" if well else "does not answer", f"page {page['name']}")
    for file in look["canaries"]:
        link, well = f'<a href="{escape(file["url"])}">{escape(file["host"])}</a>', file["state"] == "ok"
        words = "comes" if well else f"does not come: {escape(file['why'])}"
        add(f"Test file of a source: {link}", well, words, f"canary {file['url']}")
    if not look["pages"]:
        lines.append(("Site and data host", "dim", "have no public address yet", "not yet"))
    return lines


def _notes(told: list[tuple[str, str, str]]) -> str:
    """The calendar in words: how many days of each kind, and all of them. Good days that follow each other stand
    together, and so do days on which nobody looked."""
    alike = {"ok": "no fault", "unwatched": "nobody looked"}
    count = Counter(kind for _, kind, _ in told)
    rows = []
    for _, group in groupby(told, key=lambda row: row[1] if row[1] in alike else row[0]):
        (first, kind, said), *more = group
        rows.append(f"{first}{f' to {more[-1][0]}' if more else ''}: {alike.get(kind, said)}")
    return (
        f"<p>Of these days, {count['ok']} had no fault, {count['fault']} had a fault, {count['partly']} had a hole, and on "
        f"{count['unwatched']} nobody looked.</p>\n<ul>{''.join(f'<li>{row}</li>' for row in rows)}</ul>"
    )


def page(state: dict, history: list[dict]) -> str:
    """The status page. Nothing in it is loaded from elsewhere, and it says itself when it is old."""
    look, good, now = state["look"], state["good"], state["look"]["time"]
    title, words = _headline(state)
    table = "".join(
        f'<tr><th scope="row">{what}</th><td class="{kind} state">{said}</td><td>{seen}</td></tr>'
        for what, kind, said, seen in _lines(state)
    )
    told = days(history, now)
    cells = "".join(f'<li class="{kind}" title="{day}: {said}">{SIGNS[kind]}</li>' for day, kind, said in told)
    notes = _notes(told)
    seen = [row for row in history if row["chain"] == "ok" and row["age"] is not None]
    fresh = sum("weights" not in row["faults"] for row in seen)
    counted = (
        f"In {fresh:,} of the {len(seen):,} looks that could judge them, the weights were in time."
        if seen
        else "No look could judge weights so far."
    )
    where = "The chain could not be read yet."
    if good:
        where = (
            f'{"Read" if look["chain"] == "ok" else "Last read"} at final block <a href="{EXPLORER}{escape(good["hash"])}">{good["block"]:,}</a> of the testnet, '
            f"{when(good['block_time'])}. A tempo is {good['tempo']} blocks. The same from your computer: "
            f"<code>btcli subnets metagraph {good['netuid']} --network test --json</code>"
        )
    held = f"<p>New code from outside is paused in: {escape(', '.join(look['pauses']))}.</p>" if look["pauses"] else ""
    if look["pauses"] is None:
        held = "<p>Nobody can say which domains are paused: pauses.toml is wrong.</p>"
    digest = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
    policy = f"default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{digest}'; img-src data:"
    return f"""<!doctype html>
<html lang="en">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<link rel="icon" href="data:,">
<title>Nomon status</title>
<style>{STYLE}</style>
<body data-checked="{now}">
<main>
<p>Nomon, testnet subnet {look["netuid"]}</p>
<h1>{title} <small>looked at {when(now)}, stale after {when(now + STALE_MINUTES * 60)}</small></h1>
<p id="words">{words}</p>
<p>Looked at {when(now)}<span id="age"></span>.</p>
<p id="stale" hidden><a href="index.html">Load the page again</a>. If it is still stale then, the monitor has not looked. What
stands below was true at the time above and may be wrong now.</p>
{held}
<h2>What we see from outside</h2>
<div class="wide" role="group" tabindex="0" aria-label="What we see from outside"><table><thead><tr><th scope="col">What</th><th scope="col">State at {when(now)}</th><th scope="col">Last good look</th></tr></thead>
<tbody>{table}</tbody></table></div>
<p>{where}</p>
<h2>The last {DAYS} days</h2>
<ol class="days" aria-hidden="true">{cells}</ol>
<p>“✓”: no fault. “!”: a fault. “~”: more than {STALE_MINUTES} minutes without a look. “–”: nobody looked.
One endpoint or one test file that fails for less than {FOREIGN_MINUTES} minutes makes no day red: these hosts are not ours.</p>
<p>{counted} Looks in all: {len(history):,}.</p>
{notes}
<p>A program on GitHub's computers writes this page. It uses only what is public and nothing of our servers. Open faults
are <a href="https://github.com/beautifulrem/nomon/issues?q=label%3A{LABEL}">public issues</a>. The raw numbers:
<a href="state.json">the last look</a> and <a href="history.jsonl">all looks</a>.</p>
</main>
<script>{SCRIPT}</script>
"""


# --- One run ---


def _had(look: dict) -> dict[str, int]:
    """What this look saw at least once: the block of each weights and the number of the newest round."""
    had = {_key(validator, row): row["block"] for validator, row in _rows(look) if row["block"]}
    if look["round"] and look["round"]["number"] is not None:
        had["round"] = look["round"]["number"]
    if look["programs"] is not None:
        had["programs"] = look["time"]
        had |= {
            f"alert {row['name']} {alert['code']}": look["time"] for row in look["programs"] for alert in row["alerts"]
        }
    return had


def _whole(row: dict) -> bool:
    """Whether a line of the history has all that `compact` writes and this program reads."""
    numbers = [row[key] for key in ("block", "age") if row[key] is not None]
    names = [row["chain"], *row["faults"], *row.get("short", [])]
    return all(type(n) is int for n in [row["time"], *numbers]) and all(isinstance(name, str) for name in names)


def _past(path: Path, latest: int) -> list[dict]:
    """The looks of before. One from a wrong clock is left out, or every true look would seem older than it."""
    rows = []
    for line in path.read_bytes().splitlines() if path.exists() else []:
        try:
            row = json.loads(line)
            if not _whole(row):
                raise ValueError("not what a look leaves")
            if row["time"] <= latest:
                rows.append(row)
        except (ValueError, LookupError, TypeError) as error:
            print(f"a line of history.jsonl is left out: {error!r}")
    return rows


def _kept(path: Path, history: list[dict], look: dict, latest: int) -> dict:
    """What the looks before this one left. A file that is gone, broken or from a wrong clock is made anew. When each
    thing was last well comes from the history then, or an issue closed long ago would silence a new fault."""
    try:
        old = json.loads(path.read_text())
        good, numbers = old["good"], [*old["seen"].values(), *old["had"].values()]
        if old["look"]["time"] <= latest and all(type(n) is int for n in numbers):
            # A good look of an older program may lack what the page reads today.
            return old | {"good": good if good and good.keys() >= look.keys() else None}
        print("state.json is not what a look leaves: it is made anew")
    except (OSError, ValueError, LookupError, TypeError, AttributeError) as error:
        print(f"state.json is made anew: {error!r}")
    faults = {key for row in history for key in row["faults"]}
    seen = {key: row["time"] for row in history for key in faults - set(row["faults"])}
    return {"good": None, "seen": seen, "had": {}}


def record(
    folder: Path, look: dict, clock: Callable[[], float] = time.time
) -> tuple[dict[str, str | None], set[str], dict[str, int]] | None:
    """Add a look to the history and write the page. Returns what is wrong, what of it is certain, and when each thing
    was last seen to be well.

    None: the look is not newer than the last one, and nothing is done."""
    latest = int(clock()) + AHEAD_SECONDS
    if look["time"] > latest:
        sys.exit(f"the look is from {when(look['time'])}, which is still to come: nothing done")
    path, kept = folder / "history.jsonl", folder / "state.json"
    history = _past(path, latest)
    old = _kept(kept, history, look, latest)
    if history and look["time"] <= history[-1]["time"]:
        return None
    found = judged(look, old["had"])
    sure = certain(look, found, history)
    history.append(compact(look, found, sure))
    history = [row for row in history if row["time"] > look["time"] - (DAYS + 1) * 86_400]
    state = {
        "look": look,
        "good": look if look["chain"] == "ok" else old["good"],
        "seen": old["seen"] | {key: look["time"] for key, text in found.items() if text is None},
        "had": old["had"] | _had(look),
        "found": found,
    }
    path.write_text("".join(json.dumps(row, separators=(",", ":")) + "\n" for row in history))
    kept.write_text(json.dumps(state, indent=1) + "\n")
    (folder / "index.html").write_text(page(state, history))
    return found, sure, state["seen"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--alert", action="store_true", help="open and close issues, and not only say so")
    args = parser.parse_args()
    done = record(args.folder, json.loads(os.environ["LOOK"]))
    if done is None:
        print("not newer than the last look: nothing done")
        return 0
    said = alert(*done, os.environ.get("GITHUB_REPOSITORY", ""), github if args.alert else silent)
    print("\n".join(said) or "nothing to raise or to close")
    return 0


if __name__ == "__main__":
    sys.exit(main())
