"""The log of preferences and the file of a season (STR-01, STR-04, STR-06), without a chain or against a stand-in.

Seasons have 3 rounds of 7,200 blocks here, as on testnet, and season 0 begins at block 100,000.
"""

import json
import random
from typing import Any

import pytest
from bittensor.sp_core import Keypair

from nomon.chain import Block, Chain
from nomon.preferences import Log, confirm, mining, owners_then, season_file, snapshot, write
from spec.codes import Refused
from spec.formats import dump, load, read_preference
from spec.params import PPM
from spec.params import load as rules
from spec.steering import snapshot_blocks

P, FIRST = rules("testnet"), 100_000
OWNER, OURS, ALICE, BOB, CAROL = (Keypair.create_from_uri(f"//{name}") for name in ("O", "V", "Alice", "Bob", "Carol"))
NETWORK = {
    "genesis": "0x" + "8f" * 32,
    "netuid": 7,
    "first_cutoff": FIRST,
    "owner": OWNER.ss58_address,
    "coldkeys": [
        {"address": OURS.ss58_address, "role": "owner"},
        {"address": CAROL.ss58_address, "role": "staker"},
    ],
}
SEASON = 3 * P["round_blocks"]


def message(key: Keypair, block: int, network: dict = NETWORK, **shares: int) -> dict:
    """A signed entry of a staker who asked `nomon prefer` for a text at this block."""
    return signed(key, write(network, P, block, shares))


def signed(key: Keypair, text: str) -> dict:
    return {"coldkey": key.ss58_address, "signature": key.sign(text.encode()).hex(), "text": text, "v": 1}


def enter(log: Log, block: int, given: dict) -> dict:
    return log.add(block, given["coldkey"], given["text"], given["signature"])


def take(log: Log, chain: Chain, block: int, given: dict) -> dict:
    return log.take(chain, chain.block(block), given["coldkey"], given["text"], given["signature"])


def refused(code: str, call, *args) -> None:
    with pytest.raises(Refused) as e:
        call(*args)
    assert e.value.code == code


# --- One message ---


def test_a_message_says_for_what_and_until_when_it_is_good():
    block = FIRST + SEASON + 5
    given = message(ALICE, block, android=250_000)
    assert load("signed", dump("signed", given), P["max_preference_bytes"]) == given
    assert read_preference(given["text"]) == {
        "network": "8f" * 32,
        "netuid": 7,
        "nonce": block,
        "until": FIRST + 2 * SEASON - 1,
        "domains": {"native": 0, "android": 250_000, "weights": 0},
    }


def test_a_valid_message_becomes_an_entry():
    log = Log(NETWORK, P)
    given = message(ALICE, FIRST, native=PPM)
    assert enter(log, FIRST + 3, given) == {
        "block": FIRST + 3,
        "coldkey": ALICE.ss58_address,
        "origin": "log",
        "previous": None,
        "sequence": 0,
        "signature": given["signature"],
        "text": given["text"],
        "v": 1,
    }
    assert dump("preferences", log.entries)


def test_a_signature_of_a_browser_wallet_is_accepted():
    given = message(ALICE, FIRST, native=PPM)
    wrapped = ALICE.sign(b"<Bytes>" + given["text"].encode() + b"</Bytes>").hex()
    assert enter(Log(NETWORK, P), FIRST, given | {"signature": wrapped})


def test_a_message_that_was_used_is_refused():
    """The same one again, one with the same number, and an older one that comes late."""
    log, older = Log(NETWORK, P), message(ALICE, FIRST, native=PPM)
    newer = message(ALICE, FIRST + 1, android=PPM)
    enter(log, FIRST + 1, newer)
    for again in (newer, older, message(ALICE, FIRST + 1, weights=PPM)):
        refused("P_REPLAY", enter, log, FIRST + 2, again)
    assert enter(log, FIRST + 2, message(BOB, FIRST + 1, native=PPM))["sequence"] == 1  # each coldkey has its numbers


def test_a_message_is_good_up_to_its_last_block():
    given, last = message(ALICE, FIRST, native=PPM), FIRST + SEASON - 1
    refused("P_EXPIRED", enter, Log(NETWORK, P), last + 1, given)
    assert enter(Log(NETWORK, P), last, given)


def test_a_message_is_good_in_one_season_only():
    """Who signs for longer hands out something that somebody else can bring at a moment of their choice."""
    long = signed(ALICE, message(ALICE, FIRST)["text"].replace(str(FIRST + SEASON - 1), str(FIRST + SEASON)))
    refused("P_SEASON", enter, Log(NETWORK, P), FIRST, long)
    assert enter(Log(NETWORK, P), FIRST + SEASON, long)


@pytest.mark.parametrize("change", [{"genesis": "0x" + "2f" * 32}, {"netuid": 8}])
def test_a_message_for_another_network_or_subnet_is_refused(change):
    refused("P_FOREIGN", enter, Log(NETWORK, P), FIRST, message(ALICE, FIRST, NETWORK | change, native=PPM))


def test_a_wrong_signature_is_refused():
    log, given = Log(NETWORK, P), message(ALICE, FIRST, native=PPM)
    more = message(ALICE, FIRST, android=PPM)
    for wrong in (
        given | {"text": more["text"]},  # signed something else
        given | {"signature": BOB.sign(given["text"].encode()).hex()},  # signed by somebody else
        given | {"signature": "00" * 64},
        given | {"signature": given["signature"].upper()},
        given | {"coldkey": given["coldkey"][:-1] + "1"},  # no address at all
    ):
        refused("P_SIGNATURE", enter, log, FIRST, wrong)
    assert log.entries == []


def test_non_42_ss58_encodings_are_refused():
    """Foreign SS58 prefixes that start with '5' must not replay signatures or bypass owner exclusion."""
    log, chain, given = Log(NETWORK, P), Ledger(FIRST + 10), message(ALICE, FIRST, native=PPM)
    take(log, chain, FIRST, given)
    for prefix in (40, 41, 43, 44, 45, 48, 49):
        alias = Keypair(public_key=ALICE.public_key, ss58_format=prefix).ss58_address
        refused("P_SIGNATURE", take, log, chain, FIRST + 1, given | {"coldkey": alias})
        refused("P_FORMAT", log.add, FIRST + 1, alias, given["text"], None)
    owner_alias = Keypair(public_key=OWNER.public_key, ss58_format=41).ss58_address
    owner_msg = message(OWNER, FIRST, weights=PPM)
    refused("P_SIGNATURE", take, log, chain, FIRST + 2, owner_msg | {"coldkey": owner_alias})
    assert len(log.entries) == 1
    assert [row["coldkey"] for row in season_file(log, 1, stored(1, {ALICE: 100, OWNER: 500}), {}, {})["rows"]] == [
        ALICE.ss58_address
    ]


def test_what_does_not_follow_the_form_or_the_rules_is_refused():
    text = message(ALICE, FIRST, native=600_000, android=400_000)["text"]
    for code, wrong in (
        ("P_FORMAT", text + "\n"),
        ("P_FORMAT", text.replace("nonce ", "nonce 0")),
        ("P_FORMAT", f"{text}\ncoldkey {BOB.ss58_address}"),  # it speaks for whoever sent it, and for nobody else
        ("P_FORMAT", text + "\nfirmware 0" * P["max_preference_bytes"]),  # not read far enough to see the name
        ("P_DOMAIN", text.replace("weights", "firmware")),
        ("P_SHARES", text.replace("weights 0", "weights 1")),
    ):
        refused(code, enter, Log(NETWORK, P), FIRST, signed(ALICE, wrong))


# --- The log ---


def history() -> list[dict]:
    log = Log(NETWORK, P)
    for n, key in enumerate((ALICE, BOB, ALICE, CAROL)):
        enter(log, FIRST + n, message(key, FIRST + n, native=n))
    return log.entries


def test_a_log_is_read_by_entering_all_of_it_again():
    entries = history()
    assert [entry["sequence"] for entry in entries] == [0, 1, 2, 3]
    copy = Log(NETWORK, P, json.loads(dump("preferences", entries)))
    assert (copy.entries, copy.last) == (entries, Log(NETWORK, P, entries).last)
    assert enter(copy, FIRST + 9, message(BOB, FIRST + 9))["previous"] == Log(NETWORK, P, entries).last


@pytest.mark.parametrize("n", range(4))
def test_a_removed_entry_is_noticed(n):
    """Without its last entry, a log is a whole log. Only who has seen that entry can miss it."""
    entries = history()
    known = Log(NETWORK, P, entries).last if n == 3 else None
    refused("P_LOG", Log, NETWORK, P, entries[:n] + entries[n + 1 :], known)


def test_a_log_may_grow_after_the_entry_that_a_reader_knows():
    entries = history()
    for n in range(4):
        assert Log(NETWORK, P, entries, Log(NETWORK, P, entries[: n + 1]).last).entries == entries


def test_reordered_entries_are_noticed():
    entries = history()
    for a, b in ((0, 1), (1, 2), (0, 3)):
        moved = list(entries)
        moved[a], moved[b] = moved[b], moved[a]
        refused("P_LOG", Log, NETWORK, P, moved)
        renumbered = [entry | {"sequence": n} for n, entry in enumerate(moved)]
        refused("P_LOG", Log, NETWORK, P, renumbered)


def test_a_changed_entry_is_noticed():
    """Every field, also one that no signature covers. A chain that is made anew behind it does not help with a text."""
    entries, other = history(), message(BOB, FIRST, native=9)
    changes = {
        "block": FIRST + 1,
        "coldkey": BOB.ss58_address,
        "origin": "remark",
        "previous": "ab" * 32,
        "sequence": 5,
        "signature": other["signature"],
        "text": other["text"],
        "v": 2,
    }
    assert set(changes) == set(entries[0])
    for key, value in changes.items():
        refused("P_LOG", Log, NETWORK, P, [entries[0] | {key: value}, *entries[1:]])
    known = Log(NETWORK, P, entries).last
    refused("P_LOG", Log, NETWORK, P, [*entries[:3], entries[3] | {"block": FIRST + 9}], known)  # no entry behind it
    refused("P_LOG", Log, NETWORK, P, [*entries[:3], entries[3] | {"block": FIRST}])  # put before an older one


# --- What only the chain knows ---


class Ledger(Chain):
    """A chain whose answers are set here. How they are read from endpoints is tested in test_stakes.py."""

    def __init__(self, head: int = FIRST):
        super().__init__(NETWORK | {"endpoints": []})
        self.newest = head
        self.owned: dict[str, str] = {}
        self.sent: dict[int, list[tuple[str, str]]] = {}
        self.held: dict[int, dict[str, int]] = {}

    def block(self, number: int, hash: str | None = None) -> Block:
        if number > self.newest:
            raise Refused("I_CHAIN", f"block {number} is not final")
        return Block(number, f"{number:064x}", 0)

    def head(self) -> Block:
        return self.block(self.newest)

    def owners(self, at: Block, accounts: list[str]) -> dict[str, str]:
        return {account: self.owned[account] for account in accounts if account in self.owned}

    def remarks(self, at: Block) -> list[tuple[str, str]]:
        return self.sent.get(at.number, [])

    def stakes(self, at: Block) -> dict[str, int]:
        return self.held[at.number]

    def amounts(self, at: Block, coldkeys: list[str]) -> dict[str, int]:
        return {who: alpha for who, alpha in self.held.get(at.number, {}).items() if who in coldkeys}


def test_malformed_log_entries_are_refused_as_p_log():
    entries = history()
    for bad in (
        {},
        "not a dict",
        entries[0] | {"signature": entries[0]["signature"].upper()},
        {k: v for k, v in entries[0].items() if k != "text"},
        entries[0] | {"block": "not an int"},
    ):
        refused("P_LOG", Log, NETWORK, P, [bad])


def test_the_signature_of_a_hotkey_is_refused():
    """In the name of its coldkey it is a wrong signature, and in its own name it is a hotkey."""
    log, chain, given = Log(NETWORK, P), Ledger(), message(BOB, FIRST, native=PPM)
    chain.owned = {BOB.ss58_address: ALICE.ss58_address, CAROL.ss58_address: CAROL.ss58_address}
    refused("P_SIGNATURE", take, log, chain, chain.newest, given | {"coldkey": ALICE.ss58_address})
    refused("P_HOTKEY", take, log, chain, chain.newest, given)
    assert log.entries == []
    unchecked = Log(NETWORK, P)
    enter(unchecked, FIRST, given)
    refused("P_HOTKEY", confirm, chain, unchecked)  # from a log that let it in
    assert take(log, chain, chain.newest, message(CAROL, FIRST, native=PPM))  # one key for both, which is its own owner


def test_nobody_can_silence_a_staker_by_making_the_address_their_hotkey():
    log, chain = Log(NETWORK, P), Ledger()
    chain.owned, chain.held[FIRST] = {BOB.ss58_address: ALICE.ss58_address}, {BOB.ss58_address: 1}
    take(log, chain, chain.newest, message(BOB, FIRST, native=PPM))
    confirm(chain, log)


def test_a_remark_gets_a_preference_into_the_log_without_us():
    log, chain = Log(NETWORK, P), Ledger(FIRST + 9)
    enter(log, FIRST, message(ALICE, FIRST, native=PPM))
    first, second = (message(ALICE, FIRST + n, android=n)["text"] for n in (1, 2))
    old, foreign = message(BOB, FIRST - 1)["text"], message(BOB, FIRST, NETWORK | {"netuid": 8})["text"]
    chain.sent[FIRST + 5] = [
        (ALICE.ss58_address, first),
        *((BOB.ss58_address, text) for text in ("hello", old, foreign)),
        (ALICE.ss58_address, second),
        (ALICE.ss58_address, first),
    ]
    entered = log.take_remarks(chain, chain.block(FIRST + 5))
    assert [(entry["text"], entry["origin"], entry["signature"]) for entry in entered] == [
        (first, "remark", None),
        (second, "remark", None),
    ]
    assert log.take_remarks(chain, chain.block(FIRST + 6)) == []
    # Another reader takes the log from us and the remarks from the chain.
    copy = Log(NETWORK, P, json.loads(dump("preferences", log.entries)))
    confirm(chain, copy, range(FIRST, FIRST + 7))
    chain.sent = {}
    refused("P_LOG", confirm, chain, copy)  # a remark that nobody made


def test_many_remarks_in_a_block_cost_two_questions(monkeypatch):
    """A remark costs its sender next to nothing. With questions for each, a few thousand would hold up every reader."""
    log, chain, asked = Log(NETWORK, P), Ledger(FIRST + 9), []
    chain.owned = {ALICE.ss58_address: BOB.ss58_address, BOB.ss58_address: ALICE.ss58_address}
    chain.held[FIRST + 5] = {ALICE.ss58_address: 1}
    for name in ("owners", "amounts"):
        answer = getattr(chain, name)
        monkeypatch.setattr(chain, name, lambda *args, answer=answer: asked.append(args) or answer(*args))
    texts = [(key, message(key, FIRST + n, native=n)["text"]) for n in range(4) for key in (ALICE, BOB)]
    chain.sent = {
        FIRST + 4: [(BOB.ss58_address, "hello")],
        FIRST + 5: [(key.ss58_address, text) for key, text in texts],
    }
    assert log.take_remarks(chain, chain.block(FIRST + 4)) == asked == []
    entered = log.take_remarks(chain, chain.block(FIRST + 5))
    assert [entry["text"] for entry in entered] == [text for key, text in texts if key is ALICE]
    assert len(asked) == 2


def test_a_remark_that_comes_too_late_for_its_place_stops_who_keeps_the_log():
    """The log is in the order of its blocks. To pass such a remark over would be to lose it without a word."""
    log, chain = Log(NETWORK, P), Ledger(FIRST + 9)
    take(log, chain, chain.newest, message(ALICE, FIRST))
    chain.sent[FIRST + 5] = [(BOB.ss58_address, message(BOB, FIRST)["text"])]
    refused("P_LOG", log.take_remarks, chain, chain.block(FIRST + 5))


def test_confirm_catches_censored_or_superseded_remarks():
    """A log keeper who omits a valid remark or keeps a lower-nonce message over a higher-nonce remark gets P_LOG."""
    high = write(NETWORK, P, FIRST + 20, {"android": PPM})
    low = write(NETWORK, P, FIRST + 10, {"native": PPM})
    chain = Ledger(FIRST + 30)
    chain.sent[FIRST + 5] = [(ALICE.ss58_address, high), (ALICE.ss58_address, low)]

    # 1. Dishonest keeper omits high and logs only low (remark) in the same block.
    kept_low = Log(NETWORK, P)
    kept_low.add(FIRST + 5, ALICE.ss58_address, low, None)
    refused("P_LOG", confirm, chain, kept_low)

    # 2. Dishonest keeper omits high and logs an off-chain lower-nonce message in the same block.
    kept_offchain = Log(NETWORK, P)
    enter(kept_offchain, FIRST + 5, signed(ALICE, low))
    refused("P_LOG", confirm, chain, kept_offchain)

    # 3. Dishonest keeper omits the remark completely from an audited block range.
    refused("P_LOG", confirm, chain, Log(NETWORK, P), range(FIRST, FIRST + 7))

    # 4. Dishonest keeper puts an off-chain entry ahead of a remark in the same block.
    chain2 = Ledger(FIRST + 30)
    chain2.sent[FIRST + 5] = [(BOB.ss58_address, write(NETWORK, P, FIRST + 5, {"weights": PPM}))]
    swapped = Log(NETWORK, P)
    enter(swapped, FIRST + 5, message(ALICE, FIRST + 5, native=PPM))
    swapped.add(FIRST + 5, BOB.ss58_address, chain2.sent[FIRST + 5][0][1], None)
    refused("P_LOG", confirm, chain2, swapped)

    # 5. Honest keeper matches across the full range, and across a slice when earlier entries are fixed by `known`.
    honest = Log(NETWORK, P)
    take(honest, chain, FIRST, message(BOB, FIRST, weights=PPM))
    known = honest.last
    honest.take_remarks(chain, chain.block(FIRST + 5))
    confirm(chain, honest, range(FIRST, FIRST + 7))
    confirm(chain, Log(NETWORK, P, honest.entries, known=known), range(FIRST + 4, FIRST + 7))


def test_confirm_refuses_unconfirmed_entries_outside_audited_blocks():
    """An entry after `known` (or any entry when `known` is None) must lie inside `blocks` when `blocks` is given."""
    chain = Ledger(FIRST + 21_600)
    base = Log(NETWORK, P)
    take(base, chain, FIRST + 1, message(BOB, FIRST + 1, native=PPM))
    confirm(chain, base, range(FIRST, FIRST + 7_200))
    known = base.last

    # Without `known`, an entry outside `blocks` is refused even if it was valid on chain.
    refused("P_LOG", confirm, chain, base, range(FIRST + 7_200, FIRST + 14_400))

    # Forged unsigned remark placed before or after `round_blocks` after `known` must be refused.
    for block, window in (
        (FIRST + 14_399, range(FIRST + 14_400, FIRST + 21_600)),
        (FIRST + 7_205, range(FIRST, FIRST + 7_200)),
    ):
        forged = [
            *base.entries,
            {
                "block": block,
                "coldkey": ALICE.ss58_address,
                "origin": "remark",
                "previous": known,
                "sequence": 1,
                "signature": None,
                "text": write(NETWORK, P, block, {"weights": PPM}),
                "v": 1,
            },
        ]
        refused("P_LOG", confirm, chain, Log(NETWORK, P, forged, known=known), window)

    # Empty audited block list refuses any unconfirmed entry after `known`, but allows no new entries.
    confirm(chain, Log(NETWORK, P, base.entries, known=known), ())
    refused("P_LOG", confirm, chain, Log(NETWORK, P, base.entries), ())


# --- A season ---


def stored(season: int, *amounts: dict[Keypair, int]) -> list[dict]:
    """The three snapshots of a season, from {key: alpha} for each of them, or one for all."""
    chain, numbers = Ledger(10**9), snapshot_blocks(season, FIRST, P)
    for n, number in enumerate(numbers):
        chain.held[number] = {key.ss58_address: alpha for key, alpha in amounts[n % len(amounts)].items()}
    return [snapshot(chain, number) for number in numbers]


def alpha(content: dict) -> dict[str, str]:
    return {row["coldkey"]: row["alpha"] for row in content["rows"]}


def test_a_snapshot_waits_until_its_block_is_final():
    number = snapshot_blocks(0, FIRST, P)[0]
    refused("I_CHAIN", snapshot, Ledger(number - 1), number)


def test_the_file_of_a_season():
    log, big = Log(NETWORK, P), 2**60
    for n, given in enumerate(
        (message(ALICE, FIRST, native=PPM), message(BOB, FIRST, android=PPM // 2), message(OURS, FIRST, weights=PPM))
    ):
        enter(log, FIRST + n, given)
    amounts = {ALICE: big, BOB: big, CAROL: 2 * big, OWNER: 10 * big, OURS: 10 * big}
    content = season_file(log, 1, stored(1, amounts), {}, {})
    assert json.loads(dump("stakes", content)) == content
    rows = [
        {"alpha": str(big), "coldkey": ALICE.ss58_address, "mines": [], "sequence": 0},
        {"alpha": str(big), "coldkey": BOB.ss58_address, "mines": [], "sequence": 1},
        {"alpha": str(2 * big), "coldkey": CAROL.ss58_address, "mines": [], "sequence": None},
    ]
    assert content == {
        "blocks": [[number, f"{number:064x}"] for number in snapshot_blocks(1, FIRST, P)],
        "claims": {"native": 50_000, "android": 50_000, "weights": 0},  # as far as one season may go
        "excluded": sorted((OWNER.ss58_address, OURS.ss58_address)),  # their stake and their wish move nothing
        "rows": sorted(rows, key=lambda row: str(row["coldkey"])),
        "season": 1,
        "support": {"native": str(big), "android": str(big // 2), "weights": "0"},
        "total": str(4 * big),
        "v": 1,
    }
    after = season_file(log, 2, stored(2, amounts), {}, content["claims"])
    assert after["claims"] == {"native": 100_000, "android": 100_000, "weights": 0}


def test_a_coldkey_of_ours_that_came_later_changes_no_season_before_it():
    """Somebody who checks an old round reads the networks.toml of today, which may name more of our coldkeys."""
    before = NETWORK | {"coldkeys": []}
    held = stored(1, {ALICE: 5, OWNER: 7})
    table = season_file(Log(before, P), 1, held, {}, {})
    assert owners_then(NETWORK, table) == {OWNER.ss58_address}
    assert season_file(Log(NETWORK, P), 1, held, {}, {}, owners_then(NETWORK, table)) == table

    # It held stake then, or the table leaves out an account that is not ours: the owners of today count.
    ours = {OWNER.ss58_address, OURS.ss58_address}
    richer = season_file(Log(before, P), 1, stored(1, {ALICE: 5, OURS: 7}), {}, {})
    stranger = table | {"excluded": sorted((OWNER.ss58_address, BOB.ss58_address))}
    assert [owners_then(NETWORK, other) for other in (richer, stranger)] == [ours, ours]


def test_the_smallest_of_three_amounts_counts():
    amounts = {ALICE: 100, BOB: 50, CAROL: 7}, {ALICE: 90, BOB: 60}, {ALICE: 110, BOB: 70, CAROL: 7, OWNER: 5}
    content = season_file(Log(NETWORK, P), 0, stored(0, *amounts), {}, {})
    assert alpha(content) == {ALICE.ss58_address: "90", BOB.ss58_address: "50"}
    assert content["total"] == "140"


def test_a_preference_stands_until_the_next_one_and_zeros_withdraw_it():
    log = Log(NETWORK, P)
    enter(log, FIRST, message(ALICE, FIRST, native=PPM))
    enter(log, FIRST + 1, message(ALICE, FIRST + 1, android=PPM))
    enter(log, FIRST + 3 * SEASON, message(ALICE, FIRST + 3 * SEASON))
    behind = [season_file(log, season, stored(season, {ALICE: 5}), {}, {})["support"] for season in range(6)]
    assert [(of["native"], of["android"]) for of in behind] == [("0", "0"), *[("0", "5")] * 3, *[("0", "0")] * 2]


def test_other_snapshots_than_those_of_the_season_are_no_input():
    log, right = Log(NETWORK, P), stored(1, {ALICE: 5})
    for wrong in (stored(0, {ALICE: 5}), right[::-1], right[:2]):
        with pytest.raises(ValueError, match="snapshots"):
            season_file(log, 1, wrong, {}, {})


def test_two_readers_get_the_same_bytes():
    """STR-01. The second reader has the log from our files and the stake from an endpoint with another order."""
    entries = history()
    amounts = {ALICE: 1_000, BOB: 333, CAROL: 1}, {CAROL: 9, BOB: 334, ALICE: 999}, {BOB: 1_000, ALICE: 2**70}
    turned = [dict(reversed(of.items())) for of in amounts]
    copy = Log(NETWORK, P, json.loads(dump("preferences", entries)), Log(NETWORK, P, entries[:2]).last)
    one = dump("stakes", season_file(Log(NETWORK, P, entries), 1, stored(1, *amounts), {}, {}))
    assert dump("stakes", season_file(copy, 1, stored(1, *turned), {}, {})) == one
    assert dump("preferences", copy.entries) == dump("preferences", entries)


# --- STR-04: a change counts in the next season and in no other one ---

NEVER, BEFORE = 10**9, {ALICE: 100, BOB: 100}


def seasons(change_at: int, after: dict[Keypair, int], entries: tuple[tuple[int, dict], ...] = ()) -> list[dict]:
    """stakes.json of seasons 1 to 3 if the stake changes in one block. Season 1 begins at FIRST + SEASON."""
    log, claims, out = Log(NETWORK, P), {}, []
    for block, given in ((FIRST, message(ALICE, FIRST, native=PPM)), *entries):
        enter(log, block, given)
    for season in (1, 2, 3):
        amounts = [after if number >= change_at else BEFORE for number in snapshot_blocks(season, FIRST, P)]
        out.append(season_file(log, season, stored(season, *amounts), {}, claims))
        claims = out[-1]["claims"]
    return out


def of_alice(change_at: int, amount: int) -> list[str]:
    return [alpha(content)[ALICE.ss58_address] for content in seasons(change_at, {ALICE: amount, BOB: 100})]


def test_a_stake_change_in_the_first_block_of_a_season_counts_in_the_next():
    assert of_alice(FIRST + SEASON, 40) == ["100", "40", "40"]
    assert of_alice(FIRST + SEASON, 400) == ["100", "400", "400"]


def test_a_stake_change_in_the_last_block_of_a_season_counts_in_the_next_if_it_is_a_loss():
    """More stake has to be there at three snapshots, so it counts one season later: in this block it could be
    borrowed for a minute. One block later it is the first block of the next season."""
    last = FIRST + 2 * SEASON - 1
    assert of_alice(last, 40) == ["100", "40", "40"]
    assert of_alice(last, 400) == ["100", "100", "400"]
    assert of_alice(last + 1, 40) == ["100", "100", "40"]


def test_the_season_in_which_a_stake_changes_keeps_its_file():
    plain = seasons(NEVER, BEFORE)
    for after in ({ALICE: 40, BOB: 100}, {ALICE: 400, BOB: 100}, {BOB: 100}):
        for block in (FIRST + SEASON, FIRST + 2 * SEASON - 1):
            changed = seasons(block, after)
            assert dump("stakes", changed[0]) == dump("stakes", plain[0])
            assert changed[2] != plain[2]


@pytest.mark.parametrize("block", [FIRST + SEASON, FIRST + 2 * SEASON - 1])
def test_a_message_in_the_first_or_the_last_block_of_a_season_counts_from_the_next(block):
    plain = seasons(NEVER, BEFORE)
    changed = seasons(NEVER, BEFORE, ((block, message(ALICE, FIRST + SEASON, android=PPM)),))
    assert dump("stakes", changed[0]) == dump("stakes", plain[0])
    assert [content["support"]["android"] for content in changed] == ["0", "100", "100"]
    assert [content["claims"]["android"] for content in changed] == [0, 50_000, 100_000]


# --- STR-03, in the file: how stake lies in wallets ---


def test_splitting_stake_over_wallets_changes_neither_support_nor_claims():
    rng, keys, whole = random.Random(3), [Keypair.create_from_uri(f"//part{n}") for n in range(6)], 10**15
    for _ in range(100):
        cuts, other = sorted(rng.randrange(whole) for _ in keys[1:]), {BOB: rng.randrange(whole)}
        parts = {key: high - low for key, low, high in zip(keys, [0, *cuts], [*cuts, whole], strict=True)}
        native, weights = rng.randrange(PPM // 2), rng.randrange(PPM // 2)
        files = []
        for wallets in ({ALICE: whole}, parts):
            log = Log(NETWORK, P)
            for key in wallets:
                enter(log, FIRST, message(key, FIRST, native=native, weights=weights))
            files.append(season_file(log, 1, stored(1, wallets | other), {}, {}))
        assert all(files[0][key] == files[1][key] for key in ("claims", "support", "total"))


def test_moving_stake_between_own_wallets_never_gains():
    """Each part counts with its own smallest amount, and these add up to at most the smallest amount of the whole."""
    rng, totals = random.Random(4), []
    for _ in range(200):
        amounts = [{ALICE: rng.randrange(100), BOB: rng.randrange(100)} for _ in range(3)]
        split, whole = (
            season_file(Log(NETWORK, P), 1, stored(1, *of), {}, {})["total"]
            for of in (amounts, [{ALICE: sum(held.values())} for held in amounts])
        )
        totals.append((int(split), int(whole)))
    assert all(split <= whole for split, whole in totals)
    assert any(split < whole for split, whole in totals)


# --- STR-06: who asks for a domain and mines in it ---


def test_a_staker_who_mines_where_the_stake_points_is_marked():
    log = Log(NETWORK, P)
    enter(log, FIRST, message(ALICE, FIRST, native=PPM // 2, android=PPM // 2))
    enter(log, FIRST, message(BOB, FIRST, weights=PPM))
    bundles: list[dict[str, Any]] = [
        {"hotkey": "of alice", "domains": "nw"},  # she asks for native, and not for weights
        {"hotkey": "of bob", "domains": "an"},  # he asks for neither
        {"hotkey": "of carol", "domains": "anw"},  # she has stake and no preference
        {"hotkey": "of nobody", "domains": "a"},
        {"hotkey": "of alice too", "domains": None},  # still sealed
    ]
    owners = {"of alice": ALICE, "of alice too": ALICE, "of bob": BOB, "of carol": CAROL}
    miners = mining(bundles, {hotkey: key.ss58_address for hotkey, key in owners.items()})
    assert miners[ALICE.ss58_address] == {"native", "weights"}
    held = stored(1, {ALICE: 5, BOB: 5, CAROL: 5})
    content = season_file(log, 1, held, miners, {})
    marks = {row["coldkey"]: row["mines"] for row in content["rows"]}
    assert marks == {ALICE.ss58_address: ["native"], BOB.ss58_address: [], CAROL.ss58_address: []}
    # The mark informs and takes nothing away.
    assert content["claims"] == season_file(log, 1, held, {}, {})["claims"]


def test_the_mark_cannot_see_a_second_coldkey():
    """The limit that docs/formats.md names: who mines with one coldkey and holds the stake with another."""
    log = Log(NETWORK, P)
    enter(log, FIRST, message(ALICE, FIRST, native=PPM))
    miners = mining([{"hotkey": "h", "domains": "n"}], {"h": BOB.ss58_address})
    content = season_file(log, 1, stored(1, {ALICE: 5, BOB: 5}), miners, {})
    assert [row["mines"] for row in content["rows"]] == [[], []]
