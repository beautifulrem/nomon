import getpass
import hashlib
import re
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest
from bittensor._transport.contract import CallBytes
from bittensor.sp_core import Keypair

from nomon import cli
from nomon.chain import ENVELOPE, Chain, open_seal
from nomon.preferences import Log
from nomon.versions import versions
from spec.codes import CODES, Refused
from spec.entries import drand_time, open_claim
from spec.formats import digest, dump
from spec.params import load, names
from tests.test_chain import ALICE, GENESIS, NOW, ROUND, Link
from tests.test_stakes import Stakes, remark

P = load("localnet")
FIRST, ADDRESS = 640, "https://example.org/codec/7"
CUTOFF = FIRST + P["round_blocks"]  # of round 1; the head is at block 1,000
OPENS = CUTOFF + P["sealed_rounds"] * P["round_blocks"] + P["reveal_reserve_blocks"]
START = drand_time(ROUND) - 12 * (OPENS - 1_000)  # the time of the head
WALLET: Any = SimpleNamespace(hotkey=SimpleNamespace(ss58_address=ALICE, sign=lambda payload: b"signed: " + payload))


@pytest.fixture
def link():
    link = Link()
    link.rows, link.delay = [], NOW - START
    return link


@pytest.fixture
def chain(link):
    network = {"genesis": GENESIS, "netuid": 7, "endpoints": ["a"], "first_cutoff": FIRST, "block_seconds": 12}
    return Chain(network, connect=lambda _: link, clock=lambda: START + 12 * (link.finalized_block - 1_000))


@pytest.fixture
def folder(tmp_path):
    """A bundle as a miner has it on their disk."""
    parts = {"LICENSE": b"text of the licence", "pack.wasm": b"\0asm-pack", "unpack.wasm": b"\0asm-unpack"}
    for name, content in parts.items():
        (tmp_path / name).write_bytes(content)
    manifest = {
        "build": {"command": "make", "image": "docker.io/library/rust@sha256:" + "ab" * 32},
        "domains": "nw",
        "files": {
            name: {"sha256": hashlib.sha256(content).hexdigest(), "size": len(content)}
            for name, content in parts.items()
        },
        "hotkey": ALICE,
        "licence": names("licences")[0],
        "name": "example codec",
        "source": {"commit": "12" * 20, "url": "https://example.org/source"},
        "terms": 1,
        "v": 1,
    }
    (tmp_path / "manifest.json").write_bytes(dump("manifest", manifest))
    return tmp_path


def refused(code, *args):
    with pytest.raises(Refused) as e:
        cli.submit(*args)
    assert e.value.code == code


def test_a_submission_is_read_back_and_opens_in_its_round(chain, link, folder, capsys):
    """The times are chosen so that the seal opens with a drand round of the past, whose signature is known."""
    assert cli.submit(chain, P, folder, ADDRESS, WALLET) == 1
    assert re.search(r"round 1 .* block 1003\. Its cutoff is block 1360\.", capsys.readouterr().out)
    link.finalized_block = CUTOFF
    (row,) = chain.entries(chain.block(CUTOFF), P)
    ((kind, sealed, drand_round),) = row["fields"]
    assert (row["hotkey"], kind, drand_round) == (ALICE, "sealed", ROUND)
    content = open_seal(sealed, ROUND, chain.signature(ROUND))
    manifest = digest("manifest", (folder / "manifest.json").read_bytes())
    assert open_claim(content, ROUND, drand_time(ROUND), ALICE) == ("r", "nw", manifest, ALICE, ADDRESS)


def test_a_submission_just_before_a_cutoff_waits_for_the_next_round(chain, link, folder, monkeypatch):
    link.finalized_block = CUTOFF - 31

    def sleep(seconds):
        assert (seconds, link.sent) == (12, [])
        link.finalized_block += 10

    monkeypatch.setattr(cli.time, "sleep", sleep)
    assert cli.submit(chain, P, folder, ADDRESS, WALLET) == 2
    link.finalized_block = CUTOFF + P["round_blocks"]
    assert [row["block"] for row in chain.entries(chain.block(link.finalized_block), P)] == [CUTOFF + 12]


def test_a_submission_that_wakes_up_a_round_later_takes_the_round_that_is_open_then(chain, link, folder, monkeypatch):
    """The computer slept while the command waited: 740 blocks instead of one. It wakes up 11 blocks before the cutoff
    of round 2, which is too close again, and enters round 3."""
    link.finalized_block = CUTOFF - 31
    blocks = iter([P["round_blocks"] + 20])
    monkeypatch.setattr(
        cli.time, "sleep", lambda _: setattr(link, "finalized_block", link.finalized_block + next(blocks, 10))
    )
    assert cli.submit(chain, P, folder, ADDRESS, WALLET) == 3
    link.finalized_block = CUTOFF + 2 * P["round_blocks"]
    assert [row["block"] for row in chain.entries(chain.block(link.finalized_block), P)] == [CUTOFF + 732]


def test_a_second_signature_is_not_made_when_it_could_land_in_the_cutoff_block(chain, link, folder):
    """The first signature is lost and gets into no block. When that is certain, the head is 15 blocks before the
    cutoff, so a new signature would be good up to the cutoff block itself. An entry in that block belongs to the next
    round, and its seal opens a round too early for that one."""
    chain.endpoints.append("b")  # the same chain at a second address, where the second signature would go
    link.finalized_block = CUTOFF - 32
    link.lands, link.answer = False, OSError("no route")
    chain.sleep = lambda _: setattr(link, "finalized_block", max(link.finalized_block + 1, CUTOFF - 15))
    refused("I_CHAIN", chain, P, folder, ADDRESS, WALLET)
    assert link.sent == [16]


def test_what_a_validator_would_refuse_is_not_sent(chain, link, folder):
    refused("C_FORMAT", chain, P, folder, "http://example.org", WALLET)
    link.keys = []
    refused("C_UNREGISTERED", chain, P, folder, ADDRESS, WALLET)
    (folder / "pack.wasm").write_bytes(b"\0asm-kcap")
    refused("F_HASH", chain, P, folder, ADDRESS, WALLET)
    assert link.sent == []


def test_one_entry_per_season_but_it_may_be_replaced_before_its_cutoff(chain, link, folder):
    """On a local chain a season has three rounds, here 0 to 2 with cutoffs at 640, 1,360 and 2,080."""
    link.rows = [(ALICE, 1_000, [{"Raw2": "0x0102"}])]
    assert cli.submit(chain, P, folder, ADDRESS, WALLET) == 1
    link.rows = [(ALICE, 639, [{"Raw2": "0x0102"}])]
    refused("C_SECOND", chain, P, folder, ADDRESS, WALLET)


def test_a_new_season_gives_a_new_place(chain, link, folder):
    link.rows = [(ALICE, 639, [{"Raw2": "0x0102"}])]
    link.finalized_block = 2_100
    assert cli.submit(chain, P, folder, ADDRESS, WALLET) == 3


# --- The command ---


@pytest.fixture
def command(chain, folder, monkeypatch):
    """`nomon submit` as a miner types it, on a chain of our own and with a wallet that only has an address."""
    monkeypatch.setattr(cli, "Chain", lambda network: chain)
    monkeypatch.setattr(cli, "versions", lambda network: versions("localnet"))
    monkeypatch.setattr(cli.bt, "Wallet", lambda **given: WALLET if given["name"] == "miner" else Missing())

    def run(*words):
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "submit", *words, "--network", "testnet"])
        return cli.main()

    return run


class Missing:
    @property
    def hotkey(self):
        raise FileNotFoundError("keyfile at 'nobody/hotkeys/default' does not exist")


def test_the_command_ends_with_0_when_the_entry_is_on_chain(command, folder, link, capsys):
    assert command(str(folder), ADDRESS, "--wallet", "miner") == 0
    said = capsys.readouterr()
    assert ("round 1" in said.out, said.err, link.sent) == (True, "", [16])


@pytest.mark.parametrize(
    ("address", "broken", "code"),
    [
        ("http://example.org", "", "C_FORMAT"),
        (ADDRESS, "pack.wasm", "F_HASH"),
        (ADDRESS, "chain", "I_CHAIN"),
        (ADDRESS, "sdk", "I_CHAIN"),
    ],
)
def test_the_command_ends_with_1_and_a_reason_code(command, folder, link, capsys, monkeypatch, address, broken, code):
    if broken == "chain":
        link.genesis = "0x" + "00" * 32
    elif broken == "sdk":  # an error of the SDK outside the chain reader, which has no code of its own
        monkeypatch.setattr(cli, "seal", lambda *_: (_ for _ in ()).throw(cli.bt.TimelockError("odd")))
    elif broken:
        (folder / broken).write_bytes(b"\0asm-kcap")
    assert command(str(folder), address, "--wallet", "miner") == 1
    said = capsys.readouterr()
    assert (said.out, said.err.split(":")[0], link.sent) == ("", code, [])
    assert said.err.split(":")[0] in CODES


def test_the_command_ends_with_2_when_it_cannot_start(command, folder, link, capsys):
    """Nothing was refused: the folder or the wallet is not there, or the command is not one."""
    assert command(str(folder / "elsewhere"), ADDRESS, "--wallet", "miner") == 2
    assert command(str(folder), ADDRESS, "--wallet", "nobody") == 2
    with pytest.raises(SystemExit) as e:
        command(str(folder))
    assert (e.value.code, link.sent) == (2, [])
    assert not [line for line in capsys.readouterr().err.splitlines() if line.split(":")[0] in CODES]


# --- A preference ---


@pytest.mark.parametrize(("block", "margin"), [(CUTOFF - 1, 10_000), (CUTOFF, 12_000)])
def test_an_entry_is_made_by_the_rules_of_its_round(chain, link, folder, monkeypatch, block, margin):
    """The release has the rules of round 2 already. Until the cutoff of round 1, an entry follows the older ones."""
    (first,) = versions("localnet")
    later = replace(first, number=2, from_round=2, p=P | {"margin_ppm": 12_000})
    seen = []
    monkeypatch.setattr(cli, "Chain", lambda network: chain)
    monkeypatch.setattr(cli, "versions", lambda network: (first, later))
    monkeypatch.setattr(cli, "submit", lambda chain, p, *_: seen.append(p["margin_ppm"]))
    monkeypatch.setattr(
        cli.sys, "argv", ["nomon", "submit", str(folder), ADDRESS, "--network", "testnet", "--wallet", "w"]
    )
    link.finalized_block = block
    assert cli.main() == 0 and seen == [margin]


class Desk(Stakes):
    """An endpoint that takes a remark and shows it three blocks later."""

    def __init__(self):
        super().__init__()
        self.rows, self.positions, self.owners, self.rounding, self.delay = [], {}, {}, 0, NOW - START

    def _positions(self, block):
        return self.positions

    def compose(self, call):
        return CallBytes(call.params["remark"], 1)  # the type of the SDK, which is no bytes

    def runtime(self, method, params, block=None):
        if method == ("TransactionPaymentCallApi", "query_call_info"):
            return {"weight": {"ref_time": 16_000}, "partial_fee": 21_000 + params[1] - ENVELOPE}
        if method == ("TransactionPaymentCallApi", "query_weight_to_fee"):
            return params[0]["ref_time"]
        return super().runtime(method, params, block)

    def estimate_weight(self, call, *, address):
        return {"ref_time": 35_000 if address == COLDKEY else 0}  # of the call and of what checks the signature

    def prepare_call(self, call, address, period):
        assert call.function == "remark_with_event"
        era = {"period": period, "current": self.finalized_block}
        return SimpleNamespace(call=call, address=address, era=era, payload=b"to sign")

    def submit_signature(self, unsigned, signature):
        assert Keypair(ss58_address=unsigned.address).verify(unsigned.payload, signature)
        self.sent.append(unsigned.era["period"])
        if self.lands:
            text = unsigned.call.params["remark"]
            said = remark("0x" + text.hex())
            self.remarks.append((self.finalized_block + 3, unsigned.address, text.decode(), {"call": said}))
        if self.answer:
            raise self.answer
        return SimpleNamespace(success=True, message="Success", data={}, extrinsic_id=None)


@pytest.fixture
def desk(chain, monkeypatch):
    desk = Desk()

    def sleep(_):
        desk.finalized_block += 1

    monkeypatch.setattr(chain, "connect", lambda _: desk)
    monkeypatch.setattr(chain, "clock", lambda: START + 12 * (desk.finalized_block - 1_000))
    monkeypatch.setattr(chain, "sleep", sleep)
    return desk


@pytest.fixture
def staker(chain, desk, tmp_path, monkeypatch):
    """`nomon prefer` as a staker types it, with real wallet files that hold development keys."""
    monkeypatch.setattr(cli, "Chain", lambda network: chain)
    monkeypatch.setattr(cli, "versions", lambda network: versions("localnet"))
    for name, public in (("bob", "//Bob"), ("mixed", "//Eve")):
        wallet = cli.bt.Wallet(name=name, path=str(tmp_path))
        wallet.coldkey_file.set_keypair(Keypair.create_from_uri("//Bob"), encrypt=False)
        wallet.coldkeypub_file.set_keypair(Keypair.create_from_uri(public), encrypt=False)

    def run(*words, wallet="bob"):
        where = ("--network", "testnet", "--wallet", wallet, "--wallet-path", str(tmp_path))
        monkeypatch.setattr(cli.sys, "argv", ["nomon", "prefer", *words, *where])
        return cli.main()

    return run


COLDKEY = Keypair.create_from_uri("//Bob").ss58_address
# The head is block 1,000, in season 0 of a local chain, which goes from block 640 to block 2,799.
TEXT = (
    f"nomon preference 1\nnetwork {GENESIS[2:]}\nnetuid 7\nnonce 1000\nuntil 2799\nnative 600000\nandroid 0\nweights 1"
)
SHOWN = (
    f"Network testnet, genesis {GENESIS}, subnet 7. Coldkey {COLDKEY}.\nThe fee is about 0.{40_000 + len(TEXT):09} TAO."
)


def test_a_preference_is_shown_before_anything_is_signed(staker, desk, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli.bt.Wallet, "coldkey", property(lambda _: pytest.fail("the coldkey was opened")))
    before = sorted(tmp_path.rglob("*"))
    assert staker("native=600000", "weights=1") == 0
    said = capsys.readouterr()
    assert said.out.startswith(f"{TEXT}\n\n{SHOWN}\n") and "from season 1 on" in said.out
    assert "Nothing was signed" in said.out and f"0x{TEXT.encode().hex()}\n" in said.out
    assert (said.err, desk.sent, sorted(tmp_path.rglob("*"))) == ("", [], before)


@pytest.mark.parametrize("answer", [None, TimeoutError("no answer"), cli.bt.BittensorError("connection lost")])
def test_a_preference_that_was_sent_is_what_every_validator_reads(staker, chain, desk, capsys, monkeypatch, answer):
    """What the endpoint says about it does not matter. Only a final block does."""
    desk.answer, unlock = answer, cli.bt.Wallet.coldkey

    def show_first(wallet):
        assert SHOWN in capsys.readouterr().out
        return unlock.fget(wallet)  # type: ignore[union-attr]

    monkeypatch.setattr(cli.bt.Wallet, "coldkey", property(show_first))
    assert staker("native=600000", "weights=1", "--send") == 0
    assert "on chain since block 1003" in capsys.readouterr().out and len(desk.sent) == 1
    (entry,) = Log(chain.network, P).take_remarks(chain, chain.block(1_003))
    assert (entry["text"], entry["coldkey"], entry["origin"]) == (TEXT, COLDKEY, "remark")


def test_a_preference_that_got_lost_is_not_sent_again(staker, desk, capsys):
    desk.lands, desk.answer = False, TimeoutError("no answer")
    assert staker("native=1", "--send") == 1
    said = capsys.readouterr()
    assert said.err.startswith("I_CHAIN: the remark is not on chain") and "since block" not in said.out
    assert (len(desk.sent), desk.finalized_block) == (1, 1_015)  # the last block in which it could have come


def test_a_chain_that_falls_silent_after_the_signature_left_is_named(staker, chain, desk, capsys, monkeypatch):
    def silent(_):
        monkeypatch.setattr(chain, "connect", lambda _: pytest.fail("not reached"))
        raise Refused("I_CHAIN", "no endpoint")

    monkeypatch.setattr(chain, "sleep", silent)
    assert staker("native=1", "--send") == 1
    assert "it was sent. Look for it in the blocks 1001 to 1015" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("words", "wallet", "code"),
    [
        (["native=600000", "weights=400001"], "bob", "P_SHARES"),
        (["native=600000", "native=1"], "bob", "P_FORMAT"),
        (["firmware=1"], "bob", "P_DOMAIN"),
        (["native=-1"], "bob", "P_FORMAT"),
        (["native=1"], "mixed", "P_SIGNATURE"),  # its public file names another key than the one that signs
        (["native=1", "hotkey"], "bob", "P_HOTKEY"),
        (["native=1", "elsewhere"], "bob", "I_CHAIN"),  # the endpoint is one of another network
    ],
)
def test_a_preference_that_would_be_refused_is_not_sent(staker, desk, capsys, words, wallet, code):
    if words[-1] == "hotkey":
        desk.owners = {COLDKEY: ALICE}
    if words[-1] == "elsewhere":
        desk.genesis = "0x" + "2f" * 32
    words = [word for word in words if "=" in word]
    assert staker(*words, "--send", wallet=wallet) == 1
    assert (capsys.readouterr().err.split(":")[0].strip(), desk.sent) == (code, [])


def test_a_preference_needs_a_wallet_that_opens(staker, desk, tmp_path, capsys, monkeypatch):
    assert staker("native=1", wallet="nobody") == 2
    bob = cli.bt.Wallet(name="bob", path=str(tmp_path)).coldkey_file
    bob.set_keypair(Keypair.create_from_uri("//Bob"), encrypt=True, overwrite=True, password="right")
    monkeypatch.setattr(getpass, "getpass", lambda *_: "wrong")
    assert staker("native=1", "--send") == 2
    assert "password" in capsys.readouterr().err
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "prefer", "native=1", "--network", "testnet"])
    for call in (cli.main, lambda: staker("native"), lambda: staker()):
        with pytest.raises(SystemExit) as e:
            call()
        assert e.value.code == 2
    assert desk.sent == []


def test_a_preference_that_no_validator_would_read_is_not_made(staker, chain, desk, capsys):
    """The first round reads the blocks of one round before its cutoff, and nothing earlier."""
    chain.network["first_cutoff"], desk.finalized_block = 1_100 + P["round_blocks"], 1_099
    assert staker("native=1") == 1
    assert "too early" in capsys.readouterr().err
    desk.finalized_block += 1
    assert staker("native=1") == 0


@pytest.mark.parametrize(("block", "code"), [(2_800, "P_EXPIRED"), (2_790, "I_CHAIN")])
def test_a_preference_that_comes_too_late_is_not_sent(staker, desk, capsys, monkeypatch, block, code):
    """It is good until block 2,799, and the signature could still land in the 15 blocks after the head."""
    unlock = cli.bt.Wallet.coldkey

    def slowly(wallet):
        desk.finalized_block = block  # while the user typed the password
        return unlock.fget(wallet)  # type: ignore[union-attr]

    monkeypatch.setattr(cli.bt.Wallet, "coldkey", property(slowly))
    assert staker("native=1", "--send") == 1
    assert (capsys.readouterr().err.split(":")[0].strip(), desk.sent) == (code, [])
