"""Which update becomes a task: a pure function of the candidates and of a block hash that nobody knew before.

docs/engine.md, section 6, gives the reasons. A candidate is a row of candidates.json (spec/formats.py).
"""

import re
from collections import Counter

from .codes import Refused
from .formats import HASH, tagged
from .params import names, sources

DAY = 86_400
SOURCES, SUBNETS, CODE_HOSTS = sources(), names("subnets"), names("code_hosts")
# First part of an address at a code host that is not the owner of a project.
NOT_AN_OWNER = {"apps", "marketplace", "orgs", "sponsors", "users"}


def project(source: str, name: str, addresses: list[str]) -> str:
    """One key for one upstream project, whatever the source calls it. Addresses in the order of the package.

    AI weights have no such address. A model belongs to the subnet that accepted it, or else to its publisher.
    """
    if source in SUBNETS:
        return source
    if source in SOURCES["weights"]:
        return f"{source}:{name.split('/')[0]}".lower()
    for address in addresses:
        match = re.match(r"(?:[a-z+]+://|git@)(?:www\.)?([a-z0-9.-]+)[/:]([^/\s]+)/([^/\s?#]+)", address.lower())
        if match and match[1] in CODE_HOSTS and match[2] not in NOT_AN_OWNER:
            return f"{match[1]}/{match[2]}/{match[3].removesuffix('.git')}"
    return f"{source}:{name}".lower()


def eligible(row: dict, cutoff_time: int, p: dict[str, int]) -> None:
    """Refuse a candidate that must not be on the list."""
    if row["source"] not in SOURCES[row["domain"]]:
        raise Refused("T_TERMS", row["source"])
    if min(row["published"], row["first_seen"]) <= cutoff_time:
        raise Refused("T_EARLY", row["project"])
    if cutoff_time - row["project_since"] < p["project_min_days"] * DAY:
        raise Refused("T_PROJECT", row["project"])


def _check_block_hash(block_hash: str) -> None:
    if not isinstance(block_hash, str) or not re.fullmatch(HASH, block_hash):
        raise ValueError("no block hash, no draw")


def order(candidates: list[dict], block_hash: str) -> dict[str, list[dict]]:
    """For each domain one candidate per project, in the order that the block hash draws."""
    _check_block_hash(block_hash)

    def draw(row: dict, *more: str) -> str:
        return tagged("select", block_hash, row["domain"], row["source"], row["project"], *more)

    def first(row: dict) -> tuple:
        # A listed subnet has many authors, so chance decides there. Elsewhere publishing often gives no second chance.
        if row["project"] in SUBNETS:
            return (draw(row, row["version_new"]),)
        return row["published"], row["source"], row["version_new"]

    chosen: dict[tuple[str, str], dict] = {}
    for row in candidates:
        key = row["domain"], row["project"]
        if key not in chosen or first(row) < first(chosen[key]):
            chosen[key] = row
    return {domain: sorted((r for (d, _), r in chosen.items() if d == domain), key=draw) for domain in SOURCES}


def fix(drawn: dict[str, list[dict]], outcomes: dict, cutoff_time: int, p: dict[str, int]) -> dict:
    """Walk through the drawn order until every domain has its tasks.

    `outcomes` holds for (domain, position) what the fetch gave: ("ok", bytes of old and new tree) or (T_ code, None).
    While something is missing, `needed` names it: fetch it, add it, call again. Positions in `tasks` are in the order
    of their index. A domain in `few` has too few projects; it gets no task in this round.
    """
    state = {"tasks": {d: [] for d in drawn}, "passed": {d: {} for d in drawn}, "few": [], "needed": None}
    large = False
    for domain, rows in drawn.items():
        tasks, passed, used = state["tasks"][domain], state["passed"][domain], Counter()
        now_large = large
        for position, row in enumerate(rows):
            if len(tasks) == p["tasks_per_round"]:
                break
            young = cutoff_time - row["project_since"] < p["young_project_days"] * DAY
            crowded = len(SOURCES[domain]) >= p["source_max_from"] and used[row["source"]] == p["source_max"]
            if crowded or (young and used["young"] == p["young_projects_max"]):
                passed[position] = "T_PROJECT"
                continue
            if (domain, position) not in outcomes:
                state["needed"] = domain, position
                return state
            code, size = outcomes[domain, position]
            if code == "ok" and (size > p["max_task_bytes"] or (now_large and size > p["large_task_bytes"])):
                code = "T_SIZE"
            if code != "ok":
                passed[position] = code
                continue
            now_large |= size > p["large_task_bytes"]
            used[row["source"]] += 1
            used["young"] += young
            tasks.append(position)
        if len(tasks) < p["tasks_per_round"]:
            state["few"].append(domain)
            tasks.clear()
        else:
            large = now_large
    return state


def sample_offset(block_hash: str, project: str, revision: str, length: int, p: dict[str, int]) -> int:
    """Where the piece of AI weights begins, in two streams of `length` bytes."""
    _check_block_hash(block_hash)
    places = length - p["sample_bytes"] + 1
    if places < 1:
        raise Refused("T_SIZE", project)
    return int(tagged("sample", block_hash, project, revision), 16) % places // 4 * 4
