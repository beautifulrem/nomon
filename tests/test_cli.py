import hashlib
import re
from types import SimpleNamespace
from typing import Any

import pytest

from nomon import cli
from nomon.chain import Chain, open_seal
from spec.codes import CODES, Refused
from spec.entries import drand_time, open_claim
from spec.formats import digest, dump
from spec.params import load, names
from tests.test_chain import ALICE, GENESIS, NOW, ROUND, Link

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
    monkeypatch.setattr(cli, "load", lambda network: P)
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
