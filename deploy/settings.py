"""Compare the owner's settings of the subnet with the chain, and send the differences when asked.

    uv run deploy/settings.py testnet            prints both sides; exit code 1 if they differ
    uv run deploy/settings.py testnet --apply    signs each difference with the owner's coldkey, then compares again

A value changes only in deploy/settings/<network>.toml. The call hash printed for each transaction names exactly what
was signed (GOV-02).
"""

import argparse
import os
import sys
import time
import tomllib
from pathlib import Path

import bittensor as bt

ROOT = Path(__file__).resolve().parent.parent
TRIES = 3
FREEZE_SECONDS = 150  # the chain refuses settings in the last 10 blocks of an epoch


def flat(table: dict) -> dict:
    """{"hyperparameters.tempo": 360, ...}, in the order of the file."""
    return {f"{group}.{name}": value for group, entries in table.items() for name, value in entries.items()}


def on_chain(sub: bt.Subtensor, netuid: int) -> dict:
    pallet = "SubtensorModule"
    return flat(
        {
            "hyperparameters": {
                **sub.read("subnet_hyperparameters", netuid=netuid),
                "max_allowed_uids": sub.query((pallet, "MaxAllowedUids"), [netuid]),
            },
            # Nothing is stored for a burn that was never switched on.
            "commitments": {"burn": bool((sub.read("commit_burn", netuid=netuid) or {}).get("enabled"))},
            "mechanisms": {"split": sub.read("mechanism_emission_split", netuid=netuid)},
            "identity": sub.query((pallet, "SubnetIdentitiesV3"), [netuid]) or {},
        }
    )


def differences(wanted: dict, found: dict) -> list[str]:
    return [name for name, value in wanted.items() if found.get(name) != value]


def calls(netuid: int, wanted: dict, names: list[str], mechanisms: int) -> list:
    """The transactions that remove the differences, in the order of the file."""
    out = [
        bt.SetHyperparameter(netuid=netuid, name=name.split(".")[1], value=wanted[name])
        for name in names
        if name.startswith("hyperparameters.")
    ]
    if "commitments.burn" in names:
        out.append(bt.SetCommitBurn(netuid=netuid, name="enabled", value=wanted["commitments.burn"]))
    if "mechanisms.split" in names:
        split = wanted["mechanisms.split"]
        if mechanisms != len(split):
            out.append(bt.SetMechanismCount(netuid=netuid, mechanism_count=len(split)))
        out.append(bt.calls.AdminUtils.sudo_set_mechanism_emission_split(netuid=netuid, maybe_split=split))
    if any(name.startswith("identity.") for name in names):
        identity = {name.split(".")[1]: value for name, value in wanted.items() if name.startswith("identity.")}
        out.append(bt.SetSubnetIdentity(netuid=netuid, **identity))
    return out


def send(sub: bt.Subtensor, call, wallet: bt.Wallet) -> bool:
    raw = isinstance(call, bt.calls.Call)
    composed = sub.compose(call) if raw else sub.plan(call, wallet).call
    print(f"call 0x{bytes(composed.call_hash).hex()}  {call if raw else call.summary()}")
    for attempt in range(TRIES):
        if attempt:
            time.sleep(FREEZE_SECONDS)
        result = sub.submit_call(call, wallet) if raw else sub.execute(call, wallet)
        print(f"  {'included as ' + str(result.extrinsic_id) if result.success else 'refused: ' + result.message}")
        if result.success:
            return True
    return False


def wallet_path() -> str:
    """Where btcli looks for the wallets as well: in the folder that BT_WALLET_PATH names, or else in the SDK's."""
    return os.environ.get("BT_WALLET_PATH") or str(Path.home() / ".bittensor" / "wallets")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("network")
    parser.add_argument("--apply", action="store_true", help="sign and send the differences")
    parser.add_argument("--wallet", default="diffgolf_owner")
    parser.add_argument("--wallet-path", default=wallet_path())
    args = parser.parse_args()

    network = tomllib.loads((ROOT / "networks.toml").read_text())[args.network]
    wanted = flat(tomllib.loads((ROOT / "deploy" / "settings" / f"{args.network}.toml").read_text()))
    sub, netuid = bt.Subtensor(network=network["endpoints"][0]), network["netuid"]
    if sub.query(("System", "BlockHash"), [0]) != network["genesis"]:
        sys.exit("this is another chain")
    names = differences(wanted, on_chain(sub, netuid))
    if args.apply and names:
        wallet = bt.Wallet(name=args.wallet, path=args.wallet_path)
        for call in calls(netuid, wanted, names, sub.read("mechanism_count", netuid=netuid)):
            if not send(sub, call, wallet):
                sys.exit("stopped at the first call that the chain refused")
    found = on_chain(sub, netuid)
    for name, value in wanted.items():
        print(f"{'ok   ' if found.get(name) == value else 'DIFF '} {name:45} file {value!r}  chain {found.get(name)!r}")
    return bool(differences(wanted, found))


if __name__ == "__main__":
    sys.exit(main())
