"""Stake, owners and remarks at one block, as nomon/chain.py reads them for the preferences."""

import hashlib
from types import SimpleNamespace
from typing import Any

import pytest

from nomon import chain as chain_module
from nomon.chain import NOBODY, Chain
from tests.test_chain import ALICE, BOB, GONE, NETWORK, NOW, Link, at, refused

ONE, TWO, THREE = ALICE, BOB, GONE  # accounts of stakers
HOTKEYS = [f"hotkey {n}" for n in range(3)]


class Stakes(Link):
    """An endpoint with alpha on two subnets. From block 990 on the first staker has 40 less."""

    def __init__(self):
        super().__init__()
        self.positions = {
            (HOTKEYS[0], ONE, 7): 100,
            (HOTKEYS[1], ONE, 7): 50,
            (HOTKEYS[1], TWO, 7): 2**53 + 1,
            (HOTKEYS[1], TWO, 8): 9_999,
            (HOTKEYS[2], THREE, 8): 1,
        }
        self.pages: list[tuple] = []  # keys that got lost with a page
        self.rounding = 2  # alpha that lies in the pools and in no position
        self.owners = {HOTKEYS[0]: ONE, HOTKEYS[1]: TWO, TWO: TWO}
        self.remarks: list[tuple] = []  # (block, sender, text of the event, extrinsic). None: it ran by schedule

    def _positions(self, block):
        return self.positions | ({(HOTKEYS[0], ONE, 7): 60} if block >= 990 else {})

    def query(self, item, params: Any = (), block=None):
        if item == ("SubtensorModule", "TotalAlphaStaked"):
            amounts = [amount for (_, _, netuid), amount in self._positions(block).items() if netuid == params[0]]
            return sum(amounts) + self.rounding
        if item == ("System", "Events"):
            sent = [remark for number, *remark in self.remarks if number == block]
            return [
                {"module_id": "System", "event_id": "NewAccount", "attributes": {}, "extrinsic_idx": None},
                *(
                    {
                        "module_id": "System",
                        "event_id": "Remarked",
                        "attributes": {
                            "sender": sender,
                            "hash": "0x" + hashlib.blake2b(text.encode(), digest_size=32).hexdigest(),
                        },
                        "extrinsic_idx": None
                        if call is None
                        else 1 + next(n for n, row in enumerate(sent) if row[2] is call),
                    }
                    for sender, text, call in sent
                ),
            ]
        return super().query(item, params, block)

    def query_map(self, item, params, block):
        if item == ("SubtensorModule", "TotalHotkeyAlpha"):
            keys = {(hotkey, netuid) for hotkey, _, netuid in self._positions(block)}
        elif item == ("SubtensorModule", "AlphaV2"):
            keys = {(coldkey, netuid) for hotkey, coldkey, netuid in self._positions(block) if hotkey == params[0]}
        else:
            return super().query_map(item, params, block)
        return [(key, "an amount") for key in sorted(keys) if key not in self.pages]

    def query_batch(self, item, params, block):
        if item == ("SubtensorModule", "Owner"):
            return [self.owners.get(hotkey, NOBODY) for (hotkey,) in params]
        return super().query_batch(item, params, block)

    def runtime(self, method, params, block):
        assert method == ("StakeInfoRuntimeApi", "get_stake_availability_for_coldkeys")
        coldkeys, (netuid,) = params
        out: dict[str, dict] = {coldkey: {} for coldkey in coldkeys}
        for (_, coldkey, subnet), amount in self._positions(block).items():
            if subnet == netuid and coldkey in out:
                total = out[coldkey].get(netuid, {"total": 0})["total"] + amount
                out[coldkey][netuid] = {"total": total, "locked": 0, "available": total}
        return out

    def block_info(self, block):
        clock = {"call": {"call_function": "set", "call_args": [{"name": "now", "type": "Moment", "value": 1}]}}
        return SimpleNamespace(extrinsics=[clock, *(call for number, _, _, call in self.remarks if number == block)])


@pytest.fixture
def links():
    return {"a": Stakes(), "b": Stakes()}


@pytest.fixture
def reader(links):
    return Chain(NETWORK, connect=links.__getitem__, clock=lambda: NOW)


def test_stake_is_summed_over_hotkeys_and_only_on_our_subnet(reader):
    assert reader.stakes(at(989)) == {ONE: 150, TWO: 2**53 + 1}
    assert reader.stakes(at(990)) == {ONE: 110, TWO: 2**53 + 1}


def test_many_stakers_are_asked_for_in_parts(reader, links):
    for link in links.values():
        link.positions = {(HOTKEYS[n % 3], f"staker {n}", 7): n + 1 for n in range(2_500)}
    want = {f"staker {n}": n + 1 for n in range(2_500)}
    assert reader.stakes(at(980)) == want


def test_the_stake_of_one_account_needs_no_list_of_all(reader):
    assert reader.amounts(at(989), [ONE, THREE]) == {ONE: 150}


def test_an_account_that_is_missing_in_the_answer_is_no_account_without_stake(reader, links, monkeypatch):
    """The chain has a row for each account that it was asked about, also for one that holds nothing."""
    monkeypatch.setattr(
        Stakes,
        "runtime",
        lambda self, *args, whole=Stakes.runtime, **more: dict([*whole(self, *args, **more).items()][1:]),
    )
    with pytest.raises(ValueError, match="I_CHAIN: no stake of 1 accounts"):
        reader.amounts(at(989), [ONE, THREE])


def test_zero_total_with_residual_lock_is_omitted_from_amounts(reader, links):
    """Subtensor emits a row with total=0 when locked>0; amounts must still treat it as no stake."""
    for link in links.values():
        link.runtime = lambda method, params, block: {
            who: {params[1][0]: {"total": 0, "locked": 500, "available": 0}} for who in params[0]
        }
    assert reader.amounts(at(989), [HOTKEYS[0]]) == {}


def test_a_stake_that_got_lost_is_noticed(reader, links):
    """A page that is missing at both endpoints looks like a subnet with fewer stakers. The chain's own sum tells."""
    for lost in ((HOTKEYS[1], 7), (TWO, 7)):
        for link in links.values():
            link.pages = [lost]
        refused(reader.stakes, at(989))
    for link in links.values():
        link.pages = [(HOTKEYS[0], 7)]  # its only staker is also at another hotkey, and is asked for as a whole
    assert reader.stakes(at(989)) == {ONE: 150, TWO: 2**53 + 1}


def test_endpoints_that_differ_in_a_stake_are_refused(reader, links):
    links["b"].positions = links["b"].positions | {(HOTKEYS[0], ONE, 7): 99}
    refused(reader.stakes, at(989))


def test_stake_is_read_only_when_its_block_is_final(reader):
    refused(reader.stakes, at(1_001))


def test_a_subnet_without_stake_has_no_stakers(reader, links):
    for link in links.values():
        link.positions, link.rounding = {}, 0
    assert reader.stakes(at(900)) == {}


def test_a_hotkey_has_an_owner_and_a_coldkey_has_none(reader):
    accounts = [HOTKEYS[0], THREE, TWO]
    assert reader.owners(at(1_000), accounts) == {HOTKEYS[0]: ONE, TWO: TWO}
    assert reader.owners(at(1_000), []) == {}


def remark(text: str) -> dict:
    call = {"call_module": "System", "call_function": "remark_with_event"}
    return call | {"call_args": [{"name": "remark", "type": "Bytes", "value": text}]}


def test_a_remark_comes_with_the_account_that_sent_it(reader, links):
    """Behind a proxy or a multisig, only the event names the account that the call was made for, and that one counts.
    Each call of a batch has an event of its own."""
    text = "nomon preference 1\nand more"
    signed = {"address": ONE, "call": remark(text)}
    proxy = {"call_module": "Proxy", "call_function": "proxy"}
    behind = {
        "address": THREE,
        "call": proxy
        | {"call_args": [{"name": "real", "value": TWO}, {"name": "call", "value": remark("0x6869")}]},  # as the SDK
    }
    batch = {"address": ONE, "call": {"call_args": [{"name": "calls", "value": [remark("one"), remark("two")]}]}}
    for link in links.values():
        link.remarks = [(995, ONE, text, signed), (995, TWO, "hi", behind), (996, ONE, "later", signed)]
        link.remarks += [(995, ONE, "one", batch), (995, ONE, "two", batch)]
    assert reader.remarks(at(995)) == [(ONE, text), (TWO, "hi"), (ONE, "one"), (ONE, "two")]
    assert reader.remarks(at(994)) == []


def test_whether_a_block_has_a_remark(reader, links):
    for link in links.values():
        link.remarks = [(995, ONE, "hi", {"call": remark("hi")}), (996, ONE, "scheduled", None)]
    assert [reader.has_remark(block) for block in (994, 995, 996)] == [False, True, False]
    refused(reader.has_remark, 1_001)
    links["b"].remarks = []
    refused(reader.has_remark, 995)
    links["b"].fork = 994
    refused(reader.has_remark, 994)


def test_a_remark_that_nobody_can_read_stops_no_reader(reader, links):
    """A call that ran by schedule has no extrinsic in its block, and a remark can hold any bytes. One without an event
    does not count, because nothing but the event tells whether the call succeeded, and for whom."""
    odd = {"call_args": [{"name": "remark", "value": 10**12}, remark("0xff00"), remark("a text without an event")]}
    deep = remark("found")
    for _ in range(256):
        deep = {"call_args": [{"name": "call", "value": deep}]}
    for link in links.values():
        link.remarks = [
            (995, ONE, "scheduled", None),
            (995, ONE, "elsewhere", {"call": odd}),
            (995, TWO, "found", deep),
        ]
    assert reader.remarks(at(995)) == [(TWO, "found")]


def test_a_batch_full_of_remarks_is_searched_once(reader, links, monkeypatch):
    """A block has room for ten thousand in one call. A search of the whole call for each would take minutes."""
    texts = [f"remark {n}" for n in range(3_000)]
    batch = {"address": ONE, "call": {"call_args": [{"name": "calls", "value": [remark(text) for text in texts]}]}}
    searched, search = [], chain_module._arguments
    monkeypatch.setattr(chain_module, "_arguments", lambda *args: (searched.append(1), search(*args))[1])
    for link in links.values():
        link.remarks = [(995, ONE, text, batch) for text in texts]
    assert reader.remarks(at(995)) == [(ONE, text) for text in texts]
    assert len(searched) == len(links)


@pytest.mark.parametrize("broken", [lambda _block: None, lambda _block: SimpleNamespace(extrinsics=[])])
def test_a_missing_or_truncated_block_body_fails_over_on_remarks(reader, links, broken):
    for link in links.values():
        link.remarks = [(995, ONE, "hi", {"address": ONE, "call": remark("hi")})]
    links["a"].block_info = broken
    assert reader.remarks(at(995)) == [(ONE, "hi")]
    links["b"].block_info = broken
    refused(reader.remarks, at(995))
