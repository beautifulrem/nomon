from types import SimpleNamespace
from typing import Any

import bittensor as bt
import pytest

from nomon import chain
from nomon.chain import Block, Chain, drand, open_seal, seal
from spec.codes import Refused
from spec.entries import drand_round_at

NOW, GENESIS = 1_798_300_000, "0x" + "8f" * 32
ALICE = "5FEcjV2ajPK2aeBy6xmQAWqViMX3sD7xixqS46yP8c7L8pHZ"
BOB = "5HVzgSQboUhPe2ZceVRg3PkaNhFGG1j6KdXfBvGewxWu6jHp"
GONE = "5DFwbqZ2Z8dXSCHVDdXoAF5z3WV52khR4KBqPGfzcLSVxpN9"  # committed, but registered no longer
P = {"round_blocks": 100}
# A drand round of the past and its published signature.
ROUND = 35_102_111
SIGNATURE = "aab447b73e027756872c7d074707d3cfeae65749b2fe147f407a27bb7236ef602ae86d483dcf24e6382bfce52dbfa81e"


def text(data: bytes) -> dict:
    return {"Raw" + str(len(data)): "0x" + data.hex()}


def shown(data: bytes) -> str:
    """Bytes of any length as the SDK shows them: as text if they are UTF-8, else as 0x and hex digits. The SDK shows
    text that begins with 0x as hex digits too; no test here sends such a field."""
    try:
        return data.decode()
    except UnicodeDecodeError:
        return "0x" + data.hex()


class Link:
    """One endpoint, in the shapes in which the SDK shows the pallets. Block n has the hash n and is 12 seconds old."""

    def __init__(self):
        self.genesis, self.finalized_block, self.delay = GENESIS, 1_000, 0
        self.fork = 10_000  # from this block on, the endpoint follows another chain
        self.keys = [ALICE, BOB]
        self.rows = [(ALICE, 950, [text(b"one")]), (GONE, 960, ["ResetBondsFlag"])]
        self.missing: set[str] = set()  # left out of lists, as by a page that got lost
        self.pulses = {ROUND: {"signature": "0x" + SIGNATURE}}
        self.sent: list[int] = []  # how many blocks each signature was good for
        self.lands = True  # whether a signature that was sent gets into a block
        self.answer: Any = None  # what the endpoint says after it has sent: an error to raise, or a result

    def query(self, item, params=(), block=None):
        """Without a block, an endpoint answers at its own newest one."""
        block = self.block if block is None else block
        if block > self.block:
            raise bt.ChainError(f"no block at height {block}")
        if item == ("System", "BlockHash"):
            return self.genesis
        if item == ("System", "ParentHash"):
            return f"0x{block - 1:064x}" if block <= self.fork else f"0xf{block - 1:063x}"
        if item == ("Timestamp", "Now"):
            return (NOW - self.delay - 12 * (1_000 - block)) * 1_000
        if item == ("SubtensorModule", "SubnetworkN"):
            return len(self.keys)
        if item == ("Drand", "Pulses"):
            return self.pulses.get(*params)
        raise AssertionError(item)

    def _standing(self, block):
        return {
            hotkey: {"block": at, "info": {"fields": fields}} for hotkey, at, fields in self.rows if at <= block
        }  # a later row replaces an earlier one, as on chain

    @property
    def block(self):
        return self.finalized_block + 2

    def prepare_call(self, call, address, period):
        assert (call.function, call.params["netuid"]) == ("set_commitment", 7)
        era = {"period": period, "current": self.finalized_block}
        return SimpleNamespace(call=call, address=address, era=era, payload=b"to sign")

    def submit_signature(self, unsigned, signature):
        """An endpoint that answers does so when the block is final. Its result names no extrinsic: the SDK does not
        always know one, and nothing may depend on it."""
        assert signature == b"signed: to sign"
        self.broadcast(unsigned)
        if isinstance(self.answer, Exception):
            raise self.answer
        if self.answer:
            return self.answer
        self.finalized_block += 3
        return SimpleNamespace(success=True, message="Success", data={}, extrinsic_id=None)

    def broadcast(self, unsigned):
        """The signature leaves. If it lands, then in the third block from here, which is not final yet."""
        self.sent.append(unsigned.era["period"])
        if self.lands:
            fields = [
                {name: {**value, "encrypted": shown(value["encrypted"])}}
                if name == "TimelockEncrypted"
                else {name: shown(value) if name == "BigRaw" else "0x" + value.hex()}
                for field in unsigned.call.params["info"]["fields"]
                for name, value in field.items()
            ]
            self.rows.append((unsigned.address, self.finalized_block + 3, fields))

    def query_map(self, item, params, block):
        return [row for row in self._standing(block).items() if row[0] not in self.missing]

    def query_batch(self, item, params, block):
        if item == ("SubtensorModule", "Keys"):
            return [self.keys[uid] for _, uid in params]
        return [self._standing(block).get(hotkey) for _, hotkey in params]


@pytest.fixture
def links():
    return {"a": Link(), "b": Link()}


NETWORK = {"genesis": GENESIS, "netuid": 7, "endpoints": ["a", "b"], "first_cutoff": 900, "block_seconds": 12}


@pytest.fixture
def reader(links):
    return Chain(NETWORK, connect=links.__getitem__, clock=lambda: NOW)


def at(number: int) -> Block:
    """A block as a round record names it, without asking anybody."""
    return Block(number, f"{number:064x}", NOW - 12 * (1_000 - number))


def refused(call, *args):
    with pytest.raises(Refused) as e:
        call(*args)
    assert e.value.code == "I_CHAIN"


# --- Which endpoint is heard ---


def test_the_head_is_the_newest_block_that_is_final_everywhere(reader, links):
    links["b"].finalized_block = 998
    assert reader.head() == at(998) == Block(998, f"{998:064x}", NOW - 24)


def test_a_block_that_is_not_final_is_refused(reader, links):
    """Blocks 1,001 and 1,002 exist and can still be replaced."""
    assert links["a"].query(("System", "ParentHash"), block=1_002)
    refused(reader.block, 1_001)
    for read in (reader.hotkeys, reader.commitments):
        refused(read, at(1_001))
    links["b"].finalized_block = 1_001  # final for one endpoint is final
    assert reader.block(1_001) == at(1_001)
    assert reader.hotkeys(at(1_001)) == [ALICE, BOB]


def test_endpoints_that_differ_in_a_finalized_hash_are_refused(reader, links):
    links["b"].fork = 990
    assert reader.block(989) == at(989)
    refused(reader.block, 990)
    refused(reader.head)


def test_a_block_with_another_hash_than_the_stored_one_is_refused(reader, links):
    assert reader.block(999, f"{999:064x}") == at(999)
    refused(reader.block, 999, f"{998:064x}")
    for link in links.values():
        link.fork = 990  # both endpoints agree, on another chain than the one that the hash was stored from
    refused(reader.block, 999, f"{999:064x}")
    for read in (reader.hotkeys, reader.commitments):
        refused(read, at(999))


def test_a_stale_head_is_refused_and_the_other_endpoint_serves(reader, links):
    links["a"].finalized_block = 950  # 600 seconds old, which is still a view of the present
    assert reader.head().number == 950
    links["a"].finalized_block = 949  # 612 seconds old
    alone = Chain(NETWORK | {"endpoints": ["a"]}, connect=links.__getitem__, clock=lambda: NOW)
    with pytest.raises(Refused, match="^I_CHAIN: a: I_CHAIN: block 949 is old$"):
        alone.head()
    assert reader.head().number == 1_000
    links["b"].finalized_block = 949
    with pytest.raises(Refused, match="^I_CHAIN: a: I_CHAIN: block 949 is old; b: I_CHAIN: block 949 is old$"):
        reader.head()


def test_another_chain_is_refused(reader, links):
    links["a"].genesis = "0x" + "00" * 32
    links["a"].keys = []
    assert reader.hotkeys(at(1_000)) == [ALICE, BOB]
    reader.links.clear()
    links["b"].genesis = "0x" + "00" * 32
    refused(reader.hotkeys, at(1_000))


@pytest.mark.parametrize("error", [bt.RpcConnectionError("gone"), OSError("no route"), TimeoutError()])
def test_an_endpoint_that_is_down_is_left_out_and_tried_again(reader, links, error):
    calls = []

    def connect(url):
        calls.append(url)
        if url == "a" and len(calls) == 1:
            raise error
        return links[url]

    reader.connect = connect
    assert reader.hotkeys(at(1_000)) == [ALICE, BOB]
    assert reader.hotkeys(at(1_000)) == [ALICE, BOB]
    assert calls == ["a", "b", "a"]


def test_endpoints_that_contradict_each_other_are_refused(reader, links):
    links["b"].keys = [BOB, ALICE]
    refused(reader.hotkeys, at(1_000))


def a_key_too_few(link):
    whole = link.query_batch
    link.query_batch = lambda *asked, **where: whole(*asked, **where)[:-1]


def a_key_that_is_empty(link):
    link.keys = [ALICE, None]


@pytest.mark.parametrize("lose", [a_key_too_few, a_key_that_is_empty])
def test_hotkeys_of_which_a_part_is_missing_are_refused(reader, links, lose):
    """An answer with fewer keys than the subnet has UIDs, or with a hole in it, is no list of the hotkeys. Two
    endpoints that lose the same part would agree on what is left."""
    lose(links["a"])
    assert reader.hotkeys(at(1_000)) == [ALICE, BOB]  # the other endpoint has all of them
    lose(links["b"])
    refused(reader.hotkeys, at(1_000))


# --- Commitments ---


STANDING = [
    {"hotkey": GONE, "block": 960, "fields": [["other", "", None]]},
    {"hotkey": ALICE, "block": 950, "fields": [["raw", b"one".hex(), None]]},
]


def test_two_endpoints_give_the_same_list_at_one_block(reader, links):
    links["b"].rows.reverse()
    assert reader.commitments(at(1_000)) == STANDING


def test_two_readers_at_one_stored_hash_get_the_same_list(reader, links):
    """The first reader fixes the cutoff block of round 1 and writes number and hash into the round record. The second
    one comes later, to an endpoint of its own, where every hotkey has written something new since."""
    cutoff = reader.block(1_000)
    record = {"cutoff_block": cutoff.number, "cutoff_hash": cutoff.hash}
    first = reader.entries(cutoff, P)

    later = Link()
    later.finalized_block = 1_500
    later.rows += [(ALICE, 1_000, [text(b"too late")]), (GONE, 1_200, [text(b"new")]), (BOB, 1_300, [text(b"new")])]
    second = Chain(NETWORK | {"endpoints": ["c"]}, connect=lambda _: later, clock=lambda: NOW + 12 * 500)
    same = second.block(record["cutoff_block"], record["cutoff_hash"])
    assert (same, second.entries(same, P)) == (cutoff, first)
    assert first == STANDING

    later.fork = 990  # an endpoint whose chain parted before the cutoff has another list, and may not give it
    refused(second.entries, cutoff, P)


def test_a_list_that_ends_too_early_is_refused(reader, links):
    links["a"].missing = {ALICE}
    assert len(reader.commitments(at(1_000))) == 2  # the other endpoint has the whole list
    links["b"].missing = {ALICE}
    refused(reader.commitments, at(1_000))


def test_every_kind_of_field_is_read(reader, links):
    sealed = {"TimelockEncrypted": {"encrypted": "0xabcd", "reveal_round": ROUND}}
    for link in links.values():
        link.rows = [(ALICE, 1, [{"BigRaw": "0x0102"}, sealed, "None", {"Sha256": "0xff"}])]
    assert reader.commitments(at(1_000))[0]["fields"] == [
        ["raw", "0102", None],
        ["sealed", "abcd", ROUND],
        ["other", "", None],
        ["other", "", None],
    ]


def test_bytes_are_read_in_every_form_in_which_the_sdk_shows_them(reader, links):
    """Seen on testnet: a field of fixed length comes as 0x and hex digits, also when it is text, and an empty one as
    an empty list. A field of any length comes as text when its bytes are UTF-8 and do not begin with 0x."""
    forms = [
        ({"Raw4": "0x74657374"}, b"test"),
        ({"Raw0": []}, b""),
        ({"BigRaw": "n1l|5|ab"}, b"n1l|5|ab"),
        ({"BigRaw": "0xff00"}, b"\xff\x00"),
        ({"BigRaw": "0x123"}, b"0x123"),  # no bytes are written with an odd number of digits, so this is text
        ({"BigRaw": "0xab  cd"}, b"0xab  cd"),  # nor with a gap between them, nor with capital letters
        ({"BigRaw": "0xAB"}, b"0xAB"),
        ({"BigRaw": "0xzz"}, b"0xzz"),
        ({"TimelockEncrypted": {"encrypted": "text", "reveal_round": ROUND}}, b"text"),
    ]
    for link in links.values():
        link.rows = [(ALICE, 1, [form for form, _ in forms])]
    assert [bytes.fromhex(data) for _, data, _ in reader.commitments(at(1_000))[0]["fields"]] == [b for _, b in forms]


def test_text_that_looks_like_hex_digits_is_read_as_the_bytes_they_spell(reader, links):
    """The SDK shows the six letters 0x6869 as 0x307836383639, their own hex digits. So what it shows as 0x6869 are
    the two bytes 68 69 and never those letters."""
    for link in links.values():
        link.rows = [(ALICE, 1, [{"BigRaw": "0x6869"}])]
    assert reader.commitments(at(1_000))[0]["fields"] == [["raw", "6869", None]]


def test_a_commitment_counts_for_the_first_cutoff_after_its_block(reader, links):
    """Cutoffs are at the blocks 900 and 1,000."""
    for link in links.values():
        link.rows = [
            ("last", 899, []),
            ("first", 900, []),
            ("before", 999, []),
            ("at", 1_000, []),
            ("after", 1_001, []),
        ]
    assert [row["hotkey"] for row in reader.entries(reader.block(1_000), P)] == ["before", "first"]


def test_a_commitment_inside_the_cutoff_block_does_not_replace_an_entry(reader, links):
    for link in links.values():
        link.rows = [(ALICE, 999, [text(b"entry")]), (ALICE, 1_000, [text(b"too late")])]
    entry = {"hotkey": ALICE, "block": 999, "fields": [["raw", b"entry".hex(), None]]}
    assert reader.entries(reader.block(1_000), P) == [entry]


def test_before_the_cutoff_block_is_final_nobody_has_entered(reader, links):
    """The block before a cutoff that is not final can still be another one, with another list."""
    for link in links.values():
        link.finalized_block = 999
        link.rows = [(ALICE, 999, [text(b"entry")])]
    assert links["a"].query(("System", "ParentHash"), block=1_001)  # the cutoff block is there
    refused(reader.block, 1_000)
    refused(reader.entries, at(1_000), P)
    links["a"].finalized_block = 1_000
    assert [row["hotkey"] for row in reader.entries(at(1_000), P)] == [ALICE]


def test_a_reader_with_other_patience_reads_the_same(links, monkeypatch):
    """STALE_SECONDS and SIGNED_BLOCKS decide when a reader waits and never what it reads. Two validators need not
    agree on them, so they are no rules and do not stand in rules.toml."""
    reader = Chain(NETWORK, connect=links.__getitem__, clock=lambda: NOW + 12)
    before = reader.head(), reader.entries(at(1_000), P), reader.hotkeys(at(1_000))
    monkeypatch.setattr(chain, "STALE_SECONDS", 1)
    monkeypatch.setattr(chain, "SIGNED_BLOCKS", 4)
    refused(reader.head)
    assert (reader.block(1_000), reader.entries(at(1_000), P), reader.hotkeys(at(1_000))) == before


# --- Sending ---

WALLET: Any = SimpleNamespace(hotkey=SimpleNamespace(ss58_address=BOB, sign=lambda payload: b"signed: " + payload))
UNKNOWN = SimpleNamespace(success=False, message="connection lost", data={"submission_outcome_unknown": True})
LOST = [bt.RpcConnectionError("gone"), bt.ChainError("no answer"), OSError("no route"), TimeoutError(), UNKNOWN]


@pytest.fixture
def sender(links):
    """Both endpoints show one chain. While the sender waits, a block becomes final on each of them."""
    links["b"].rows = links["a"].rows
    waits = []

    def wait(seconds):
        waits.append(seconds)
        for link in links.values():
            link.finalized_block += 1

    sender = Chain(NETWORK, connect=links.__getitem__, clock=lambda: NOW, sleep=wait)
    return SimpleNamespace(commit=sender.commit, commitments=sender.commitments, waits=waits)


@pytest.mark.parametrize(
    "fields",
    [
        [["raw", b"n1c|x".hex(), None]],
        [["raw", (b"x" * 200).hex(), None], ["raw", (b"y" * 128).hex(), None]],
        [["sealed", "abcd", ROUND]],
    ],
)
def test_a_commitment_is_read_back_at_a_block_that_is_final_everywhere(sender, links, fields):
    assert sender.commit(WALLET, fields, 1_016) == 1_003
    assert {"hotkey": BOB, "block": 1_003, "fields": fields} in sender.commitments(at(1_003))
    assert (links["a"].sent, links["b"].sent) == ([16], [])
    assert sender.waits == [12, 12, 12]  # until the second endpoint has the block as well


def test_a_commitment_that_may_come_too_late_is_not_sent(sender, links):
    """A signature made at block 1,000 is good up to block 1,015."""
    refused(sender.commit, WALLET, [["raw", "00", None]], 1_015)
    assert links["a"].sent == links["b"].sent == []


def test_an_endpoint_that_would_be_too_late_does_not_speak_for_one_that_is_in_time(sender, links):
    """The second endpoint is a block behind, so its signature is good up to block 1,014 and cannot come too late.
    Which endpoint is asked first must not decide whether a commitment is given up."""
    links["b"].finalized_block = 999
    assert sender.commit(WALLET, [["raw", "00", None]], 1_015) == 1_002
    assert (links["a"].sent, links["b"].sent) == ([], [16])


@pytest.mark.parametrize("answer", LOST)
def test_a_commitment_that_arrived_behind_a_lost_answer_is_not_sent_again(sender, links, answer):
    links["a"].answer = answer
    assert sender.commit(WALLET, [["raw", "00", None]], 2_000) == 1_003
    assert (links["a"].sent, links["b"].sent) == ([16], [])
    assert [row["block"] for row in sender.commitments(at(1_003)) if row["hotkey"] == BOB] == [1_003]


@pytest.mark.parametrize("answer", LOST)
def test_the_other_endpoint_is_tried_when_the_first_signature_is_void(sender, links, answer):
    """Nobody knows what became of the first signature. It is good up to block 1,015, so until that block is final
    and without the commitment, a second one could put it on chain twice."""
    links["a"].lands, links["a"].answer = False, answer
    assert sender.commit(WALLET, [["raw", "00", None]], 2_000) == 1_015 + 3
    assert (links["a"].sent, links["b"].sent) == ([16], [16])


def test_when_no_endpoint_brings_it_on_chain_every_one_was_tried_once(sender, links):
    for link in links.values():
        link.lands, link.answer = False, OSError("no route")
    refused(sender.commit, WALLET, [["raw", "00", None]], 2_000)
    assert (links["a"].sent, links["b"].sent) == ([16], [16])


def test_a_second_try_that_would_come_too_late_is_not_made(sender, links):
    links["a"].lands, links["a"].answer = False, OSError("no route")
    refused(sender.commit, WALLET, [["raw", "00", None]], 1_030)
    assert (links["a"].sent, links["b"].sent) == ([16], [])


def test_what_the_chain_refuses_is_an_error_at_once(sender, links):
    links["a"].lands = False
    links["a"].answer = SimpleNamespace(success=False, message="AccountNotAllowedCommit", data={})
    with pytest.raises(Refused, match="I_CHAIN: .*AccountNotAllowedCommit"):
        sender.commit(WALLET, [["raw", "00", None]], 2_000)
    assert (links["a"].sent, links["b"].sent, sender.waits) == ([16], [], [])


@pytest.mark.parametrize(("behind", "waits"), [(51, 0), (16, 19), (15, 18)])
def test_a_commitment_is_not_prepared_at_an_endpoint_whose_signature_would_be_void(sender, links, behind, waits):
    """A signature is tied to the finalized head of the endpoint that prepares it and is good up to the 15th block
    after that one. Where another endpoint has that block as final already, no block can take the signature any more.
    51 blocks behind, the head is 612 seconds old and the endpoint is not heard at all."""
    links["a"].finalized_block = 1_000 - behind
    assert sender.commit(WALLET, [["raw", "00", None]], 2_000) == 1_003
    assert (links["a"].sent, links["b"].sent) == ([], [16])
    assert sender.waits == [12] * waits  # the answer still waits until the block is final for all that are heard


def test_after_a_lost_answer_the_other_endpoint_is_tried_also_when_it_is_a_block_behind(sender, links):
    """Its signature is good for a block less, which matters little. The endpoint that lost an answer may lose the
    next one too, so the newest head alone does not decide who prepares."""
    links["b"].finalized_block = 999
    links["a"].lands, links["a"].answer = False, OSError("no route")
    assert sender.commit(WALLET, [["raw", "00", None]], 2_000) == 1_015 + 3
    assert (links["a"].sent, links["b"].sent) == ([16], [16])


def test_a_commitment_is_not_prepared_while_every_head_is_old(sender, links):
    """Nobody knows the present then, and a signature could be void before it leaves."""
    for link in links.values():
        link.finalized_block = 949
    refused(sender.commit, WALLET, [["raw", "00", None]], 2_000)
    assert links["a"].sent == links["b"].sent == []


def test_an_endpoint_that_cannot_prepare_has_sent_nothing_so_the_next_one_may(sender, links):
    links["a"].prepare_call = lambda *_, **__: (_ for _ in ()).throw(bt.RpcConnectionError("gone"))
    assert sender.commit(WALLET, [["raw", "00", None]], 2_000) == 1_003
    assert (links["a"].sent, links["b"].sent) == ([], [16])


# --- Seals ---


def test_the_signature_comes_from_the_chain(reader, links):
    links["a"].pulses = {}
    assert reader.signature(ROUND) == SIGNATURE


def test_a_wrong_pulse_on_chain_is_not_believed(reader, links):
    links["a"].pulses = {ROUND: {"signature": "0x" + "aa" * 48}}
    assert reader.signature(ROUND) == SIGNATURE


def test_without_a_pulse_on_chain_a_relay_of_drand_is_asked_and_checked(reader, links, monkeypatch):
    for link in links.values():
        link.pulses = {}
    answers = iter([SIGNATURE, "aa" * 48])
    monkeypatch.setattr(drand, "get_signature_for_round", lambda _: next(answers))
    assert reader.signature(ROUND) == SIGNATURE
    refused(reader.signature, ROUND)  # the relay is at fault, and nobody else


def test_a_round_of_the_future_has_no_signature_and_nobody_needs_to_be_asked(reader, monkeypatch):
    monkeypatch.setattr(drand, "get_signature_for_round", lambda _: pytest.fail("a relay was asked"))
    assert reader.signature(drand_round_at(NOW + 1)) is None


def test_a_relay_that_cannot_be_reached_does_not_look_like_a_round_without_a_signature(reader, links, monkeypatch):
    """The round is over, so its signature exists. Who cannot get it knows nothing about the seal."""

    def unreachable(_):
        raise ValueError("Failed to get Drand round: Connection error to https://example.org")

    for link in links.values():
        link.pulses = {}
    monkeypatch.setattr(drand, "get_signature_for_round", unreachable)
    with pytest.raises(Refused, match="I_CHAIN: .*Connection error"):
        reader.signature(drand_round_at(NOW) - 1)


def test_a_relay_is_asked_also_when_no_endpoint_answers(reader, monkeypatch):
    """A signature proves itself: it opens a seal of its round, whoever handed it over. So the chain need not be
    there for it. Before the moment of the round nobody has one, and no relay is asked."""

    def down(_):
        raise OSError("no route")

    reader.connect = down
    monkeypatch.setattr(drand, "get_signature_for_round", lambda _: SIGNATURE)
    assert reader.signature(ROUND) == SIGNATURE
    monkeypatch.setattr(drand, "get_signature_for_round", lambda _: "aa" * 48)
    wrong = r"^I_CHAIN: the chain does not answer \(.*b: no route\), and drand answers with a wrong signature$"
    with pytest.raises(Refused, match=wrong):
        reader.signature(ROUND)
    monkeypatch.setattr(drand, "get_signature_for_round", lambda _: pytest.fail("a relay was asked"))
    assert reader.signature(drand_round_at(NOW + 1)) is None


@pytest.mark.parametrize("length", [1, 422, 700])
def test_a_seal_opens_in_both_forms_that_the_chain_takes(length):
    content = b"x" * length
    whole = bytes(drand.encrypt_at_round(content, ROUND)[0])
    assert open_seal(whole.hex(), ROUND, SIGNATURE) == content
    assert open_seal(whole[2:-8].hex(), ROUND, SIGNATURE) == content


def test_a_seal_that_does_not_open_has_no_content():
    other = bytes(drand.encrypt_at_round(b"x", ROUND + 1)[0])
    for sealed in (other.hex(), other[2:-8].hex(), "", "00" * 700):
        assert open_seal(sealed, ROUND, SIGNATURE) is None


def sdk_form(bare: bytes) -> bytes:
    """A seal with its length before it and its round behind it, as the SDK hands it out."""
    return (len(bare) << 2 | 1).to_bytes(2, "little") + bare + ROUND.to_bytes(8, "little")


@pytest.mark.parametrize("place", [96, 136])
@pytest.mark.parametrize("length", [0, 31, 33, 80])
def test_a_seal_with_a_part_of_another_length_than_32_bytes_does_not_open(place, length, monkeypatch):
    """The chain stores any bytes as a time-locked field and opens only a seal whose two inner parts are 32 bytes
    long. Seen: the compiled part of the SDK panics on a first part of any other length when the lengths add up, and
    with 80 at byte 96 also when they do not. No `except Exception` catches that, so one registered hotkey could
    stop every validator that opens entries with it. Such a seal therefore never gets to the compiled part."""
    good = bytes.fromhex(seal(b"x" * 150, ROUND))
    assert (good[96], good[136], open_seal(good.hex(), ROUND, SIGNATURE)) == (32, 32, b"x" * 150)
    claimed = good[:place] + bytes([length]) + good[place + 1 :]  # another length before the same part
    resized = good[:place] + bytes([length, *bytes(7 + length)]) + good[place + 40 :]  # and a part of that length
    monkeypatch.setattr(drand, "decrypt_with_signature", lambda *_: pytest.fail("the compiled part was asked"))
    for bare in (claimed, resized):
        for sealed in (bare, sdk_form(bare)):
            assert open_seal(sealed.hex(), ROUND, SIGNATURE) is None


def test_a_seal_opens_only_when_the_chain_would_open_it_too():
    """The chain refuses bytes behind a seal, and holds no time-locked field above 1,024 bytes. The SDK alone would
    open the first and cannot write the length of the second in its own form."""
    good = bytes.fromhex(seal(b"x", ROUND))
    for sealed in (good + b"\0", sdk_form(good + b"\0"), sdk_form(good) + b"\0"):
        assert open_seal(sealed.hex(), ROUND, SIGNATURE) is None
    assert open_seal(seal(b"x" * 16_200, ROUND), ROUND, SIGNATURE) is None
    assert open_seal(seal(b"x" * 630, ROUND), ROUND, SIGNATURE) == b"x" * 630  # 874 bytes when sealed


def test_a_panic_of_the_compiled_part_is_a_seal_that_does_not_open(monkeypatch):
    """The check of the lengths keeps the panic that we know away. One that we do not know must not stop a validator
    either, and nothing else may be swallowed with it."""
    crafted = bytearray(bytes.fromhex(seal(b"x", ROUND)))
    crafted[96] = 80
    with pytest.raises(BaseException, match="out of range") as panic:  # the SDK itself, without our check
        drand.decrypt_with_signature(sdk_form(bytes(crafted)), SIGNATURE)
    assert not isinstance(panic.value, Exception)

    for error, caught in ((panic.value, True), (KeyboardInterrupt(), False), (SystemExit(1), False)):

        def decrypt(*_, error=error):
            raise error

        monkeypatch.setattr(drand, "decrypt_with_signature", decrypt)
        if caught:
            assert open_seal(seal(b"x", ROUND), ROUND, SIGNATURE) is None
        else:
            with pytest.raises(type(error)):
                open_seal(seal(b"x", ROUND), ROUND, SIGNATURE)


def test_only_one_endpoint_is_used_at_a_time(monkeypatch):
    """The SDK would otherwise change to an endpoint of its own choice in the middle of a read."""
    seen: dict[str, Any] = {}
    monkeypatch.setattr(chain.bt, "Subtensor", lambda **given: seen.update(given))
    chain.connect("wss://example.org")
    pages = seen.pop("substrate")
    assert (seen, pages.endpoint) == ({"network": "wss://example.org"}, "wss://example.org")
    assert (pages.fallback_endpoints, pages.archive_endpoints) == ([], [])
