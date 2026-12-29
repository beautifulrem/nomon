"""How far off is a guess of the time of a block that is one or four days ahead? (X12)

    uv run research/time-lock/block_times.py testnet    writes block_times_testnet.csv and prints the errors

A miner who seals a claim has to turn a block number into a time. The guess is: now plus 12 seconds for each block.
Reads the clock of every 300th block of the last 90 days from an archive node, slowly, because that node limits
work on old blocks. Read only. A run that was stopped goes on where it ended.
"""

import asyncio
import csv
import json
import sys
import time
from pathlib import Path

import websockets

HERE = Path(__file__).resolve().parent
ENDPOINTS = {"testnet": "wss://test.chain.opentensor.ai:443", "finney": "wss://archive.chain.opentensor.ai:443"}
NOW = "0xf0c365c3cf59d671eb72da0e7a4113c49f1f0515f462cdcf84e0f1d6045dfcbb"  # storage key of Timestamp.Now
STEP, DAY = 300, 7_200
SPAN = (90 + 4) * DAY
AT_ONCE, PAUSE, REFUSED_PAUSE = 25, 5, 60


async def ask(ws, calls: list[tuple[str, list]]) -> list:
    for i, (method, params) in enumerate(calls):
        await ws.send(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}))
    out = [None] * len(calls)
    for _ in calls:
        reply = json.loads(await asyncio.wait_for(ws.recv(), 60))
        if "error" in reply:
            raise RuntimeError(reply["error"])
        out[reply["id"]] = reply["result"]
    return out


async def last_block(url: str) -> int:
    async with websockets.connect(url) as ws:
        (head,) = await ask(ws, [("chain_getFinalizedHead", [])])
        (header,) = await ask(ws, [("chain_getHeader", [head])])
        return int(header["number"], 16) // STEP * STEP


async def clocks(url: str, blocks: list[int]) -> list[tuple[int, int]]:
    async with websockets.connect(url, max_size=2**24) as ws:
        (hashes,) = await ask(ws, [("chain_getBlockHash", [blocks])])
        values = await ask(ws, [("state_getStorage", [NOW, h]) for h in hashes])
    return [(b, int.from_bytes(bytes.fromhex(v[2:]), "little")) for b, v in zip(blocks, values, strict=True)]


def read(network: str, path: Path) -> list[tuple[int, int]]:
    """All rows of the file; what is missing is fetched first. The file fixes the last block when it is begun."""
    url = ENDPOINTS[network]
    if not path.exists():
        path.write_text(f"block,unix_ms\n{asyncio.run(last_block(url)) - SPAN},\n")
    with path.open() as f:
        rows = {int(b): int(t) for b, t in list(csv.reader(f))[1:] if t}
    first = int(path.read_text().split("\n")[1].split(",")[0])
    missing = [b for b in range(first, first + SPAN + 1, STEP) if b not in rows]
    while missing:
        try:
            rows |= dict(asyncio.run(clocks(url, missing[:AT_ONCE])))
        except (RuntimeError, OSError, TimeoutError, websockets.WebSocketException) as error:
            print(f"{len(missing)} missing, waiting: {str(error)[:80]}", file=sys.stderr, flush=True)
            time.sleep(REFUSED_PAUSE)
            continue
        missing = missing[AT_ONCE:]
        part = path.with_suffix(".part")
        with part.open("w", newline="") as f:
            csv.writer(f, lineterminator="\n").writerows([("block", "unix_ms"), *sorted(rows.items())])
        part.replace(path)
        time.sleep(PAUSE)
    return sorted(rows.items())


def errors(rows: list[tuple[int, int]], blocks_ahead: int) -> list[float]:
    """Seconds by which the block came later than guessed, for every block that we know both ends of."""
    ahead = blocks_ahead // STEP
    return [(rows[i + ahead][1] - rows[i][1]) / 1000 - blocks_ahead * 12 for i in range(len(rows) - ahead)]


def main(network: str) -> None:
    rows = read(network, HERE / f"block_times_{network}.csv")
    for days in (1, 4):
        found = sorted(errors(rows, days * DAY))
        pick = {q: found[min(len(found) - 1, int(q * len(found)))] for q in (0, 0.01, 0.5, 0.95, 0.99, 1)}
        print(f"{network}, {days} day(s) ahead, {len(found)} guesses, minutes late:", end=" ")
        print(", ".join(f"{q:.0%} {s / 60:.1f}" for q, s in pick.items()))


if __name__ == "__main__":
    main(sys.argv[1])
