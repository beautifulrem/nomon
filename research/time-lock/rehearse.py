"""Shows on testnet what the chain reader, `nomon submit` and the outbox do there (WP-10, and the outbox of WP-11).

    uv run research/time-lock/rehearse.py --wallet WALLET --out research/time-lock/rehearsal.json

BT_WALLET_PATH names the folder of the wallets. It signs with the hotkey of the wallet and takes half an hour, most of
it waiting:
1. Each endpoint alone gives the same hotkeys and commitments at one finalized block with a known hash.
2. A claim is sealed with the function behind `nomon submit`, on a clock of its own: rounds of 50 blocks, the first
   cutoff 45 blocks ahead, sealed for one round. So it opens after about 20 minutes and not after days. It is read at
   its cutoff as entries are read, and opened with the signature of its drand round.
3. The three texts of a validator are written through the outbox and read back, and a round is signed.

The hotkey may hold nothing on chain but the texts of an earlier rehearsal, because whatever stands there is
overwritten. The texts name round 999,999,999, which no round will have. `--out` gets what was seen, step by step.
"""

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
import tomllib
from dataclasses import asdict
from pathlib import Path

import bittensor as bt
from bittensor.sp_core import Keypair

from nomon import cli
from nomon.chain import Chain, open_seal
from nomon.outbox import LETTERS, Outbox
from spec.codes import Refused
from spec.entries import cutoff_block, drand_time, open_claim
from spec.formats import digest, dump, read_text, tagged, write_text
from spec.params import load, names

ROOT = Path(__file__).resolve().parents[2]
ROUND, ADDRESS = 999_999_999, "https://example.org/rehearsal"
FAST = {"round_blocks": 50, "sealed_rounds": 1, "reveal_reserve_blocks": 10, "open_blocks": 25}
AHEAD = 45  # blocks from now to the cutoff of the rehearsal


def patient(call, *args):
    """The answer, as soon as the chain can give it."""
    while True:
        try:
            return call(*args)
        except Refused as error:
            if error.code != "I_CHAIN":
                raise
            print(f"  waiting: {error}"[:200], flush=True)
            time.sleep(12)


def sha(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def alone(network: dict, at) -> dict:
    """What each endpoint says by itself about one block, as hashes. They have to be the same."""
    said = {}
    for url in network["endpoints"]:
        one = Chain(network | {"endpoints": [url]})
        held = patient(one.block, at.number, at.hash)
        said[url] = {"hotkeys": sha(patient(one.hotkeys, held)), "commitments": sha(patient(one.commitments, held))}
    assert len({sha(answer) for answer in said.values()}) == 1, said
    return said


def rehearsal_only(fields: list) -> bool:
    try:
        texts = [read_text(bytes.fromhex(data).decode()) for _, data, _ in fields]
    except ValueError:
        return False
    return all(kind == "raw" for kind, _, _ in fields) and all(t[0] in LETTERS and t[1] == ROUND for t in texts)


def bundle(folder: Path, hotkey: str) -> str:
    """Four files as a miner has them, and the hash of the manifest. The modules are no codec: nobody fetches them."""
    parts = {"LICENSE": b"text of the licence", "pack.wasm": b"\0asm-pack", "unpack.wasm": b"\0asm-unpack"}
    for name, content in parts.items():
        (folder / name).write_bytes(content)
    files = {name: {"sha256": hashlib.sha256(c).hexdigest(), "size": len(c)} for name, c in parts.items()}
    manifest = {
        "build": {"command": "make", "image": "docker.io/library/rust@sha256:" + "ab" * 32},
        "domains": "nw",
        "files": files,
        "hotkey": hotkey,
        "licence": names("licences")[0],
        "name": "rehearsal",
        "source": {"commit": "12" * 20, "url": "https://example.org/source"},
        "terms": 1,
        "v": 1,
    }
    (folder / "manifest.json").write_bytes(dump("manifest", manifest))
    return digest("manifest", dump("manifest", manifest))


def sealed_claim(network: dict, chain: Chain, wallet, head) -> dict:
    hotkey, p = wallet.hotkey.ss58_address, load("testnet") | FAST
    fast = Chain(network | {"first_cutoff": head.number + AHEAD})
    with tempfile.TemporaryDirectory() as folder:
        manifest = bundle(Path(folder), hotkey)
        # Close to the first cutoff the command waits and enters the next round. Its answer says which one it was.
        number = cutoff_block(cli.submit(fast, p, Path(folder), ADDRESS, wallet), head.number + AHEAD, p)
    print(f"  on chain; waiting for the cutoff block {number} to be final", flush=True)
    while patient(fast.head).number < number:
        time.sleep(12)
    cutoff = patient(fast.block, number)
    entries = patient(fast.entries, cutoff, p)
    (entry,) = [row for row in entries if row["hotkey"] == hotkey]
    ((kind, sealed, opens),) = entry["fields"]
    landed = patient(chain.block, entry["block"])
    seen = {"block": asdict(landed), "cutoff": asdict(cutoff), "entries_at_cutoff": len(entries)}
    seen |= {"kind": kind, "drand_round": opens, "moment": drand_time(opens), "sealed": sealed}
    print(f"  sealed in block {entry['block']}, opens at {drand_time(opens)}", flush=True)

    while (signature := patient(chain.signature, opens)) is None:
        time.sleep(12)
    seen["signature_after_seconds"] = int(time.time()) - drand_time(opens)
    seen["pulse_on_chain"] = patient(lambda: any(chain.answers(lambda link: link.query(("Drand", "Pulses"), [opens]))))
    content = open_seal(sealed, opens, signature)
    # The last moment is that of the block `open_blocks` after the cutoff of the opening round, here by the clock.
    last = cutoff.time + (p["sealed_rounds"] * p["round_blocks"] + p["open_blocks"]) * network["block_seconds"]
    assert open_claim(content, opens, last, hotkey) == ("r", "nw", manifest, hotkey, ADDRESS)
    seen |= {"signature": signature, "claim": (content or b"").decode()}

    # The chain opens the field by itself as well and keeps the text. An earlier rehearsal left the same text there.
    while not (blocks := [b for text, b in revealed(chain, hotkey) if text == seen["claim"] and b > entry["block"]]):
        time.sleep(12)
    return seen | {"revealed_by_chain": asdict(patient(chain.block, max(blocks)))}


def revealed(chain: Chain, hotkey: str) -> list:
    """What the chain itself has opened for a hotkey, as text and block, at the finalized head."""
    at, item = patient(chain.head), ("Commitments", "RevealedCommitments")
    return (
        patient(chain.agreed, lambda link: link.query(item, [chain.network["netuid"], hotkey], block=at.number)) or []
    )


def texts_and_signature(network: dict, chain: Chain, wallet, folder: Path, mark: str) -> dict:
    hotkey, box = wallet.hotkey.ss58_address, Outbox(folder / "outbox.db", chain, wallet)
    hashes = [tagged("rehearsal", mark, name) for name in ("candidates", "bundles", "tasks", "results")]
    texts = [write_text("l", ROUND, *hashes[:2]), write_text("t", ROUND, hashes[2]), write_text("s", ROUND, hashes[3])]
    for text in texts:
        deadline = patient(chain.head).number + 60
        block = patient(box.commit, text, deadline)
        assert block is not None and block <= deadline, text
        print(f"  {text[:20]}... in block {block}", flush=True)
    rows = box.db.execute(
        "SELECT key, deadline, state, expires, block FROM outbox WHERE kind = 'commit' ORDER BY id"
    ).fetchall()
    at = patient(chain.block, rows[-1][-1])
    (mine,) = [row for row in patient(chain.commitments, at) if row["hotkey"] == hotkey]
    assert [bytes.fromhex(data).decode() for _, data, _ in mine["fields"]] == texts
    seen = {"outbox": rows, "read_back_at": asdict(at), "fields": mine["fields"], "each_endpoint": alone(network, at)}

    # Nothing leaves here. It shows how many bytes the hotkey signs for a commitment like the one above.
    prepared = patient(chain.prepare, hotkey, mine["fields"], at.number + 1_000)
    assert prepared is not None
    seen |= {"call_bytes": len(prepared.unsigned.call_data), "signed_bytes": len(prepared.unsigned.payload)}

    round_json = json.dumps({"rehearsal": mark}).encode()
    signature = box.sign(round_json)
    assert box.sign(round_json) == signature
    assert Keypair(ss58_address=hotkey).verify(bytes.fromhex(digest("round", round_json)), bytes.fromhex(signature))
    return seen | {"round_hash": digest("round", round_json), "round_signature": signature}


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--wallet", required=True, help="name of the wallet; only its hotkey signs")
    parser.add_argument("--wallet-hotkey", default="default")
    parser.add_argument("--out", type=Path, required=True, help="JSON file for what was seen")
    args = parser.parse_args()

    network = tomllib.loads((ROOT / "networks.toml").read_text())["testnet"]
    wallet = bt.Wallet(name=args.wallet, hotkey=args.wallet_hotkey, path=os.environ["BT_WALLET_PATH"])
    hotkey, chain, seen = wallet.hotkey.ss58_address, Chain(network), {}

    def record(**facts):
        seen.update(facts)
        args.out.write_text(json.dumps(seen, indent=1) + "\n")

    head = patient(chain.head)
    standing = [row["fields"] for row in patient(chain.commitments, head) if row["hotkey"] == hotkey]
    if hotkey not in patient(chain.hotkeys, head) or not all(map(rehearsal_only, standing)):
        print(f"{hotkey} is not registered, or holds something on chain that a rehearsal would overwrite.")
        return 1
    print(f"1. One list at block {head.number}", flush=True)
    record(genesis=network["genesis"], netuid=network["netuid"], hotkey=hotkey, head=asdict(head))
    record(each_endpoint_at_head=alone(network, head))
    print("2. A sealed claim", flush=True)
    record(sealed_claim=sealed_claim(network, chain, wallet, head))
    print("3. The texts of a validator", flush=True)
    with tempfile.TemporaryDirectory() as folder:
        record(validator=texts_and_signature(network, chain, wallet, Path(folder), head.hash))
    print(f"Done. {args.out} has what was seen.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
