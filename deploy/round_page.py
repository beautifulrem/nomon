"""The page of one round, made from its folder alone (WEB-05). deploy/rounds.py reads and checks the folder.

Names, versions and addresses of the tasks were written by strangers. They pass `safe` or `link` before they stand here.
"""

from collections import Counter
from urllib.parse import quote

from deploy.reference import row, shown, table
from deploy.rounds import LOCAL_NOTE, Round, against_start, link, percent, read_back, refuse_unproven, safe, who
from nomon.pause import load as pauses
from nomon.pause import paused
from spec.params import load as parameters


def file_source(r: Round, *names: str) -> str:
    """The line under a heading that says which files hold every number below it."""
    files = ", ".join(f"[`{name}`]({name}) with the hash `{r.head['files'][name]}`" for name in names)
    return f"Source: {files}."


def _block(r: Round, number: int | None, block_hash: str | None = None) -> str:
    """A block with its hash. A block of a public chain opens in an explorer, that of a local one cannot."""
    if number is None:
        return "none"
    said = f"{number:,}" + (f", `{block_hash}`" if block_hash else "")
    if not r.network:
        return said
    explorer = f"https://polkadot.js.org/apps/?rpc={quote(r.network['endpoints'][0], safe='')}#/explorer/query/"
    query = f"btcli query block-info --block {number} --network {r.head['network'].removesuffix('net')} --json"
    return f"[{number:,}]({explorer}{number}), " + (f"`{block_hash}`, " if block_hash else "") + f"`{query}`"


def _header(r: Round, corrected_by: Round | None) -> str:
    head = r.head
    facts = {
        "Chain": "local, for a trial" if not r.network else f"{head['network']}, subnet {head['netuid']}",
        "State": head["state"] + (f", `{head['reason']}`" if head["reason"] else ""),
        "Cutoff": _block(r, head["cutoff_block"], head["cutoff_hash"]),
        "Tasks drawn with": _block(r, head["selection_block"], head["selection_hash"]),
        "Weights planned at": _block(r, head["plan_block"]),
        "Signed by": f"`{r.signer}`",
        "Hash of the rules": f"`{head['rules']}`",
        "Round before": f"`{head['previous']}`" if head["previous"] else "none, this is the first",
    }
    if head["corrects"]:
        facts["Corrects"] = f"the folder with the hash `{head['corrects']}`"
    if corrected_by:
        facts["Corrected by"] = f"[{corrected_by.label}](../{corrected_by.folder.name}/), `{corrected_by.hash}`"
    return table("| What | Value |", [row(*fact) for fact in facts.items()])


def _records(r: Round) -> str:
    rows = [
        (e["domain"], e["kind"], who(e["entry"]), percent(e["gain_ppm"]) if e["gain_ppm"] is not None else "none")
        for e in r.files["records"]
    ]
    new = [e for e in r.files["records"] if e["kind"] == "record"]
    said = "" if new else "No codec took a record in this round."
    listed = (
        table("| Domain | Event | Codec | Proven gain over the record before |", [row(*e) for e in rows])
        if rows
        else ""
    )
    return "\n\n".join(filter(None, [file_source(r, "records.json"), said, listed]))


def _files(files: list) -> str:
    """Official address, size and hash. A model has many files, and the rest stands in tasks.json."""
    (url, size, sha256, _), *more = files
    rest = f", and {len(more)} more in `tasks.json`" if more else ""
    return f"{link(url, url.split('?')[0].rsplit('/', 1)[-1] or url)}, {size:,} bytes, `{sha256}`{rest}"


def _tasks(r: Round) -> str:
    tasks, passed = r.files["tasks"]["tasks"], r.files["tasks"]["passed"]
    parts = [file_source(r, "tasks.json")]
    if tasks:
        head = (
            "| Task | Project | Versions | Old files | New files | Bytes of the new content | Hash of the new content |"
        )
        rows = [
            row(
                f"{t['domain']} {t['index']}",
                safe(t["project"]),
                f"{safe(t['version_old'])} to {safe(t['version_new'])}",
                _files(t["old_files"]),
                _files(t["new_files"]),
                shown(t["new_tree_bytes"]),
                f"`{t['new_tree_sha256']}`",
            )
            for t in tasks
        ]
        parts.append(table(head, rows))
    else:
        parts.append("No update was a task in this round.")
    closes = r.head["cutoff_block"] + parameters(r.head["network"])["list_block"]
    for name, pause in sorted(paused(pauses(), r.head["network"], closes).items()):
        if not any(t["domain"] == name for t in tasks):
            until = f"[paused](../../../pauses.toml) until block {shown(pause['until_block'])}"
            parts.append(f"No task of `{name}`: it was {until}. {safe(pause['reason'])}")
    if passed:
        rows = [row(t["domain"], safe(t["project"]), safe(t["version_new"]), f"`{t['code']}`") for t in passed]
        parts += ["Drawn and passed over, for everybody:", table("| Domain | Project | Version | Code |", rows)]
    return "\n\n".join(parts)


def _results(r: Round) -> str:
    """One row for each codec and domain. A round has thousands of single results, and the file has each of them."""
    groups: dict[tuple, list[dict]] = {}
    for e in r.files["results"]:
        groups.setdefault((e["domain"], e["entry"], e["role"]), []).append(e)
    parts = [file_source(r, "results.json")]
    if not groups:
        return parts[0] + "\n\nNo codec ran in this round."
    rows = []
    for (domain, entry, role), done in groups.items():
        codes = Counter(e["code"] for e in done if e["code"] != "ok")
        failed = ", ".join(f"`{code}` {count}" for code, count in sorted(codes.items())) or "none"
        good = [e["cost"] for e in done if e["code"] == "ok"]
        rows.append(row(domain, who(entry), role, len(good), failed, shown(sum(good)), against_start(r, entry, domain)))
    head = "| Domain | Codec | Role | Tasks done | Failed, by code | Cost in bytes | Cost against the start line |"
    return "\n\n".join([*parts, table(head, rows)])


def _scored_before(r: Round, rounds: list[Round]) -> Round | None:
    """The last round before this one that changed the evidence. A void one did not."""
    known, at = {other.hash: other for other in rounds}, r
    while (at := known.get(at.head["previous"])) and at.head["state"] == "void":
        pass
    return at


def _evidence(r: Round, before: Round | None) -> str:
    old = {(e["domain"], e["entry"], e["rival"]): e for e in (before.files.get("evidence", []) if before else [])}
    rows = []
    for e in r.files["evidence"]:
        was = old.get((e["domain"], e["entry"], e["rival"]), {"tasks": 0, "proven_ppm": 0})
        rows.append(
            row(
                e["domain"],
                who(e["entry"]),
                who(e["rival"]),
                f"{was['tasks']} to {e['tasks']}",
                f"{percent(was['proven_ppm'])} to {percent(e['proven_ppm'])}",
                e["state"],
            )
        )
    head = "| Domain | Entry | Against | Tasks, before to after | Proven gain, before to after | State |"
    text = table(head, rows) if rows else "No entry was in test."
    return f"{file_source(r, 'evidence.json')}\n\n{text}"


def _weights(r: Round, rounds: list[Round]) -> str:
    back = {(e["mechanism"], e["hotkey"]): e for e in r.chain}
    rows = []
    for plan in r.files["weights"]:
        for hotkey, ppm, kind in plan["rows"]:
            e = back.get((plan["mechanism"], hotkey))
            read = (e["planned"], e["returned"], _block(r, e["block"])) if e else ("not read back",) * 3
            rows.append(row(plan["mechanism"], f"`{hotkey}`", kind, percent(ppm), *read))
    head = "| Mechanism | Hotkey | Who | Share | Weight sent | Weight on chain | Block |"
    said = "No reading of the chain is in this folder."
    if r.chain:
        by = (
            "No later round has signed this hash yet."
            if read_back(r, rounds)
            else "The next round has signed this hash."
        )
        said = f"Read back from the chain: [`chain.json`](chain.json) with the hash `{r.chain_hash}`. {by}"
    return f"{file_source(r, 'weights.json')}\n\n{said}\n\n{table(head, rows)}"


def page(r: Round, rounds: list[Round]) -> str:
    """The page of one round, all of it from its folder. Its links are written from that folder."""
    head = r.head
    number = head["round"] if r.folder.name == str(head["round"]) else f"{head['round']}, corrected"
    parts = [f"# Round {number}" + ("" if r.network else " of a local chain")]
    if not r.network:
        parts.append(LOCAL_NOTE)
    source = f"Source: [`round.json`](round.json) with the hash `{r.hash}`, signed in [`round.sig`](round.sig)."
    parts += [source, _header(r, next((other for other in rounds if other.head["corrects"] == r.hash), None))]
    parts.append(
        "## Check it\n\nThis repeats every step, the codecs included. It needs the original files and the bundles beside "
        "the rounds, as [the format of a round](../../../docs/formats.md#5-round-files) says. The original files are "
        "not in this folder: each is named in [`candidates.json`](candidates.json) by its address and hash. Without them "
        "the answer is `not checked`.\n\n```sh\n"
        f"uv run --locked nomon verify {r.address.rstrip('/')} --network {head['network']}\n```\n\n"
        "Without the codecs, [your browser can do it](../../../website/src/check-round.html)."
    )
    if r.files:
        sections = {
            "Who won": _records(r),
            "Tasks": _tasks(r),
            "Results": _results(r),
            "Evidence": _evidence(r, _scored_before(r, rounds)),
            "Payments and weights": _weights(r, rounds),
        }
        parts += [f"## {name}\n\n{text}" for name, text in sections.items()]
    else:
        parts.append("## What happened\n\nThe round is void. It changed no evidence, no record and no payment.")
    files = [row(f"[`{name}`]({name})", f"`{value}`") for name, value in head["files"].items()]
    parts.append(f"## Files\n\n{source}\n\n" + table("| File | Hash |", files))
    return refuse_unproven("\n\n".join(parts) + "\n")
