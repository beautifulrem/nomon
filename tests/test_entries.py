import hashlib
import random

import pytest

from spec.codes import Refused
from spec.entries import (
    cutoff_block,
    drand_round_at,
    drand_time,
    enter,
    is_entry,
    is_reveal,
    licensed,
    open_claim,
    place,
    round_of,
    season,
    starts,
)
from spec.formats import tagged, write_text
from spec.params import load, names

P = load("testnet")
FIRST, BLOCK_SECONDS = 8_740_000, 12
CUTOFF_TIME = 1_798_300_002  # exactly the moment of a drand round
SEAL = P["sealed_rounds"] * P["round_blocks"] * BLOCK_SECONDS
HASH = "ab" * 32
HOTKEY = "5FEcjV2ajPK2aeBy6xmQAWqViMX3sD7xixqS46yP8c7L8pHZ"
OTHER = "5HVzgSQboUhPe2ZceVRg3PkaNhFGG1j6KdXfBvGewxWu6jHp"
CLAIM = write_text("r", "nw", HASH, HOTKEY, "https://example.org/codec/7")


def refused(code, call, *args, **more):
    with pytest.raises(Refused) as e:
        call(*args, **more)
    assert e.value.code == code


def raw(text):
    return ["raw", text.encode().hex(), None]


# --- Clock ---


def test_a_commitment_belongs_to_the_first_cutoff_after_its_block():
    for n in (0, 1, 17):
        cutoff = cutoff_block(n, FIRST, P)
        assert round_of(cutoff - 1, FIRST, P) == n
        assert round_of(cutoff, FIRST, P) == n + 1
        assert round_of(cutoff + 1, FIRST, P) == n + 1
    assert round_of(1, FIRST, P) == 0
    assert cutoff_block(0, FIRST, P) == FIRST


def test_seasons():
    n = P["season_rounds"]
    assert [season(r, P) for r in (0, n - 1, n, 2 * n - 1, 2 * n)] == [0, 0, 1, 1, 2]


def test_time_of_a_drand_round():
    assert drand_time(1) == 1_692_803_367
    assert drand_time(35_102_111) == 1_692_803_367 + 3 * 35_102_110
    assert [drand_round_at(drand_time(7) + seconds) for seconds in (-1, 0, 1, 3, 4)] == [7, 7, 8, 8, 9]


# --- Commitment ---


def judged(fields, registered=True, entered=False):
    enter(fields, registered, entered, CUTOFF_TIME, BLOCK_SECONDS, P)


def sealed(moment):
    return [["sealed", "00", drand_round_at(moment)]]


def test_a_seal_that_keeps_until_the_tasks_are_known_is_an_entry():
    judged(sealed(CUTOFF_TIME + SEAL))
    judged(sealed(CUTOFF_TIME + 100 * SEAL))  # too late is seen at the opening


def test_a_seal_that_opens_sooner_is_refused():
    refused("C_EARLY", judged, sealed(CUTOFF_TIME + SEAL - 3))
    refused("C_EARLY", judged, [["sealed", "00", 1]])


@pytest.mark.parametrize(
    "fields",
    [[], [raw(CLAIM)], [raw("hello")], [["other", "", None]], sealed(CUTOFF_TIME + SEAL) * 2],
)
def test_everything_but_one_seal_is_refused(fields):
    refused("C_FORMAT", judged, fields)


def test_a_hotkey_needs_a_place_and_has_one_entry_per_season():
    good, early = sealed(CUTOFF_TIME + SEAL), sealed(CUTOFF_TIME)
    refused("C_UNREGISTERED", judged, good, registered=False)
    refused("C_SECOND", judged, good, entered=True)
    # A second entry is not counted in its season (`NO_ENTRY` in spec/records.py), so this reason comes first.
    refused("C_SECOND", judged, early, entered=True)


def test_the_texts_of_a_validator_are_not_an_entry():
    texts = [raw(write_text("l", 17, HASH, HASH)), raw(write_text("t", 17, HASH)), raw(write_text("s", 17, HASH))]
    assert not is_entry(texts)
    assert not is_entry(texts[:1])
    assert is_entry([*texts, raw("hello")])
    assert is_entry([raw(CLAIM)])
    assert is_entry([])
    assert is_entry([["raw", "ff", None]])
    assert is_entry(sealed(CUTOFF_TIME))


# --- Opening ---


def opened(content, opens=CUTOFF_TIME, hotkey=HOTKEY):
    return open_claim(content, drand_round_at(opens), CUTOFF_TIME, hotkey)


def test_a_claim_opens():
    assert opened(CLAIM.encode()) == ("r", "nw", HASH, HOTKEY, "https://example.org/codec/7")


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (None, "C_FORMAT"),
        (b"\xff", "C_FORMAT"),
        (b"", "C_FORMAT"),
        (CLAIM.encode() + b"\n", "C_FORMAT"),
        (write_text("t", 1, HASH).encode(), "C_FORMAT"),
        (b"n2" + CLAIM.encode()[2:], "C_VERSION"),
        (b"n2t|17|" + HASH.encode(), "C_VERSION"),
        (CLAIM.replace(HOTKEY, OTHER).encode(), "C_MISMATCH"),
    ],
)
def test_a_wrong_claim_is_refused(content, code):
    refused(code, opened, content)


def test_a_claim_that_opens_after_the_last_moment_is_late_whatever_it_says():
    refused("C_LATE", opened, CLAIM.encode(), opens=CUTOFF_TIME + 3)
    refused("C_LATE", opened, None, opens=CUTOFF_TIME + 3)


# --- Hash-first mode (time_lock = 0, X12 fallback) ---

HASH_FIRST = P | {"time_lock": 0}
CLAIM_SHA = hashlib.sha256(CLAIM.encode()).hexdigest()
COMMIT_HASH_TEXT = write_text("c", CLAIM_SHA)
OPENING_CUTOFF = FIRST + P["sealed_rounds"] * P["round_blocks"]


def test_hash_first_cutoff_accepts_only_one_claim_hash():
    assert P["time_lock"] == 1
    enter([raw(COMMIT_HASH_TEXT)], True, False, CUTOFF_TIME, BLOCK_SECONDS, HASH_FIRST)
    refused("C_UNREGISTERED", enter, [raw(COMMIT_HASH_TEXT)], False, False, CUTOFF_TIME, BLOCK_SECONDS, HASH_FIRST)
    refused("C_SECOND", enter, [raw(COMMIT_HASH_TEXT)], True, True, CUTOFF_TIME, BLOCK_SECONDS, HASH_FIRST)
    refused("C_EARLY", enter, [raw(CLAIM)], True, False, CUTOFF_TIME, BLOCK_SECONDS, HASH_FIRST)
    refused("C_VERSION", enter, [raw(f"n2c|{CLAIM_SHA}")], True, False, CUTOFF_TIME, BLOCK_SECONDS, HASH_FIRST)
    for bad in (
        [],
        sealed(CUTOFF_TIME + SEAL),
        [raw(COMMIT_HASH_TEXT)] * 2,
        [raw(write_text("t", 1, HASH))],
        [["raw", "ff", None]],
    ):
        refused("C_FORMAT", enter, bad, True, False, CUTOFF_TIME, BLOCK_SECONDS, HASH_FIRST)


def test_hash_first_opening_checks_window_format_version_hash_and_hotkey():
    def reveal(content, block=OPENING_CUTOFF, expected=CLAIM_SHA, who=HOTKEY):
        return open_claim(
            content,
            0,
            0,
            who,
            HASH_FIRST,
            claim_hash=expected,
            reveal_block=block,
            opening_cutoff=OPENING_CUTOFF,
        )

    assert reveal(CLAIM.encode(), block=OPENING_CUTOFF) == ("r", "nw", HASH, HOTKEY, "https://example.org/codec/7")
    assert reveal(CLAIM.encode(), block=OPENING_CUTOFF + P["open_blocks"])[0] == "r"

    refused("C_EARLY", reveal, CLAIM.encode(), block=OPENING_CUTOFF - 1)
    refused("C_LATE", reveal, CLAIM.encode(), block=OPENING_CUTOFF + P["open_blocks"] + 1)
    refused("C_LATE", reveal, None, block=None)
    refused("C_FORMAT", reveal, None, block=OPENING_CUTOFF)
    refused("C_FORMAT", reveal, b"\xff", block=OPENING_CUTOFF)
    refused("C_FORMAT", reveal, COMMIT_HASH_TEXT.encode(), block=OPENING_CUTOFF)
    refused("C_VERSION", reveal, b"n2" + CLAIM.encode()[2:], block=OPENING_CUTOFF)
    other_claim = write_text("r", "nw", HASH, HOTKEY, "https://example.org/codec/8").encode()
    refused("C_MISMATCH", reveal, other_claim, block=OPENING_CUTOFF)
    other_key_claim = write_text("r", "nw", HASH, OTHER, "https://example.org/codec/7")
    refused(
        "C_MISMATCH",
        reveal,
        other_key_claim.encode(),
        block=OPENING_CUTOFF,
        expected=hashlib.sha256(other_key_claim.encode()).hexdigest(),
    )

    assert is_reveal([raw(CLAIM)], CLAIM_SHA)
    assert not is_reveal([raw(other_claim.decode())], CLAIM_SHA)
    assert not is_reveal([raw(COMMIT_HASH_TEXT)], CLAIM_SHA)
    assert not is_reveal(sealed(CUTOFF_TIME + SEAL), CLAIM_SHA)
    assert not is_reveal([["raw", "not-hex!", None]], CLAIM_SHA)
    assert not is_reveal([["raw", "ff", None]], CLAIM_SHA)


# --- Licence of a bundle ---


def test_a_bundle_under_a_listed_licence_with_its_text_is_admitted():
    for licence in names("licences"):
        licensed(licence, 1)
    licensed("Apache-2.0", P["max_manifest_bytes"])


@pytest.mark.parametrize(
    ("licence", "text_bytes"),
    [
        ("GPL-3.0-only", 35_149),
        ("apache-2.0", 11_357),
        ("MIT OR Apache-2.0", 11_357),
        ("", 11_357),
        ("MIT", 0),
        ("MIT", None),
    ],
)
def test_another_licence_or_one_without_its_text_is_refused(licence, text_bytes):
    refused("B_LICENCE", licensed, licence, text_bytes)


# --- Order and queue ---


def entry(hotkey, block, cutoff_round=0):
    return {"hotkey": hotkey, "block": block, "cutoff_round": cutoff_round, "entry": f"{hotkey}:{block}"}


def test_entries_come_in_the_order_of_their_commitments_and_ours_last():
    rows = [entry("c", 10), entry("a", 10), entry("b", 9), entry("team2", 1), entry("team1", 2), entry("d", 11, 1)]
    hashes = {0: "11" * 32, 1: "22" * 32}
    want = ["b", *sorted("ac", key=lambda k: tagged("tie", hashes[0], k)), "d", "team1", "team2"]
    for _ in range(10):
        random.shuffle(rows)
        rows.sort(key=lambda row: place(row, hashes[row["cutoff_round"]], ["team1", "team2"]))
        assert [row["hotkey"] for row in rows] == want


MIB = 1 << 20
ROUND = {"native": 1700 * MIB, "android": 800 * MIB, "weights": 400 * MIB}


def run(queue, *, running=(), holders=(), growing=(), sealed_bytes=None, round_bytes=ROUND):
    """`holders` are the domains with a record holder beside the start line; in `growing` the one before it runs too."""
    past = {(e, d): (sealed_bytes or {}).get(e, 3 * ROUND[d]) for e, d in queue}
    codecs = {d: 1 + (d in holders) + (d in growing) for d in ROUND}
    return starts(queue, list(running), codecs, round_bytes, past, P)


def test_everybody_starts_while_there_is_room():
    queue = [("a", "weights"), ("b", "android"), ("c", "native")]
    assert run(queue) == queue


def test_who_does_not_fit_waits_and_holds_up_only_the_own_domain():
    room = P["max_run_bytes"] - sum(ROUND.values())  # beside the three start lines
    queue = [("big", "native"), ("next", "native"), ("other", "weights")]
    assert run(queue, sealed_bytes={"big": room, "next": 0, "other": 0}) == [("other", "weights")]
    assert run(queue, sealed_bytes={"big": room - ROUND["native"], "next": 0, "other": 0}) == [("big", "native")]


def test_running_entries_and_holders_count_and_go_on():
    many = [(str(i), "native") for i in range(20)]  # above the bound already
    assert run([("a", "weights")], running=many) == []
    fits = (P["max_run_bytes"] - sum(ROUND.values())) // ROUND["weights"]
    full = [(str(i), "weights") for i in range(fits - 1)]
    assert run([("a", "weights")], running=full, sealed_bytes={"a": 0}) == [("a", "weights")]
    assert run([("a", "weights")], running=full, sealed_bytes={"a": 0}, holders=["native"]) == []
    # The holder of a small domain fits. The one before it, which runs while the holder's pay grows, is one too many.
    fewer = full[: -ROUND["android"] // ROUND["weights"]]
    assert run([("a", "weights")], running=fewer, sealed_bytes={"a": 0}, holders=["android"]) == [("a", "weights")]
    assert run([("a", "weights")], running=fewer, sealed_bytes={"a": 0}, holders=["android"], growing=["android"]) == []


def test_if_nothing_else_runs_the_first_starts_anyway():
    huge = dict.fromkeys("ab", P["max_run_bytes"])
    assert run([("a", "native"), ("b", "weights")], sealed_bytes=huge) == [("a", "native")]
    assert run([("a", "native"), ("b", "weights")], sealed_bytes=huge, running=[("c", "android")]) == []


def test_a_domain_without_tasks_starts_nobody():
    quiet = ROUND | {"android": 0}
    assert run([("a", "android"), ("b", "weights")], round_bytes=quiet) == [("b", "weights")]
    assert run([("a", "android")], round_bytes=quiet) == []


def test_random_queues_keep_order_and_room():
    rng = random.Random(3)
    for _ in range(300):
        queue = [(str(i), rng.choice(list(ROUND))) for i in range(rng.randrange(12))]
        past = {e: rng.randrange(9000 * MIB) for e, _ in queue}
        got = run(queue, sealed_bytes=past)
        assert got == [pair for pair in queue if pair in got]
        for domain in ROUND:  # nobody overtakes inside a domain
            mine = [pair for pair in queue if pair[1] == domain]
            assert [pair for pair in got if pair[1] == domain] == mine[: len([p for p in got if p[1] == domain])]
        load = sum(ROUND.values()) + sum(ROUND[d] + past[e] for e, d in got)
        assert load <= P["max_run_bytes"] or len(got) == 1
        assert got or not queue
