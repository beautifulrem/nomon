"""Read coldkey totals at one finalized Finney block. Never replace a good file with a partial read.

uv run --locked python research/steering/stake_distribution.py [block [scratch-directory]]
"""

import asyncio
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory

import bittensor as bt
from bittensor._transport.errors import RpcPolicyRejection

from nomon.chain import KEYS, SUBTENSOR, Pages

OUT = Path(__file__).with_name("stake.json")
URL = "wss://archive.chain.opentensor.ai:443"
GENESIS = "0x2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03"


def store(path, data):
    with NamedTemporaryFile("w", dir=path.parent, delete=False) as pending:
        pending.write(json.dumps(data, indent=1) + "\n")
    Path(pending.name).replace(path)


async def cached(path, read, *args):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError:
        rows = await read(*args)
        store(path, rows)
        return rows


async def request(method, *args):
    for pause in (2, 5, 10, 30, 60):
        try:
            return await method(*args)
        except RpcPolicyRejection:
            await asyncio.sleep(pause)
    return await method(*args)


async def _part(raw, prefix, block_hash):
    start, result = prefix, []
    while True:
        rows = await request(raw.rpc_request, "state_getKeysPaged", [prefix, KEYS, start, block_hash])
        for k in rows:
            key = bytes.fromhex(k[2:])
            if len(key) != 130 or not k.startswith(prefix) or k <= start:
                raise ValueError("unexpected AlphaV2 key")
            result.append((int.from_bytes(key[-2:], "little"), raw.ss58_encode(key[-34:-2]), key[48:80].hex()))
            start = k
        if len(rows) < KEYS:
            return result


async def positions(raw, block_hash, cohort, cache):
    """Only keys are needed. AlphaV2 has two Blake2_128Concat accounts followed by the little-endian netuid."""
    codec = await raw._runtimes.codec_at(block_hash)
    prefix = "0x" + codec.storage_key(codec.storage_entry(SUBTENSOR, "AlphaV2"), []).hex()
    keys, counts, pools = defaultdict(set), Counter(), defaultdict(set)
    gate = asyncio.Semaphore(2)

    async def page(first):
        path = cache / f"part{first:03d}.json"
        async with gate:
            rows = await cached(path, _part, raw, prefix + f"{first:02x}", block_hash)
        for n, cold, hot in rows:
            if n in cohort:
                keys[n].add(cold)
                pools[n].add(hot)
                counts[n] += 1

    await asyncio.gather(*(page(i) for i in range(256)))
    return keys, {n: counts[n] + len(pools[n]) for n in cohort}, pools


async def unassigned(snap, raw, pools, totals, tolerance, cache):
    """Some hotkeys have alpha but no positions. Verify each material gap with a separate, hotkey-specific read."""
    balances = await cached(cache / "pools.json", request, snap.query_map, (SUBTENSOR, "TotalHotkeyAlpha"))
    sums, empty = Counter(), Counter()
    for (hot, n), value in balances:
        sums[n] += value
        if n in pools and value > tolerance[n] and raw.ss58_decode(hot) not in pools[n]:
            positions = await request(snap.query_map, (SUBTENSOR, "AlphaV2"), [hot])
            if any(net == n for (_, net), _ in positions):
                raise ValueError(f"missing position on subnet {n}")
            empty[n] += value
    if sums != Counter(totals):
        raise ValueError("hotkey pools do not add up to TotalAlphaStaked")
    return empty


async def _amounts(snap, n, batch):
    rows = await request(snap.runtime, ("StakeInfoRuntimeApi", "get_stake_availability_for_coldkeys"), [batch, [n]])
    return {k: row[n]["total"] if n in row else 0 for k, row in rows.items()}


async def summary(snap, n, keys, tolerance, owner, total, cache):
    """One amount for every delegator across all its hotkeys, including locked alpha."""
    amounts = {}
    for i in range(0, len(keys), KEYS):
        batch = keys[i : i + KEYS]
        rows = await cached(cache / f"amounts{n}-{i}.json", _amounts, snap, n, batch)
        if rows.keys() != set(batch):
            raise ValueError(f"missing coldkey on subnet {n}")
        amounts.update({k: value for k, value in rows.items() if value})
    lost = total - sum(amounts.values())
    if not 0 <= lost <= tolerance:
        raise ValueError(f"subnet {n} is missing {lost} rao")
    excluded = amounts.pop(owner, 0)
    return {
        "total": total,
        "rounding": lost,
        "tolerance": tolerance,
        "owner": excluded,
        "holders": len(amounts),
        "largest": max(amounts.values(), default=0),
    }


async def read(block, scratch):
    api = Pages(URL, fallback_endpoints=[], archive_endpoints=[])
    async with bt.Client(URL, substrate=api) as client:
        final = await client.finalized_block()
        if block is None:
            block = final
        if block > final or await client.query(("System", "BlockHash"), [0]) != GENESIS:
            raise ValueError("expected a final block of Finney")
        snap = await client.at(block)
        h = await api.raw.rpc_request("chain_getBlockHash", [block])
        timestamp = await snap.query(("Timestamp", "Now")) // 1000
        owners = dict(await snap.query_map((SUBTENSOR, "SubnetOwner")))
        totals = dict(await snap.query_map((SUBTENSOR, "TotalAlphaStaked")))
        print(block, h, timestamp, flush=True)
        cohort = {n for n in totals if n and totals[n]}
        if len(cohort) < len(json.loads(OUT.with_name("hotkeys.json").read_text())["subnets"]):
            raise ValueError("fewer subnets than in the original measurement")
        cache = scratch / h
        cache.mkdir(parents=True, exist_ok=True)
        keys, tolerance, pools = await positions(api.raw, h, cohort, cache)
        empty = await unassigned(snap, api.raw, pools, totals, tolerance, cache)
        gate = asyncio.Semaphore(2)

        async def one(n):
            async with gate:
                row = await summary(snap, n, sorted(keys[n]), tolerance[n], owners[n], totals[n] - empty[n], cache)
                row["unassigned"] = empty[n]
                row["total"] = totals[n]
                print(n, row["holders"], flush=True)
                return str(n), row

        subnets = dict(await asyncio.gather(*(one(n) for n in sorted(cohort))))
    return {"network": "finney", "block": block, "hash": h, "timestamp": timestamp, "subnets": subnets}


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        data = asyncio.run(
            read(int(sys.argv[1]) if len(sys.argv) > 1 else None, Path(sys.argv[2] if len(sys.argv) > 2 else tmp))
        )
    store(OUT, data)
    print(data["block"], len(data["subnets"]), "read")
