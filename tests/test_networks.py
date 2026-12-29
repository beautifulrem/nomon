"""networks.toml holds what docs/formats.md, section 9, lists, and nothing that could be taken for an address."""

import re
import tomllib

import pytest
from bittensor.sp_core import ss58_decode

from deploy.rounds import ATTACKS
from spec.entries import season
from spec.formats import check
from spec.params import load
from tests.test_links import ROOT

NETWORKS = tomllib.loads((ROOT / "networks.toml").read_text())
KINDS = ["improvement", "hostile", "reference"]  # the order in which our own entries start, docs/engine.md, section 5


def test_every_network_names_its_chain_and_its_keys():
    for network in NETWORKS.values():
        assert re.fullmatch(r"0x[0-9a-f]{64}", network["genesis"])
        assert network["netuid"] > 0 and network["block_seconds"] > 0
        assert len(set(network["endpoints"])) > 1 and all(url.startswith("wss://") for url in network["endpoints"])

        coldkeys = {coldkey["address"]: coldkey["role"] for coldkey in network["coldkeys"]}
        assert coldkeys[network["owner"]] == "owner" and set(coldkeys.values()) <= {"owner", "staker"}
        validators = [validator["hotkey"] for validator in network["validators"]]
        assert validators, "the first validator makes the lists"
        # Each says from which round on it counts, and the list maker is the first. Rounds before that are void.
        began = [validator.get("from_round", 0) for validator in network["validators"]]
        assert 0 <= began[0] < min(began[1:], default=began[0] + 1) and all(type(number) is int for number in began)
        for miner in network["miners"]:
            assert ("attack" in miner) == (miner["kind"] == "hostile") and miner.get("attack", "copy") in ATTACKS
        kinds = [KINDS.index(miner["kind"]) for miner in network["miners"]]
        assert kinds == sorted(kinds)

        keys = [*coldkeys, *validators, *(miner["hotkey"] for miner in network["miners"])]
        assert len(set(keys)) == len(keys) == len(network["coldkeys"]) + len(validators) + len(kinds)
        for key in keys:
            ss58_decode(key)  # a mistyped address fails its checksum


def test_a_validator_that_is_out_keeps_its_first_round():
    """Whoever starts later with another `from_round` would take signed rounds for void. A new row goes behind these."""
    out = [("5GpkdRLsRv1EB9MsfJGaRaDDFyHypC3YUNjtmBW7fZsNaAAS", 2)]
    rows = [(row["hotkey"], row.get("from_round", 0)) for row in NETWORKS["testnet"]["validators"]]
    assert rows[: len(out)] == out


def test_the_version_key_is_the_one_that_the_owner_sets():
    for name, network in NETWORKS.items():
        settings = tomllib.loads((ROOT / f"deploy/settings/{name}.toml").read_text())
        assert network["weights_version"] == settings["hyperparameters"]["weights_version"]


def test_an_address_that_is_not_known_is_left_out():
    for network in NETWORKS.values():
        places = [
            (network, "rounds"),
            (network, "mirror"),
            *((validator, "results") for validator in network["validators"]),
            *((network.get("pages", {}), name) for name in network.get("pages", {})),
        ]
        for place, key in places:
            assert key not in place or re.fullmatch(r"https://[\w.-]+\.[a-z]+(/[\w./-]*)?", place[key])


def _check_corrections(fixes, p):
    """The rules of docs/formats.md, section 9. An entry that is out never changes, because folders name its rounds."""
    form = {"corrects": "hash", "entries": ["entry"], "from_round": "int", "reason": "text", "round": "int"}
    check([form], fixes, "corrections")
    for fix in fixes:
        first, after = fix["round"], fix["from_round"]
        assert first < after and season(first, p) >= season(after, p) - 1, "at most back to the season before"
        assert re.fullmatch(r"[A-Z][^.]+[.]", fix["reason"]), "one sentence"
        assert not any(entry.startswith("start:") for entry in fix["entries"])
    assert [fix["from_round"] for fix in fixes] == sorted({fix["from_round"] for fix in fixes}), (
        "the newest is the last"
    )


def test_a_correction_reaches_back_to_the_season_before_at_most():
    for name, network in NETWORKS.items():
        _check_corrections(network.get("corrections", []), load(name))
    p = load("testnet")
    good = {"corrects": "ab" * 32, "entries": [], "from_round": 8, "reason": "Our check was wrong.", "round": 3}
    _check_corrections([good | {"from_round": 7}, good], p)
    for change in ({"round": 2}, {"round": 8}, {"reason": "no sentence"}, {"entries": ["start:native"]}, {"more": 1}):
        with pytest.raises((AssertionError, ValueError)):
            _check_corrections([good | change], p)
    with pytest.raises(AssertionError):
        _check_corrections([good, good], p)
