import tomllib

import bittensor as bt

from deploy.settings import ROOT, calls, differences, flat, wallet_path

WANTED = flat(tomllib.loads((ROOT / "deploy" / "settings" / "testnet.toml").read_text()))


def test_nothing_is_sent_when_the_chain_already_agrees():
    assert differences(WANTED, dict(WANTED, extra=1)) == []
    assert calls(7, WANTED, [], 2) == []


def test_a_new_subnet_gets_the_limit_of_uids_first_and_the_split_after_the_count():
    names = differences(WANTED, {})
    assert names == list(WANTED)
    sent = calls(7, WANTED, names, 1)
    assert (sent[0].name, sent[0].value) == ("max_allowed_uids", 128)
    count, split, identity = sent[-3:]
    assert isinstance(count, bt.SetMechanismCount) and count.mechanism_count == 2
    assert split.function == "sudo_set_mechanism_emission_split"
    assert split.params == {"netuid": 7, "maybe_split": [45_875, 19_660]}
    assert identity.subnet_name == "Nomon"


def test_one_changed_identity_field_sends_the_whole_identity():
    (sent,) = calls(7, WANTED, ["identity.subnet_url"], 2)
    assert sent.github_repo == WANTED["identity.github_repo"]


def test_the_split_gives_seventy_percent_to_the_base_weights():
    base, steered = WANTED["mechanisms.split"]
    assert base + steered == 65_535
    assert round(base / 65_535, 4) == 0.7


def test_a_commit_burn_that_somebody_turned_on_is_turned_off_again():
    (sent,) = calls(7, WANTED, ["commitments.burn"], 2)
    assert isinstance(sent, bt.SetCommitBurn)
    assert (sent.netuid, sent.mechid, sent.channel, sent.name, sent.value) == (7, 0, 0, "enabled", False)


def test_the_wallets_are_looked_for_where_btcli_looks_for_them(monkeypatch):
    monkeypatch.setenv("BT_WALLET_PATH", "/somewhere/else")
    assert wallet_path() == "/somewhere/else"
    monkeypatch.delenv("BT_WALLET_PATH")
    assert wallet_path() == bt.Wallet().path
