"""The pages of the rounds: live, list and one page for each round (WEB-02, WEB-05, DSH-01, DSH-02, DSH-03, API-01).

tests/rounds/ holds the four rounds of a trial on a local chain, as they were signed. No round of a public chain is kept
here. `public` makes some: the recorded rounds under other blocks, with a planted record, signed by a key of this test.
"""

import json
import re
import shutil
import subprocess
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from bittensor.sp_core import Keypair

from deploy import pages, receipts, round_page, rounds
from deploy.reference import moment
from spec import formats
from spec.codes import Refused
from spec.params import load as parameters
from tests.test_links import ROOT
from tests.test_site import NODE, SITE
from tests.world import beaten_and_holder

RECORDED = ROOT / "tests/rounds"
KEY, OTHER = Keypair.create_from_uri("//round-pages"), Keypair.create_from_uri("//somebody-else")
P = parameters("testnet")
FIRST = 1_000
WINNER = "5FACQobGSKeWUUypajZteDtxqA81QUFSuvNaMvVzp3gXgbdB:1831"
COPIED = "5Dz6pxSAnvh1nNSJBzSSkGwE25dsAsUJaWfKn9poiba6AEvr"
TRAP = "5DJSpJ5EMRxfdraj6rJhh7RUyb2rPoZoPRezwPXhtKqm5qyr"
NETWORK = {
    "genesis": "0x" + "ab" * 32,
    "netuid": 7,
    "first_cutoff": FIRST,
    "block_seconds": 12,
    "owner": "cold-a",
    "endpoints": ["wss://one.example:443"],
    "validators": [{"hotkey": KEY.ss58_address}],
    "miners": [{"hotkey": TRAP, "kind": "hostile", "attack": "output"}, {"hotkey": COPIED, "kind": "reference"}],
}
NETWORKS = {"testnet": NETWORK}
SHARES = {"native": 350_000, "android": 400_000, "weights": 250_000}
STATE: dict[str, Any] = {
    "block": FIRST + 3 * P["round_blocks"] + 13_000,
    "hash": "0x" + "cd" * 32,
    "time": datetime(2026, 12, 30, 12, 0, tzinfo=UTC),
    "weights": [1, 1],
    "weights_block": FIRST + 3 * P["round_blocks"] + 12_900,
}


def docs_of(n: int) -> dict:
    folder = RECORDED / "localnet" / str(n)
    return {path.stem: json.loads(path.read_text()) for path in folder.glob("*.json")}


def planted(docs: dict) -> None:
    """Round 3 as if one entry had taken the record in it."""
    past = formats.digest("record", formats.encode(docs_of(0)["records"][0]))
    bundle = next(row["manifest"] for row in docs["bundles"] if row["entry"] == WINNER)
    record = {"bundle": bundle, "credit_ppm": 41_000, "decay_ppb": P["decay_ppb"], "domain": "native", "entry": WINNER}
    record |= {"gain_ppm": 40_000, "hotkey": WINNER.split(":")[0], "kind": "record", "previous": past, "reason": None}
    docs["records"] = [record | {"round": 3, "sequence": 1, "v": 1}]
    line = {"bundle": bundle, "entry": WINNER, "gains": [[3, 41_000, P["decay_ppb"]]], "hotkey": WINNER.split(":")[0]}
    docs["state"]["domains"]["native"]["line"].append(line | {"proven_ppm": 41_000, "spent_ppm": 0})
    docs["state"] |= {"previous": formats.digest("record", formats.encode(docs["records"][0])), "sequence": 2}
    docs["stakes"]["claims"] = {"android": 0, "native": 50_000, "weights": 20_000}
    copy = next(e for e in docs["state"]["domains"]["native"]["entries"] if e["hotkey"] == COPIED)
    copy |= {"reason": "B_KNOWN", "state": "refused"}
    owner = docs["weights"][0]["rows"][0][0]
    docs["weights"][0]["rows"] = [[WINNER.split(":")[0], 300_000, "outside"], [owner, 700_000, "burned"]]


def write(base: Path, folder: str, docs: dict, key: Keypair = KEY) -> str:
    """One signed folder; returns the hash of its round.json."""
    head, place = docs["round"], base / "testnet" / folder
    place.mkdir(parents=True, exist_ok=True)
    for name, value in docs.items():
        if name not in ("round", "chain"):
            raw = formats.dump(name, value)
            (place / f"{name}.json").write_bytes(raw)
            if name == "measured":
                head["own"] = formats.digest(name, raw)
            else:
                head["files"][f"{name}.json"] = formats.digest(name, raw)
    if "chain" in docs:
        (place / "chain.json").write_bytes(formats.dump("chain", docs["chain"]))
    raw = formats.dump("round", head)
    (place / "round.json").write_bytes(raw)
    sha256 = formats.digest("round", raw)
    (place / "round.sig").write_text(key.sign(bytes.fromhex(sha256)).hex())
    return sha256


def public(base: Path, change=lambda n, docs: None, key: Keypair = KEY) -> Path:
    """Four rounds of a public chain that exists only in this test."""
    (base / "testnet").mkdir(parents=True)
    context = {"genesis": NETWORK["genesis"], "validators": [KEY.ss58_address]}
    (base / "testnet/context.json").write_text(json.dumps(context))
    previous = previous_chain = None
    for n in range(4):
        docs, cut = docs_of(n), FIRST + n * P["round_blocks"]
        docs["round"] |= {"network": "testnet", "netuid": 7, "previous": previous, "previous_chain": previous_chain}
        docs["round"] |= {"cutoff_block": cut, "plan_block": cut + P["plan_block"]}
        docs["round"] |= {"selection_block": cut + P["round_blocks"]}
        if n == 0:
            docs["stakes"]["claims"] = {"android": 0, "native": 10_000, "weights": 0}
        if n == 3:
            planted(docs)
        rows = [
            {"block": cut + 11_000 + m, "hotkey": hotkey, "mechanism": m, "planned": ppm, "returned": ppm, "uid": uid}
            for m, plan in enumerate(docs["weights"])
            for uid, (hotkey, ppm, _) in enumerate(plan["rows"])
        ]
        docs["chain"] = [row | {"v": 1} for row in rows]
        change(n, docs)
        previous = write(base, str(n), docs, key)
        previous_chain = formats.digest("chain", formats.dump("chain", docs["chain"]))
    return base


@pytest.fixture(scope="module")
def local():
    return rounds.read(RECORDED, "localnet", NETWORKS)


@pytest.fixture(scope="module")
def played(tmp_path_factory):
    return rounds.read(public(tmp_path_factory.mktemp("rounds")), "testnet", NETWORKS)


# --- What is let in ---


def test_a_round_that_its_signature_does_not_cover_stops_the_pages(tmp_path):
    copy = tmp_path / "localnet"
    shutil.copytree(RECORDED / "localnet", copy)
    path = copy / "3/results.json"
    path.write_bytes(path.read_bytes().replace(b'"cost":145316', b'"cost":145315'))
    with pytest.raises(ValueError, match=r"3: results\.json hash mismatch"):
        rounds.read(tmp_path, "localnet", NETWORKS)


def test_a_missing_round_and_a_reading_that_nobody_signed_stop_the_pages(tmp_path):
    base = public(tmp_path / "gap")
    shutil.rmtree(base / "testnet/1")
    with pytest.raises(ValueError, match="2: the round before it is missing"):
        rounds.read(base, "testnet", NETWORKS)
    base = public(tmp_path / "chain")
    (base / "testnet/1/chain.json").write_bytes(formats.dump("chain", []))
    with pytest.raises(ValueError, match="not the reading that round 2 names"):
        rounds.read(base, "testnet", NETWORKS)


def test_no_other_chain_and_no_other_key_can_pass_for_the_subnet(tmp_path):
    """The trial under the name of the subnet, a stranger's signature, and blocks that the schedule does not have."""
    renamed = tmp_path / "renamed"
    shutil.copytree(RECORDED / "localnet", renamed / "testnet")
    with pytest.raises(ValueError, match="not the chain that networks.toml calls testnet"):
        rounds.read(renamed, "testnet", NETWORKS)
    context = json.loads((renamed / "testnet/context.json").read_text())
    known = NETWORK | {"genesis": context["genesis"], "validators": [{"hotkey": context["validators"][0]}]}
    with pytest.raises(ValueError, match="a round of localnet"):
        rounds.read(renamed, "testnet", {"testnet": known})
    with pytest.raises(ValueError, match="signature verification failed"):
        rounds.read(public(tmp_path / "forged", key=OTHER), "testnet", NETWORKS)
    moved = public(tmp_path / "moved", lambda n, docs: docs["round"].update(cutoff_block=5) if n == 2 else None)
    with pytest.raises(ValueError, match="block or subnet is not that of round 2"):
        rounds.read(moved, "testnet", NETWORKS)
    foreign = public(tmp_path / "foreign", key=OTHER)
    said = {"genesis": NETWORK["genesis"], "validators": [OTHER.ss58_address]}
    (foreign / "testnet/context.json").write_text(json.dumps(said))
    with pytest.raises(ValueError, match="does not name the validator"):
        rounds.read(foreign, "testnet", NETWORKS)
    subnet = public(tmp_path / "subnet", lambda n, docs: docs["round"].update(netuid=8) if n == 0 else None)
    with pytest.raises(ValueError, match="block or subnet is not that of round 0"):
        rounds.read(subnet, "testnet", NETWORKS)
    taken = {"mainnet": NETWORK | {"genesis": context["genesis"]}}
    with pytest.raises(ValueError, match="localnet has the genesis hash of a public chain"):
        rounds.read(RECORDED, "localnet", taken)


@pytest.mark.parametrize(
    ("folder", "said"),
    [
        ("7", "the folder of round 3 has another name"),
        ("3_", "another name"),
        ("peer", "a round in a folder called peer"),
    ],
)
def test_a_folder_with_a_name_that_is_not_its_own_stops_the_pages(tmp_path, folder, said):
    base = public(tmp_path) / "testnet"
    (base / "3").rename(base / folder)
    with pytest.raises(ValueError, match=said):
        rounds.read(base.parent, "testnet", NETWORKS)


def test_what_a_killed_program_left_behind_is_no_round(tmp_path):
    base = public(tmp_path)
    (base / "testnet/.context.json.71.ab12.tmp").write_text("{")
    assert len(rounds.read(base, "testnet", NETWORKS)) == 4


def test_a_log_of_steps_from_before_the_first_round_is_no_round(tmp_path):
    (tmp_path / "testnet").mkdir()
    (tmp_path / "testnet/steps.jsonl").write_text("")
    assert rounds.read(tmp_path, "testnet", NETWORKS) == []
    (tmp_path / "testnet/0").mkdir()
    with pytest.raises(OSError, match="context.json"):
        rounds.read(tmp_path, "testnet", NETWORKS)


def test_what_is_no_round_stops_the_pages(tmp_path):
    base = public(tmp_path) / "testnet"
    (base / "peer/3").mkdir(parents=True)  # this one has its place there
    assert len(rounds.read(base.parent, "testnet", NETWORKS)) == 4
    (base / "notes.txt").write_text("x")
    with pytest.raises(ValueError, match=r"notes\.txt"):
        rounds.read(base.parent, "testnet", NETWORKS)


# --- Every number has a round and a hash ---


def test_a_number_without_a_round_and_a_hash_is_found():
    good = "[round 3, `0123456789abcdef`](../rounds/testnet/3/)"
    assert rounds.unproven(f"| a | 5% | {good} |\n\nNo entry is sealed.") == []
    assert rounds.unproven(f"| a | 5% | {good} |\n| b | 6% | none |") == ["| b | 6% | none |"]
    assert rounds.unproven("The gain is 5%.") == ["The gain is 5%."]
    assert rounds.unproven("| 5 | [round 3](../rounds/testnet/3/) |"), "a round without a hash"
    covered = f"## A\n\nSource: [`x`](x) with the hash `{'a' * 64}`.\n\n5 tasks\n\n"
    assert rounds.unproven(covered) == []
    assert rounds.unproven("Source: [`x`](x).\n\n5 tasks") == ["5 tasks"], "a source without a hash"
    assert rounds.unproven(covered + "## B\n\n6 tasks") == ["6 tasks"], "a source covers its own section only"
    with pytest.raises(ValueError, match="a number without a round and a hash"):
        rounds.refuse_unproven("5")


def test_every_receipt_on_the_pages_is_the_hash_of_its_round(played):
    by_folder = {r.address: r.hash for r in played}
    text = rounds.live(played, SHARES) + rounds.index(played)
    found = rounds.RECEIPT.findall(text)
    assert len(found) > 10
    assert all(by_folder[target.removeprefix("../")].startswith(short) for short, target in found)
    for r in played:
        page = round_page.page(r, played)
        assert r.hash in page
        assert all(sha256 in page for sha256 in r.head["files"].values())


# --- The live page ---


def section(text: str, name: str) -> str:
    return text.split(f"## {name}\n\n")[1].split("\n\n## ")[0]


def test_the_live_page_says_who_leads_and_why(played):
    text = rounds.live(played, SHARES)
    lead = next(line for line in text.splitlines() if line.startswith("| native |"))
    costs = [e for e in played[3].files["results"] if e["code"] == "ok" and e["index"] < 6]
    mine = sum(e["cost"] for e in costs if e["entry"] == WINNER)
    start = sum(e["cost"] for e in costs if e["entry"] == "start:native")
    seen = played[3].receipt()
    said = (
        f"| `{WINNER}` | 4%, {seen} | {100 * mine / start:.2f}%, over 6 tasks | 0 rounds ago, {seen} | 35% | {seen} |"
    )
    assert said in lead
    assert "| android | vacant, so its share is burned | none | none | none | 40% |" in text
    ended = section(text, "Entries that were refused or ended")
    assert f"| `{COPIED}:1839` | `B_KNOWN` | [round 3," in ended
    assert f"| `{TRAP}:1844` | `X_TRAP` | [round 3," in ended
    cheats = section(text, "Attempts to cheat")
    assert f"| too much output | `X_OUTPUT` | 1 | `X_TRAP` 1 | 0% | {seen} |" in cheats
    assert f"over all scored rounds, from {played[0].receipt()} to {seen}." in cheats
    paid = section(text, "Who is paid")
    assert "| 0 | 30% | 0% | 70% | block 33,600, not signed by a later round yet |" in paid


def test_a_number_from_older_rounds_names_them(tmp_path):
    """The record is of round 1 and its last gain of round 2. The hostile key was paid in rounds 1 and 2."""

    last = {}

    def change(n, docs):
        if n == 3:
            old = docs["records"][0]
            docs["records"] = []
            docs["state"] |= {"previous": last["row"], "sequence": 3}
            assert old["entry"] == WINNER
            return
        if n == 0:
            last["row"] = docs["state"]["previous"]
            return
        full = docs_of(3)
        planted(full)
        kind, gain = ("record", 40_000) if n == 1 else ("gain", 70_000)
        row = full["records"][0] | {"gain_ppm": gain, "kind": kind, "previous": last["row"], "round": n, "sequence": n}
        docs["records"], last["row"] = [row], formats.digest("record", formats.encode(row))
        docs["state"] |= {"previous": last["row"], "sequence": n + 1}
        owner = docs["weights"][0]["rows"][0][0]
        docs["weights"][0]["rows"] = sorted([[TRAP, 100_000, "team"], [owner, 900_000, "burned"]])

    found = rounds.read(public(tmp_path, change), "testnet", NETWORKS)
    text = rounds.live(found, SHARES)
    lead = next(line for line in text.splitlines() if line.startswith("| native |"))
    assert f"| 7%, {found[2].receipt()} |" in lead
    assert f"| 2 rounds ago, {found[1].receipt()} |" in lead
    seen = ", ".join(r.receipt() for r in found[1:4])
    row = f"| too much output | `X_OUTPUT` | 1 | `X_TRAP` 1 | 20% | {seen} |"
    assert row in section(text, "Attempts to cheat")


def test_two_changes_of_the_claims_can_be_followed_to_the_chain(played):
    rows = [
        line for line in section(rounds.live(played, SHARES), "Steering by the stakers").splitlines() if "| " in line
    ]
    assert "native 1% to 5%, weights 0% to 2%" in rows[-1]
    snapshots = ", ".join(f"{block:,}" for block, _ in played[3].files["stakes"]["blocks"])
    assert f"| {snapshots} | 33,400 | block 33,601, not signed by a later round yet | [round 3," in rows[-1]
    assert "native 0% to 1%" in rows[-2]
    assert "| 11,800 | block 12,001 | [round 0," in rows[-2], "round 1 has signed this reading"
    assert "next in round 6, with the cutoff at block 44,200" in rounds.next_change(played[3])


def test_nothing_of_a_local_chain_stands_on_the_live_page_or_the_home_page(local):
    networks, states = (tomllib.loads((ROOT / name).read_text()) for name in ("networks.toml", "state.toml"))
    rules = tomllib.loads((ROOT / "rules.toml").read_text())
    without = rounds.parts(rules, networks, states, rounds.played(ROOT / "rounds", networks))
    with_local = rounds.parts(rules, networks, states, rounds.played(RECORDED, networks))
    assert with_local["live"] == without["live"]
    assert pages.parts(RECORDED)["state"] == pages.parts()["state"]
    listed = with_local["rounds"].split("## Rounds of a local chain")
    assert "local round" not in listed[0]
    assert rounds.LOCAL_NOTE in listed[1]
    assert re.findall(r"\[(\w+) round", listed[1]) == ["local"] * 4
    for r in local:
        page = round_page.page(r, local)
        assert page.startswith(f"# Round {r.head['round']} of a local chain\n\n{rounds.LOCAL_NOTE}")
        assert not re.search(r"testnet|polkadot\.js|btcli", page)
    assert [entry["public"] for entry in rounds.listed(local)] == [False] * 4


@pytest.mark.parametrize(("left", "holds"), [(None, "B"), ("A", "B"), ("B", None)])
def test_the_page_names_the_holder_that_the_rules_name(left, holds):
    """The codec before the holder may end, for example because its miner left, and the holder stays."""
    world, a, b, _ = beaten_and_holder()
    if left:
        world.gone = {*world.gone, next(r["hotkey"] for r in world.bundles if r["entry"] == {"A": a, "B": b}[left])}
        world.play(1)
        assert world.book[-1]["kind"] == "end"
    files = {"records": world.book, "state": world.state, "results": []}
    played = rounds.Round(Path("9"), "ab" * 32, {"network": "testnet", "round": 9}, files, [], None, "", {})
    said = rounds._holders([played], {"native": 350_000})
    assert ("| native | vacant" in said) == (holds is None)
    assert (f"| native | `{b}` | " in said) == (holds == "B")


def test_nothing_is_said_about_rounds_that_were_not_published(tmp_path):
    rules = tomllib.loads((ROOT / "rules.toml").read_text())
    said = rounds.parts(rules, NETWORKS, {"testnet": STATE | {"weights": [0, 0], "weights_block": 0}}, {"testnet": []})
    assert said["rounds"] == "Testnet: not yet. No round is published."
    assert "| native | vacant | not yet | not yet | 35% |" in said["live"]
    assert "| 0 | none |" in said["live"]


def test_a_mechanism_without_weights_is_named():
    assert "of each mechanism are from block" in rounds._on_chain("testnet", STATE)
    said = rounds._on_chain("testnet", STATE | {"weights": [1, 0]})
    assert "of each mechanism that has any are from block" in said
    assert "Without weights: mechanism 1." in said


def test_weights_that_the_chain_did_not_tell_are_unknown(played):
    failed = STATE | {"failed": STATE["time"] + timedelta(hours=5)}
    said = rounds._on_chain("testnet", failed)
    assert "| 0 | unknown |" in said and "| 1 | unknown |" in said and "or later" not in said
    assert f"which failed on {moment(failed['failed'])}. The last good answer is from block {STATE['block']:,}" in said
    newest = rounds.newest(played, failed)
    assert newest.endswith(f"to block 33,400. Its hash begins with {played[3].hash[:16]}.")


# --- When a page is old ---


def test_a_validator_that_stops_makes_the_pages_old_within_two_tempos():
    def left(**changed) -> timedelta:
        return rounds.due(NETWORK, STATE | changed, []) - STATE["time"]

    blocks = timedelta(seconds=12)
    assert left(weights_block=0) == 720 * blocks, "nobody reads the chain any more"
    assert left() == (720 - 100) * blocks, "the weights stand still"
    assert left(weights_block=STATE["block"] - 721) < timedelta(0), "old at once"


def test_a_round_that_does_not_come_makes_the_pages_old(played):
    last = played[3].head["cutoff_block"] + P["round_blocks"] + P["publish_block"]
    state = STATE | {"block": last - 50, "weights_block": last - 60}
    assert rounds.due(NETWORK, state, played) - state["time"] == timedelta(seconds=50 * 12)


def test_the_pages_say_in_words_up_to_when_they_count(played):
    """A time before the reading itself needs its reason, or the reading seems to have been old before it was made."""
    first, last = STATE["block"], played[3].head["cutoff_block"] + P["round_blocks"] + P["publish_block"]

    def said(found, **changed) -> str:
        return rounds.until(NETWORK, STATE | changed, found)

    assert said([]) == "This is old after 2026-12-30 at 14:04 UTC."
    assert said([], weights_block=first - 725) == (
        "The weights were already old at this reading: they counted as fresh until 2026-12-30 at 11:59 UTC."
    )
    assert said(played, block=last + 5, weights_block=last) == (
        "A round was already overdue at this reading: it was to be published by 2026-12-30 at 11:59 UTC."
    )
    failed = STATE["time"] + timedelta(hours=5)
    assert said(played, failed=failed) == "This is old already, because the last reading of the chain failed."
    assert rounds.due(NETWORK, STATE | {"failed": failed}, played) == failed, "old at once"


@NODE
def test_the_page_turns_stale_in_front_of_the_reader():
    script = """
import { tell } from "./src/age.js";
const node = { dataset: { read: "1000000", due: "1008640" }, classList: { toggle: (_, on) => { node.stale = on; } } };
const said = [1000060, 1008640, 1008641, 1000000 + 86400 * 3, 999999, 0, NaN].map((now) => { tell(node, now * 1000); return [node.stale, node.textContent]; });
for (const wrong of [{ read: "x", due: "1008640" }, { read: "1000000", due: "x" }]) { node.dataset = wrong; tell(node, 1000060000); said.push([node.stale, node.textContent]); }
console.log(JSON.stringify(said));
"""
    done = subprocess.run(
        ["node", "--input-type=module", "-e", script], check=True, cwd=SITE, capture_output=True, text=True
    )
    fresh, last, stale, later, *wrong = json.loads(done.stdout)
    assert [on for on, _ in wrong] == [True] * 5, "a wrong clock or a broken time never makes a page new"
    assert all("NaN" not in said and said.startswith("Stale. ") for _, said in wrong)
    assert fresh == [False, "The chain was read less than an hour ago."]
    assert last[0] is False
    assert stale[0] is True
    assert stale[1].startswith("Stale. The chain was last read 2 h ago.")
    assert "3 days ago" in later[1]


def test_the_home_page_names_the_last_round_its_age_and_its_hash(played):
    said = rounds.newest(played, STATE)
    assert "round 3, published, from block 22,600 to block 33,400." in said
    assert f"13,000 blocks before this reading, and its hash begins with {played[3].hash[:16]}." in said
    assert rounds.newest([], STATE) == ""


# --- One round ---


def test_the_page_of_a_round_shows_its_evidence_on_the_chain(played):
    page = round_page.page(played[3], played)
    assert f"| native | record | `{WINNER}` | 4% |" in section(page, "Who won")
    task = played[3].files["tasks"]["tasks"][0]
    row = next(line for line in section(page, "Tasks").splitlines() if line.startswith("| native 0 |"))
    url, size, sha256, _ = task["new_files"][0]
    version = rounds.safe(task["version_new"])
    assert all(value in row for value in (url, f"{size:,} bytes", sha256, task["new_tree_sha256"], version))
    assert "| 6 |" in next(line for line in section(page, "Results").splitlines() if WINNER in line)
    assert "0 to 6" in section(page, "Evidence")
    paid = next(line for line in section(page, "Payments and weights").splitlines() if "outside" in line)
    assert "| 30% | 300000 | 300000 | [33,600](https://polkadot.js.org/apps/?rpc=wss%3A%2F%2Fone.example%3A443#" in paid
    assert "btcli query block-info --block 22600 --network test --json" in page
    assert "nomon verify rounds/testnet/3 --network testnet" in page
    assert "No later round has signed this hash yet." in page
    assert "The next round has signed this hash." in round_page.page(played[2], played)


def test_a_corrected_round_links_both_ways_and_counts_once(tmp_path):
    base = public(tmp_path)
    head = json.loads((base / "testnet/3/round.json").read_text())
    docs = docs_of(3)
    planted(docs)
    docs["round"] = head | {"corrects": formats.digest("round", (base / "testnet/3/round.json").read_bytes())}
    fixed = write(base, "3-fix", docs)
    found = rounds.read(base, "testnet", NETWORKS)
    old, new = found[-2:]
    assert (old.folder.name, new.folder.name, new.hash) == ("3", "3-fix", fixed)
    assert f"| Corrected by | [round 3-fix](../3-fix/), `{fixed}` |" in round_page.page(old, found)
    assert "# Round 3, corrected" in (page := round_page.page(new, found))
    assert f"| Corrects | the folder with the hash `{old.hash}` |" in page
    assert [r.folder.name for r in rounds.standing(found)] == ["0", "1", "2", "3-fix"]
    strange = docs["round"] | {"corrects": found[1].hash}
    write(base, "3-other", docs | {"round": strange})
    with pytest.raises(ValueError, match="unknown corrects"):
        rounds.standing(rounds.read(base, "testnet", NETWORKS))


def test_the_page_names_a_pause_that_held_when_the_lists_closed(tmp_path, monkeypatch):
    found = rounds.read(public(tmp_path), "testnet", NETWORKS)
    closes = found[3].head["cutoff_block"] + P["list_block"]
    pause = {"network": "testnet", "domains": ["android", "native"], "reason": "a hole"}
    pause |= {"from_block": closes, "until_block": closes + 1}
    monkeypatch.setattr(round_page, "pauses", lambda: [pause])
    assert "No task of `android`: it was [paused]" in (page := round_page.page(found[3], found)) and "a hole" in page
    assert "No task of `native`" not in page, "the lists were made before anybody knew of the pause"
    assert "it was [paused]" not in round_page.page(found[2], found)


def test_a_void_round_has_a_page_and_leaves_the_live_page_as_it_was(tmp_path):
    base = public(tmp_path)
    head = json.loads((base / "testnet/3/round.json").read_text())
    empty = dict.fromkeys(("own", "plan_block", "runner", "selection_block", "selection_hash", "wasmtime"))
    last = formats.digest("round", (base / "testnet/3/round.json").read_bytes())
    cut = head["cutoff_block"] + P["round_blocks"]
    head |= empty | {"cutoff_block": cut, "files": {}, "previous": last, "previous_chain": None}
    void = write(base, "4", {"round": head | {"reason": "I_LIST", "round": 4, "state": "void"}, "records": []})
    found = rounds.read(base, "testnet", NETWORKS)
    page = round_page.page(found[-1], found)
    assert "| State | void, `I_LIST` |" in page
    assert "It changed no evidence" in page
    assert rounds.live(found, SHARES) == rounds.live(found[:-1], SHARES)
    assert "| 4 | void | 29,800 | none | I_LIST | 0 |" in rounds.index(found)
    docs, cut = docs_of(3), cut + P["round_blocks"]
    planted(docs)
    docs["round"] = found[3].head | {"cutoff_block": cut, "previous": void, "previous_chain": None, "round": 5}
    docs["records"], docs["state"] = [], docs["state"] | {"round": 5}
    write(base, "5", docs)
    found = rounds.read(base, "testnet", NETWORKS)
    assert "| 6 to 6 |" in round_page.page(found[-1], found), "the evidence before a void round goes on after it"


def test_the_words_of_strangers_stay_words():
    for text in ("<img src=x onerror=alert(1)>", "[x](javascript:alert(1))", "a|b`c`*d*_e_", "&lt;b&gt;", "!\\"):
        assert not re.search(r"[<>|`*\[\]()\\!_]|&(?!#\d+;)", rounds.safe(text))
    for text in ("www.evil.example", "https://evil.example/pay", "somebody@evil.example"):
        assert not re.search(r"[.:@]", rounds.safe(text)), "a reader of Markdown would make a link of it"
    target = rounds.link('https://a.example/x)">|<b>`_y', "x")
    assert target == "[x](https://a.example/x%29%22%3E%7C%3Cb%3E%60_y)"


def test_the_page_of_a_round_escapes_every_word_of_a_stranger(tmp_path):
    """Project, versions, name of a file and its address, in a task and in an update that was passed over."""
    bad = "|<b>[x](https://evil.example)www.evil.example"

    def change(n, docs):
        if n != 3:
            return
        task = docs["tasks"]["tasks"][0]
        task |= {"project": f"p{bad}", "version_old": f"o{bad}", "version_new": f"n{bad}"}
        task["new_files"][0][0] = "https://files.example/a)|<b>"
        codes = {"code": "T_GONE", "found_sha256": None}
        keys = ("domain", "new_files", "old_files", "position", "project", "source", "version_new", "version_old")
        docs["tasks"]["passed"] = [{key: task[key] for key in keys} | codes]

    found = rounds.read(public(tmp_path, change), "testnet", NETWORKS)
    part = section(round_page.page(found[3], found), "Tasks")
    assert "evil.example" not in part
    assert "<b>" not in part
    assert part.count(rounds.safe(bad)) == 5
    assert "](https://files.example/a%29%7C%3Cb%3E)" in part
    widths = {line.count("|") for line in part.splitlines() if line.startswith("| native")}
    assert widths == {8, 5}, "no stranger adds a cell"


# --- The site and the receipts ---


@NODE
def test_the_site_shows_a_receipt_as_the_hourly_check_reads_it(played, local):
    """`check_website` in deploy/check.sh builds the whole site with the recorded rounds and looks at every page."""
    script = """
import fs from "node:fs";
import { render } from "./document.mjs";
const { made, text } = JSON.parse(fs.readFileSync(0, "utf8"));
const known = [{ name: "Rounds", pages: made.map(({ file }) => ({ id: "", label: file, file, path: file.slice(0, -1), there: true })) }];
const page = { id: "P2", label: "Live", file: "docs/live.md", path: "live", there: true };
const frame = fs.readFileSync("src/page.html", "utf8"), repository = "https://code.example";
const show = (page, text) => render({ page, text, sections: [], known, frame, repository }).html;
console.log(JSON.stringify([show(page, text), ...known[0].pages.map((page, at) => show(page, made[at].text))]));
"""
    every = [*played, *local]
    made = [{"file": r.address, "text": round_page.page(r, every)} for r in every]
    text = f"# Live\n\n{rounds.live(played, SHARES)}\n\n{rounds.index(played)}\n\n{rounds.index(local)}"
    done = subprocess.run(
        ["node", "--input-type=module", "-e", script],
        check=True,
        cwd=SITE,
        input=json.dumps({"made": made, "text": text}),
        capture_output=True,
        text=True,
    )
    live, *each = json.loads(done.stdout)
    hashes = {r.hash[:16]: r.folder.name for r in played}
    assert {short: folder for folder, short in receipts.SHOWN.findall(live)} == hashes, "and none of the local chain"
    assert all("<script" not in page for page in each)
    assert 'href="https://code.example/blob/main/rounds/testnet/3/tasks.json"' in each[3]
    assert "Recorded on a local chain, not on the subnet." in each[-1]


def served(folder: Path, html: str):
    """What the public addresses would answer."""

    def get(url: str, limit: int, p: dict) -> bytes:
        if url == "https://site.example/live.html":
            return html.encode()
        path = folder / url.removeprefix("https://data.example/")
        if not path.is_file():
            raise Refused("F_UNREACHABLE", url)
        return path.read_bytes()

    return get


def test_a_receipt_that_is_gone_or_differs_is_found(tmp_path, played):
    base = public(tmp_path) / "testnet"
    network = NETWORK | {"rounds": "https://data.example", "pages": {"live": "https://site.example/live.html"}}
    shown = f'<td><a href="rounds/testnet/3.html">round 3, <code>{played[3].hash[:16]}</code></a></td>'
    assert receipts.faults(network, P, served(base, shown * 2)) == (1, [])
    other = shown.replace(played[3].hash[:16], "0" * 16)
    assert receipts.faults(network, P, served(base, other)) == (
        1,
        [f"live: round 3, {'0' * 16}: round.json has another hash"],
    )
    (base / "3/weights.json").write_bytes(b"[]\n")
    assert "weights.json has another hash" in receipts.faults(network, P, served(base, shown))[1][0]
    (base / "3/weights.json").unlink()
    assert "F_UNREACHABLE" in receipts.faults(network, P, served(base, shown))[1][0]


def test_a_page_that_is_gone_or_shows_no_receipt_fails_the_hourly_job(tmp_path, monkeypatch, capsys):
    pages_ = {"live": "https://site.example/live.html"}
    network = NETWORK | {"rounds": "https://data.example", "pages": pages_}
    get = served(tmp_path, "<h1>This domain is parked</h1>")
    assert receipts.faults(network, P, get) == (0, ["live: the page shows no receipt"])
    gone = network | {"pages": {"live": "https://site.example/gone.html"}}
    assert "live: F_UNREACHABLE" in receipts.faults(gone, P, get)[1][0]
    monkeypatch.setattr(receipts, "ROOT", tmp_path)
    (tmp_path / "networks.toml").write_text(
        '[testnet]\nrounds = "https://data.example"\npages = { live = "https://site.example/live.html" }\n'
    )
    monkeypatch.setattr(receipts, "faults", lambda *_: (1, ["live: a fault"]))
    assert receipts.main() == 1
    assert "live: a fault" in capsys.readouterr().err
    monkeypatch.setattr(receipts, "faults", lambda *_: (1, []))
    assert receipts.main() == 0


def test_the_home_page_takes_the_last_correction(tmp_path, monkeypatch):
    """Two corrections of one round, of which the one that stands comes first by name."""
    base, docs = public(tmp_path), docs_of(3)
    planted(docs)
    head = json.loads((base / "testnet/3/round.json").read_text())
    old = formats.digest("round", (base / "testnet/3/round.json").read_bytes())
    for folder in ("3-b", "3-a"):
        old = write(base, folder, docs | {"round": head | {"corrects": old}})
    real = pages.load
    ours = {key: NETWORK[key] for key in ("genesis", "netuid", "first_cutoff", "validators")}
    networks = {"testnet": real("networks.toml")["testnet"] | ours}
    monkeypatch.setattr(pages, "load", lambda name: networks if name == "networks.toml" else real(name))
    assert f"its hash begins with {old[:16]}." in pages.parts(base)["state"]
