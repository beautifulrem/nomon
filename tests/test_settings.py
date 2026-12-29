import hashlib
import re
from types import SimpleNamespace

import bittensor as bt
import pytest

from deploy import settings as settings_mod
from deploy.settings import (
    ROOT,
    calls,
    connect_network,
    differences,
    flat,
    load_settings,
    plan_changes,
    to_raw_call,
    validate_settings,
    verify_readback,
    wallet_path,
)

WANTED = flat(load_settings("testnet"))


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


def test_mainnet_settings_file_is_valid_and_matches_network_rules():
    table = load_settings("mainnet")
    assert validate_settings(table) == []
    hp = table["hyperparameters"]
    assert hp["max_allowed_uids"] == 128
    assert hp["commit_reveal_weights_enabled"] is True
    assert hp["commit_reveal_period"] == 3
    assert hp["min_burn"] == 50_000_000
    assert table["commitments"]["burn"] is False
    assert sum(table["mechanisms"]["split"]) == 65_535


def test_invalid_settings_files_are_refused():
    base = load_settings("testnet")
    assert validate_settings({**base, "extra": {}}) == ["unknown group 'extra'"]
    bad_split = {**base, "mechanisms": {"split": [40_000, 10_000]}}
    assert any("mechanisms.split" in err for err in validate_settings(bad_split))
    bad_uids = {**base, "hyperparameters": {**base["hyperparameters"], "max_allowed_uids": 256}}
    assert any("max_allowed_uids" in err for err in validate_settings(bad_uids))
    bad_burn = {**base, "hyperparameters": {**base["hyperparameters"], "min_burn": -1}}
    assert any("min_burn" in err for err in validate_settings(bad_burn))


def test_connect_network_falls_back_and_refuses_wrong_genesis():
    expected = "0x" + "aa" * 32
    network = {"endpoints": ["wss://down", "wss://wrong", "wss://good"], "genesis": expected}

    class FakeSub:
        def __init__(self, network):
            if network == "wss://down":
                raise OSError("timeout")
            self.genesis = "0x" + "bb" * 32 if network == "wss://wrong" else expected

        def query(self, key, params):
            assert (key, params) == (("System", "BlockHash"), [0])
            return self.genesis

    sub = connect_network(network, factory=FakeSub)
    assert sub.genesis == expected

    with pytest.raises(SystemExit, match="another chain or no endpoint answered"):
        connect_network({"endpoints": ["wss://wrong"], "genesis": expected}, factory=FakeSub)


def test_owner_settings_plan_prints_call_hashes_and_verifies_readback(monkeypatch, capsys):
    class FakeSub:
        def __init__(self, state):
            self.state = state
            self.composed = []

        def read(self, name, **params):
            if name == "mechanism_count":
                return 2
            if name == "subnet_hyperparameters":
                return dict(self.state["hyperparameters"])
            if name == "commit_burn":
                return {"enabled": self.state["commitments"]["burn"]}
            if name == "mechanism_emission_split":
                return list(self.state["mechanisms"]["split"])
            raise KeyError(name)

        def query(self, key, params):
            if key == ("SubtensorModule", "MaxAllowedUids"):
                return self.state["hyperparameters"]["max_allowed_uids"]
            if key == ("SubtensorModule", "SubnetIdentitiesV3"):
                return dict(self.state["identity"])
            raise KeyError(key)

        def compose(self, raw_call):
            assert isinstance(raw_call, bt.calls.Call)
            payload = repr((raw_call.module, raw_call.function, raw_call.params)).encode()
            digest = hashlib.sha256(payload).digest()
            self.composed.append(raw_call)
            return SimpleNamespace(call_hash=digest, data=payload)

    table = load_settings("testnet")
    chain_state: dict[str, dict] = {
        "hyperparameters": {**table["hyperparameters"], "immunity_period": 100},
        "commitments": {"burn": True},
        "mechanisms": {"split": [45_875, 19_660]},
        "identity": dict(table["identity"]),
    }
    sub = FakeSub(chain_state)
    wanted = flat(table)
    planned = plan_changes(sub, 772, wanted, settings_mod.on_chain(sub, 772))
    assert len(planned) == 2
    assert all(re.fullmatch(r"0x[0-9a-f]{64}", h) for _, h in planned)
    assert isinstance(to_raw_call(planned[0][0]), bt.calls.Call)
    assert to_raw_call(planned[0][0]).function == "sudo_set_immunity_period"
    assert to_raw_call(planned[1][0]).function == "sudo_set_commit_burn_enabled"

    # Dry-run main prints DIFF lines and call hashes without calling execute/submit_call.
    monkeypatch.setattr(settings_mod, "connect_network", lambda _: sub)
    monkeypatch.setattr(settings_mod, "send", lambda *_: pytest.fail("dry-run must never sign"))
    assert settings_mod.main(["testnet", "--dry-run"]) == 1
    out = capsys.readouterr().out
    assert "DIFF  hyperparameters.immunity_period" in out
    assert f"call {planned[0][1]}" in out
    assert f"call {planned[1][1]}" in out

    # Read-back detects remaining mismatch, then passes once chain matches file.
    _, remaining = verify_readback(sub, 772, wanted)
    assert remaining == ["hyperparameters.immunity_period", "commitments.burn"]
    chain_state["hyperparameters"]["immunity_period"] = 65_535
    chain_state["commitments"]["burn"] = False
    _, remaining = verify_readback(sub, 772, wanted)
    assert remaining == []
    assert settings_mod.main(["testnet"]) == 0


def test_apply_refuses_to_sign_in_ci(monkeypatch):
    monkeypatch.setenv("CI", "true")
    with pytest.raises(SystemExit, match="refusing to sign owner settings in CI"):
        settings_mod.main(["testnet", "--apply"])
    monkeypatch.delenv("CI")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(SystemExit, match="refusing to sign owner settings in CI"):
        settings_mod.main(["testnet", "--apply"])


def test_apply_requires_readback_match(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    table = load_settings("testnet")
    chain_state: dict[str, dict] = {
        "hyperparameters": {**table["hyperparameters"], "immunity_period": 100},
        "commitments": dict(table["commitments"]),
        "mechanisms": dict(table["mechanisms"]),
        "identity": dict(table["identity"]),
    }

    class FakeSub:
        def read(self, name, **params):
            if name == "mechanism_count":
                return 2
            if name == "subnet_hyperparameters":
                return dict(chain_state["hyperparameters"])
            if name == "commit_burn":
                return {"enabled": chain_state["commitments"]["burn"]}
            if name == "mechanism_emission_split":
                return list(chain_state["mechanisms"]["split"])
            raise KeyError(name)

        def query(self, key, params):
            if key == ("SubtensorModule", "MaxAllowedUids"):
                return chain_state["hyperparameters"]["max_allowed_uids"]
            if key == ("SubtensorModule", "SubnetIdentitiesV3"):
                return dict(chain_state["identity"])
            raise KeyError(key)

        def compose(self, raw_call):
            return SimpleNamespace(call_hash=b"\x11" * 32)

    sub = FakeSub()
    monkeypatch.setattr(settings_mod, "connect_network", lambda _: sub)
    monkeypatch.setattr(bt, "Wallet", lambda **_: SimpleNamespace(name="owner"))
    monkeypatch.setattr(settings_mod, "send", lambda *_: True)
    # Chain read-back still shows immunity_period=100, so main must return 1.
    assert settings_mod.main(["testnet", "--apply"]) == 1

    def apply_and_update(*_):
        chain_state["hyperparameters"]["immunity_period"] = 65_535
        return True

    monkeypatch.setattr(settings_mod, "send", apply_and_update)
    assert settings_mod.main(["testnet", "--apply"]) == 0


def test_nightly_workflow_compares_testnet_settings_read_only():
    path = ROOT / ".github" / "workflows" / "settings-check.yml"
    text = path.read_text()
    assert "cron:" in text
    assert "permissions: {}" in text
    assert "contents: read" in text
    assert "uv run --locked deploy/settings.py testnet" in text
    assert "install_args: uv " in text, "a tool that is not needed can fail the comparison"
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "--apply" not in code
    uses = re.findall(r"uses:\s*(\S+)", text)
    assert uses and all(re.fullmatch(r"[^@]+@[0-9a-f]{40}", ref) for ref in uses)
