"""The outbox against a chain of our own, and a publisher that is killed at every step (WGT-01)."""

import hashlib
import json
import multiprocessing
import os
import signal
import sqlite3
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from bittensor.sp_core import Keypair

from nomon.chain import Chain
from nomon.outbox import Outbox, Replies
from spec.codes import Refused
from spec.formats import digest, write_text
from spec.params import load
from tests.test_chain import BOB, LOST, NETWORK, NOW, ROUND, WALLET, Link, text

ONE = NETWORK | {"endpoints": ["a"]}
A, B, C = "1a" * 32, "2b" * 32, "3c" * 32
LISTS, TASKS, FOUND = write_text("l", 5, A, B), write_text("t", 5, C), write_text("s", 5, A)


@pytest.fixture
def link():
    return Link()


@pytest.fixture
def box(link, tmp_path):
    """While the outbox waits, a block becomes final."""
    return Outbox(tmp_path / "outbox.db", Chain(ONE, lambda _: link, lambda: NOW, lambda _: tick(link)), WALLET)


@pytest.mark.parametrize("other", ["genesis", "netuid", "hotkey", "unnamed"])
def test_an_outbox_serves_one_validator_on_one_subnet(box, tmp_path, other):
    assert box.commit(LISTS, 1_100)
    network, wallet = dict(box.chain.network), WALLET
    if other == "hotkey":
        wallet = SimpleNamespace(hotkey=Keypair.create_from_uri("//Other"))
    elif other == "unnamed":  # one that an older program wrote
        box.db.execute("DELETE FROM owner")
    else:
        network[other] = 999 if other == "netuid" else "0x" + "bb" * 32
    with pytest.raises(Refused, match="^W_KEY.*outbox"):
        Outbox(tmp_path / "outbox.db", Chain(network), wallet)


def tick(link):
    link.finalized_block += 1


def standing(link) -> list[str]:
    """The texts in the commitment of the hotkey, as a reader finds them at the finalized head."""
    reader = Chain(ONE, lambda _: link, lambda: NOW)
    (mine,) = [row for row in reader.commitments(reader.head()) if row["hotkey"] == BOB]
    return [bytes.fromhex(data).decode() for _, data, _ in mine["fields"]]


def rows(box) -> list[tuple]:
    return box.db.execute("SELECT key, state, block FROM outbox ORDER BY id").fetchall()


def states(box) -> list[str]:
    """Every state that is written from now on, in order."""
    seen, write = [], box._set
    box._set = lambda row, state, **columns: (seen.append(state), write(row, state, **columns))[1]
    return seen


# --- Texts ---


def test_the_texts_of_a_validator_are_always_written_together(box, link):
    """The chain keeps one commitment per hotkey. A text that is not written again is gone."""
    assert box.commit(LISTS, 2_000) == 1_003
    assert standing(link) == [LISTS]
    assert box.commit(FOUND, 2_000) == 1_006
    assert box.commit(TASKS, 2_000) == 1_009
    assert standing(link) == [LISTS, TASKS, FOUND]
    newer = write_text("l", 6, B, A)
    assert box.commit(newer, 2_000) == 1_012
    assert standing(link) == [newer, TASKS, FOUND]
    assert link.sent == [16, 16, 16, 16]
    assert [state for _, state, _ in rows(box)] == ["confirmed"] * 4


def test_nothing_else_is_kept_in_the_commitment(box, link):
    sealed = {"TimelockEncrypted": {"encrypted": "0xabcd", "reveal_round": ROUND}}
    link.rows.append((BOB, 990, [sealed, text(TASKS.encode()), text(b"something of a tool")]))
    box.commit(LISTS, 2_000)
    assert standing(link) == [LISTS, TASKS]


def test_the_same_text_is_sent_once_and_answers_the_same_in_every_life(box, link, tmp_path):
    assert box.commit(LISTS, 2_000) == box.commit(LISTS, 2_000) == 1_003
    again = Outbox(tmp_path / "outbox.db", box.chain, WALLET)
    assert again.commit(LISTS, 2_000) == 1_003
    assert link.sent == [16]


def test_a_text_that_stands_already_is_not_sent(box, link):
    """A publisher that lost its database finds its texts on chain."""
    link.rows.append((BOB, 990, [text(LISTS.encode())]))
    assert box.commit(LISTS, 2_000) == 990
    assert link.sent == []


def test_a_round_has_one_text_of_each_letter(box, link):
    """The first may be on chain. With both, nobody could say which one counts."""
    assert box.commit(TASKS, 2_000) == 1_003
    with pytest.raises(Refused, match="I_LIST"):
        box.commit(write_text("t", 5, A), 2_000)
    assert (standing(link), link.sent) == ([TASKS], [16])


@pytest.mark.parametrize("arrived", [False, True])
def test_what_an_earlier_life_sent_is_settled_before_another_text(box, link, tmp_path, arrived):
    def die(*_):
        raise KeyboardInterrupt

    box._read_back, link.lands = die, arrived
    with pytest.raises(KeyboardInterrupt):
        box.commit(LISTS, 2_000)
    assert [state for _, state, _ in rows(box)] == ["sending"]
    link.lands = True
    again = Outbox(tmp_path / "outbox.db", box.chain, WALLET)
    assert again.commit(TASKS, 2_000)
    assert [state for _, state, _ in rows(again)] == ["confirmed" if arrived else "planned", "confirmed"]
    assert standing(link) == ([LISTS, TASKS] if arrived else [TASKS])


@pytest.mark.parametrize("other", ["n1c|" + A, "n1r|n|" + A + "|" + BOB + "|https://example.org", "n2l|5|x", "hello"])
def test_only_the_texts_of_a_validator_are_taken(box, link, other):
    with pytest.raises(Refused, match="C_"):
        box.commit(other, 2_000)
    assert (rows(box), link.sent) == ([], [])


# --- The deadline ---


def test_a_text_is_never_sent_when_it_could_arrive_after_its_deadline(box, link):
    """A signature made at block 1,000 is good up to block 1,015."""
    assert box.commit(LISTS, 1_014) is None
    assert (link.sent, rows(box)) == ([], [(LISTS, "failed", None)])
    assert box.commit(LISTS, 2_000) is None  # the deadline of the first call counts, and what failed stays failed
    assert box.commit(TASKS, 1_015) == 1_003


def test_a_text_that_stands_since_a_block_after_its_deadline_was_not_in_time(box, link):
    """It is on chain, but late. A late list is never taken for one that came in time."""
    link.rows.append((BOB, 990, [text(LISTS.encode())]))
    assert box.commit(LISTS, 989) is None
    assert link.sent == []


def test_a_second_try_is_not_made_after_the_deadline(box, link):
    link.lands, link.answer = False, OSError("no route")
    with pytest.raises(Refused, match="I_CHAIN"):
        box.commit(LISTS, 1_029)
    link.lands, link.answer = True, None
    assert box.commit(LISTS, 1_029) is None
    assert (link.sent, rows(box)) == ([16], [(LISTS, "failed", None)])


# --- Answers that are lost ---


@pytest.mark.parametrize("answer", LOST)
def test_a_lost_answer_is_read_back_and_nothing_is_sent_again(box, link, answer):
    link.answer = answer
    seen = states(box)
    assert box.commit(LISTS, 2_000) == 1_003
    assert (seen, link.sent) == (["sending", "unknown", "confirmed"], [16])


@pytest.mark.parametrize("answer", LOST)
def test_a_text_is_sent_again_only_when_the_first_signature_is_void(box, link, answer):
    link.lands, link.answer = False, answer
    seen = states(box)
    with pytest.raises(Refused, match="I_CHAIN"):
        box.commit(LISTS, 2_000)
    assert (seen, link.sent, link.finalized_block) == (["sending", "unknown", "planned"], [16], 1_015)
    link.lands, link.answer = True, None
    assert box.commit(LISTS, 2_000) == 1_018
    assert (seen[3:], link.sent) == (["sending", "confirmed"], [16, 16])


def test_what_the_chain_refuses_is_tried_again_until_the_deadline(box, link):
    """A full allowance of this tempo is free again in the next one. Only the deadline ends a text."""
    link.lands = False
    link.answer = SimpleNamespace(success=False, message="SpaceLimitExceeded", data={})
    with pytest.raises(Refused, match="I_CHAIN: .*SpaceLimitExceeded"):
        box.commit(LISTS, 2_000)
    assert [state for _, state, _ in rows(box)] == ["planned"]
    link.lands, link.answer = True, None
    assert box.commit(LISTS, 2_000) == 1_003


def test_an_endpoint_that_is_behind_our_last_block_is_not_asked_what_stands(box, link):
    """It would show the commitment without our last text, and the next one would be written without it."""
    assert box.commit(LISTS, 2_000) == 1_003
    link.finalized_block = 1_002
    with pytest.raises(Refused, match="I_CHAIN"):
        box.commit(TASKS, 2_000)
    assert link.sent == [16]
    link.finalized_block = 1_003
    box.commit(TASKS, 2_000)
    assert standing(link) == [LISTS, TASKS]


# --- Signatures ---


@pytest.fixture
def signer(box):
    box.wallet = SimpleNamespace(hotkey=Keypair.create_from_uri("//Alice"))
    return Keypair(ss58_address=box.wallet.hotkey.ss58_address)  # what a reader has: the address alone


def test_a_round_is_signed_once_and_everybody_can_check_it(box, signer, tmp_path):
    data = b'{"round":5}'
    signature = box.sign(data)
    assert len(signature) == 128
    assert signer.verify(bytes.fromhex(digest("round", data)), bytes.fromhex(signature))
    # The hotkey signs the same bytes differently each time. A file that was published must not change.
    assert box.wallet.hotkey.sign(b"x") != box.wallet.hotkey.sign(b"x")
    again = Outbox(tmp_path / "outbox.db", box.chain, WALLET)
    again.wallet = box.wallet
    assert box.sign(data) == again.sign(data) == signature
    assert box.sign(b'{"round":6}') != signature


def test_a_caller_cannot_choose_the_bytes_that_are_signed(box, signer):
    """A call of the hotkey that is longer than 256 bytes is signed through its BLAKE2b hash: 32 bytes. A signer that
    takes 32 bytes from its caller signs such a call, for instance weights that the caller likes."""
    call = b"a call of the hotkey with all that belongs to it" * 6
    wanted = hashlib.blake2b(call, digest_size=32).digest()
    signature = bytes.fromhex(box.sign(wanted))
    assert not signer.verify(wanted, signature)
    assert signer.verify(bytes.fromhex(digest("round", wanted)), signature)


def test_the_engine_takes_only_the_signature_of_these_bytes(box, signer, tmp_path):
    data = (Path(__file__).parent / "rounds/localnet/3/round.json").read_bytes()
    reader = Replies(tmp_path, SimpleNamespace(p=load("localnet"), validator_hotkey=signer.ss58_address))
    (tmp_path / "3").mkdir()
    (tmp_path / "3/round.sig").write_text(signature := box.sign(data))
    assert reader.sign(data) == signature
    (tmp_path / "3/round.sig").write_text(box.sign(b'{"round":3}'))
    with pytest.raises(Refused, match="signed a different round"):
        reader.sign(data)


# --- Power cuts and kills ---


def test_what_is_written_stays_written(box, tmp_path):
    assert box.db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    assert box.db.execute("PRAGMA synchronous").fetchone() == (2,)  # full
    box.commit(LISTS, 2_000)
    other = sqlite3.connect(tmp_path / "outbox.db")  # not through the connection that wrote
    assert other.execute("SELECT state FROM outbox").fetchall() == [("confirmed",)]


class FileLink(Link):
    """An endpoint whose chain outlives the process that talks to it."""

    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        if path.exists():
            saved = json.loads(path.read_text())
            self.finalized_block, self.sent, self.rows = saved["final"], saved["sent"], saved["rows"]

    def save(self):
        saved = {"final": self.finalized_block, "sent": self.sent, "rows": self.rows}
        self.path.with_suffix(".new").write_text(json.dumps(saved))
        os.replace(self.path.with_suffix(".new"), self.path)

    def broadcast(self, unsigned):
        super().broadcast(unsigned)
        self.save()
        self.left()

    def left(self):
        """The moment at which a signature is on its way and no block holds it yet."""

    def submit_signature(self, unsigned, signature):
        result = super().submit_signature(unsigned, signature)
        self.save()
        return result

    def wait(self, _):
        self.finalized_block += 1
        self.save()


def life(folder: Path, texts: list[str], kill_at: int | None) -> None:
    """One life of the publisher. It does all that it is asked, unless it is killed at the step `kill_at`. A step is
    the moment before or after a state is written, a call of the outbox, or a signature that is handed to the
    endpoint, and the moment in between at which the signature has left and is in no block yet."""
    link, steps = FileLink(folder / "chain.json"), count()

    def step():
        if next(steps) == kill_at:
            os.kill(os.getpid(), signal.SIGKILL)

    def stepping(call):
        def wrapped(*args, **kwargs):
            step()
            result = call(*args, **kwargs)
            step()
            return result

        return wrapped

    box: Any = Outbox(folder / "outbox.db", Chain(ONE, lambda _: link, lambda: NOW, link.wait), WALLET)
    link.left, link.submit_signature = step, stepping(link.submit_signature)
    box._set, commit, sign = stepping(box._set), stepping(box.commit), stepping(box.sign)
    for one in texts:
        while True:
            try:
                assert commit(one, 2_000) is not None
            except Refused:  # not yet
                continue
            break
    sign(b"{}")


def lives(folder: Path, texts: list[str], kills: tuple[int, ...]) -> bool:
    """Start the publisher once for every step in `kills`, to be killed there, and once more to finish. False: a life
    that was to be killed came to its end, because it has fewer steps."""
    folder.mkdir()
    for kill_at in (*kills, None):
        process = multiprocessing.get_context("fork").Process(target=life, args=(folder, texts, kill_at))
        process.start()
        process.join()
        if process.exitcode == 0 and kill_at is not None:
            return False
        assert process.exitcode == (0 if kill_at is None else -signal.SIGKILL)
    return True


def check(folder: Path, texts: list[str]) -> None:
    link = FileLink(folder / "chain.json")
    assert link.sent == [16] * len(texts), "one signature for each text, in all lives together"
    assert standing(link) == texts
    done = sqlite3.connect(folder / "outbox.db").execute("SELECT kind, key, state FROM outbox ORDER BY id").fetchall()
    assert done == [*(("commit", one, "confirmed") for one in texts), ("sign", digest("round", b"{}"), "confirmed")]


@pytest.mark.parametrize(("texts", "kills"), [([LISTS, TASKS, FOUND], 1), ([LISTS], 2)])
def test_a_publisher_that_is_killed_at_any_step_loses_nothing_and_sends_nothing_twice(tmp_path, texts, kills):
    """Killed once at every step while it writes three texts and signs a round. For one text also killed a second
    time at every step of the life that picks up the pieces, which is the only one where `unknown` is written."""

    def all_lives(kills_so_far: tuple[int, ...], depth: int) -> int:
        tried = 0
        for step in count():
            folder = tmp_path / "-".join(map(str, (*kills_so_far, step)))
            if not lives(folder, texts, (*kills_so_far, step)):
                return tried
            check(folder, texts)
            tried += 1 + (all_lives((*kills_so_far, step), depth - 1) if depth > 1 else 0)
        return tried

    assert all_lives((), kills) >= 9 * len(texts) + 2  # nine steps for each text, two for the signature
