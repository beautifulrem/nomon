"""Compare the owner's settings of the subnet with the chain, and send the differences when asked.

    uv run deploy/settings.py testnet            prints both sides and pending call hashes; exit code 1 if they differ
    uv run deploy/settings.py testnet --apply    signs each difference outside CI, then reads back and compares again

A value changes only in deploy/settings/<network>.toml. The call hash printed for each transaction names exactly what
will be or was signed (GOV-02).
"""

import argparse
import os
import sys
import time
import tomllib
from pathlib import Path
from typing import Any

import bittensor as bt
from bittensor.intents.hyperparameters import OWNER_HYPERPARAMETERS

ROOT = Path(__file__).resolve().parent.parent
TRIES = 3
FREEZE_SECONDS = 150  # the chain refuses settings in the last 10 blocks of an epoch
REQUIRED_GROUPS = ("hyperparameters", "commitments", "mechanisms", "identity")
IDENTITY_FIELDS = ("subnet_name", "github_repo", "subnet_url", "subnet_contact", "description")
SPLIT_TOTAL = 65_535
MAX_TWO_MECH_UIDS = 128


def flat(table: dict) -> dict:
    """{"hyperparameters.tempo": 360, ...}, in the order of the file."""
    return {f"{group}.{name}": value for group, entries in table.items() for name, value in entries.items()}


def _is_int(value: object, low: int = 0, high: int | None = None) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= low and (high is None or value <= high)


def validate_settings(table: dict) -> list[str]:
    """Return schema errors for a deploy/settings/<network>.toml table."""
    errors = [f"unknown group {group!r}" for group in table if group not in REQUIRED_GROUPS]
    errors += [f"missing group {group!r}" for group in REQUIRED_GROUPS if not isinstance(table.get(group), dict)]
    if errors:
        return errors

    hp = table["hyperparameters"]
    if not _is_int(hp.get("max_allowed_uids"), 1, MAX_TWO_MECH_UIDS):
        errors.append(f"hyperparameters.max_allowed_uids must be an int in 1..{MAX_TWO_MECH_UIDS}")
    errors += [
        f"hyperparameters.{flag} must be a bool"
        for flag in ("registration_allowed", "commit_reveal_weights_enabled")
        if not isinstance(hp.get(flag), bool)
    ]
    errors += [
        f"hyperparameters.{field} must be a non-negative int"
        for field in ("immunity_period", "commit_reveal_period", "weights_version")
        if not _is_int(hp.get(field))
    ]
    if "min_burn" in hp and not _is_int(hp["min_burn"]):
        errors.append("hyperparameters.min_burn must be a non-negative int (rao)")
    errors += [f"unknown owner hyperparameter {name!r}" for name in hp if name not in OWNER_HYPERPARAMETERS]
    if not isinstance(table["commitments"].get("burn"), bool):
        errors.append("commitments.burn must be a bool")
    split = table["mechanisms"].get("split")
    if not (
        isinstance(split, list) and len(split) == 2 and all(_is_int(v) for v in split) and sum(split) == SPLIT_TOTAL
    ):
        errors.append(f"mechanisms.split must be two non-negative ints summing to {SPLIT_TOTAL}")
    identity = table["identity"]
    errors += [
        f"identity.{field} must be a non-empty string"
        for field in IDENTITY_FIELDS
        if not (isinstance(identity.get(field), str) and identity[field].strip())
    ]
    return errors


def load_settings(name: str, root: Path = ROOT) -> dict:
    """Load and validate deploy/settings/<name>.toml."""
    path = root / "deploy" / "settings" / f"{name}.toml"
    table = tomllib.loads(path.read_text())
    if errors := validate_settings(table):
        raise ValueError(f"{path}: " + "; ".join(errors))
    return table


def in_ci() -> bool:
    """Whether execution runs inside a CI environment where owner signing is forbidden."""
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def connect_network(network: dict, factory=bt.Subtensor) -> Any:
    """Connect to the first endpoint whose genesis hash matches networks.toml."""
    problems = []
    for endpoint in network["endpoints"]:
        try:
            sub = factory(network=endpoint)
            genesis = sub.query(("System", "BlockHash"), [0])
        except (OSError, bt.BittensorError, TimeoutError) as error:
            problems.append(f"{endpoint}: {error}")
            continue
        if genesis == network["genesis"]:
            return sub
        problems.append(f"{endpoint}: wrong genesis {genesis}")
    raise SystemExit("this is another chain or no endpoint answered: " + "; ".join(problems))


def on_chain(sub: Any, netuid: int) -> dict:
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


def to_raw_call(call) -> bt.calls.Call:
    """Convert an owner intent into its raw pallet call so call hashes work without a wallet."""
    if isinstance(call, bt.calls.Call):
        return call
    if isinstance(call, bt.SetHyperparameter):
        method, is_bool = OWNER_HYPERPARAMETERS[call.name]
        value = bool(call.value) if is_bool else int(call.value)
        return getattr(bt.calls.AdminUtils, method)(call.netuid, value)
    if isinstance(call, bt.SetCommitBurn) and call.name == "enabled":
        return bt.calls.AdminUtils.sudo_set_commit_burn_enabled(
            netuid=call.netuid, mecid=call.mechid, channel=call.channel, enabled=bool(call.value)
        )
    if isinstance(call, bt.SetMechanismCount):
        return bt.calls.AdminUtils.sudo_set_mechanism_count(netuid=call.netuid, mechanism_count=call.mechanism_count)
    if isinstance(call, bt.SetSubnetIdentity):
        return bt.calls.SubtensorModule.set_subnet_identity(
            netuid=call.netuid,
            subnet_name=call.subnet_name.encode(),
            github_repo=call.github_repo.encode(),
            subnet_contact=call.subnet_contact.encode(),
            subnet_url=call.subnet_url.encode(),
            discord=call.discord.encode(),
            description=call.description.encode(),
            logo_url=call.logo_url.encode(),
            additional=call.additional.encode(),
        )
    raise TypeError(f"unsupported call type: {type(call).__name__}")


def call_summary(call) -> str:
    return str(call) if isinstance(call, bt.calls.Call) else call.summary()


def call_hash_hex(sub: Any, call) -> str:
    """SCALE call hash (0x-prefixed hex) of the exact call payload to be signed."""
    composed = sub.compose(to_raw_call(call))
    return "0x" + bytes(composed.call_hash).hex()


def plan_changes(sub: Any, netuid: int, wanted: dict, found: dict) -> list[tuple[object, str]]:
    """Build ordered owner calls and their SCALE call hashes for every difference against chain state."""
    names = differences(wanted, found)
    if not names:
        return []
    mechanisms = sub.read("mechanism_count", netuid=netuid)
    return [(call, call_hash_hex(sub, call)) for call in calls(netuid, wanted, names, mechanisms)]


def verify_readback(sub: Any, netuid: int, wanted: dict) -> tuple[dict, list[str]]:
    """Read settings back from chain and return (chain_state, remaining_diff_keys)."""
    found = on_chain(sub, netuid)
    return found, differences(wanted, found)


def print_comparison(wanted: dict, found: dict) -> None:
    for name, value in wanted.items():
        print(f"{'ok   ' if found.get(name) == value else 'DIFF '} {name:45} file {value!r}  chain {found.get(name)!r}")


def send(sub: bt.Subtensor, call, wallet: bt.Wallet) -> bool:
    raw = isinstance(call, bt.calls.Call)
    composed = sub.compose(call) if raw else sub.plan(call, wallet).call
    print(f"call 0x{bytes(composed.call_hash).hex()}  {call_summary(call)}")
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("network")
    parser.add_argument("--apply", action="store_true", help="sign and send the differences outside CI")
    parser.add_argument("--dry-run", action="store_true", help="show diff and call hashes without signing (default)")
    parser.add_argument("--wallet", default="diffgolf_owner")
    parser.add_argument("--wallet-path", default=wallet_path())
    args = parser.parse_args(argv)

    if args.apply and args.dry_run:
        sys.exit("cannot combine --apply and --dry-run")
    if args.apply and in_ci():
        sys.exit("refusing to sign owner settings in CI; sign outside CI")

    networks = tomllib.loads((ROOT / "networks.toml").read_text())
    if args.network not in networks:
        print(f"{args.network} is not configured in networks.toml", file=sys.stderr)
        return 2
    network = networks[args.network]
    wanted = flat(load_settings(args.network))
    sub, netuid = connect_network(network), network["netuid"]

    current = on_chain(sub, netuid)
    planned = plan_changes(sub, netuid, wanted, current)
    if args.apply and planned:
        wallet = bt.Wallet(name=args.wallet, path=args.wallet_path)
        for call, call_hash in planned:
            print(f"planned {call_hash}  {call_summary(call)}")
            if not send(sub, call, wallet):
                sys.exit("stopped at the first call that the chain refused")
        found, remaining = verify_readback(sub, netuid, wanted)
        print_comparison(wanted, found)
        return int(bool(remaining))

    print_comparison(wanted, current)
    for call, call_hash in planned:
        print(f"call {call_hash}  {call_summary(call)}")
    return int(bool(planned))


if __name__ == "__main__":
    sys.exit(main())
