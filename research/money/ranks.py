"""Price, pool and daily emission of every subnet on mainnet at one final block, ordered by price (USE-02).

    uv run --locked python research/money/ranks.py        writes research/money/ranks.json

It only reads. The calculator of the site and the page for miners take rank 48 and rank 80 from the file.
docs/concepts/emission.md takes from it what a new subnet with a small pool would get: the chain's division of new TAO,
computed again with one subnet more.
"""

import json
from datetime import UTC, datetime
from pathlib import Path

from nomon.chain import connect

OUT = Path(__file__).with_name("ranks.json")
ENDPOINT = "wss://entrypoint-finney.opentensor.ai:443"
GENESIS = "0x2f0555cc76fc2840a25a6ea3b9637146806f1f44b090c175ffde2a7e5ab36c03"
BLOCKS_PER_DAY = 7_200
RAO, ONE = 10**9, 2**64  # the chain gives fractions as whole numbers of 2^-64
BAR = 48  # the price gate gives half to the share of this rank (`EmissionBarRank`)
MATURE = 0.95  # of a pool that is only the registration lock, 60 days old. research/reports/05-chain.md, 4.1
POOLS, TARGET = (150, 231, 500, 1_000, 5_000), 10  # TAO, and TAO a day


def split(subnets: dict[int, tuple], depth: float) -> dict[int, float]:
    """The part of the new TAO for each subnet, from (smoothed price, pool, new money in it, whether root lets it have
    TAO). `evaluate_emission_gate` in coinbase/subnet_emissions.rs of release 603, with its flow gate off, as it is.
    The chain keeps its bar for 360 blocks, so the last digits differ."""
    worth = {
        n: price * max(0, pool - new) / (pool + depth) if pool else 0 for n, (price, pool, new, _) in subnets.items()
    }
    share = {n: value / sum(worth.values()) for n, value in worth.items()}
    bar = sorted(share.values(), reverse=True)[BAR - 1]
    gated = {n: s**4 / (s**3 + bar**3) if subnets[n][3] else 0 for n, s in share.items()}
    return {n: value / sum(gated.values()) for n, value in gated.items()}


def newcomer(subnets: dict[int, tuple], depth: float, price: float, pool: float) -> float:
    """The part of a subnet that is added to the others."""
    return split(subnets | {-1: (price, pool, pool * (1 - MATURE), True)}, depth)[-1]


def price_for(subnets: dict[int, tuple], depth: float, pool: float, part: float) -> float:
    low, high = 0.0, 1.0
    for _ in range(50):
        middle = (low + high) / 2
        low, high = (middle, high) if newcomer(subnets, depth, middle, pool) < part else (low, middle)
    return high


def main() -> None:
    link = connect(ENDPOINT)
    if str(link.query(("System", "BlockHash"), [0])) != GENESIS:
        raise SystemExit("this is not the main network")
    block = link.finalized_block

    def every(name: str) -> dict[int, int]:
        return {int(netuid): int(value) for netuid, value in link.query_map(("SubtensorModule", name), block=block)}

    # The chain puts new TAO into a pool in two ways: as liquidity, and by buying alpha from it (run_coinbase.rs:173-300).
    liquidity, bought = every("SubnetTaoInEmission"), every("SubnetExcessTao")
    alpha, pool = every("SubnetAlphaOutEmission"), every("SubnetTAO")
    prices = link.runtime(("SwapRuntimeApi", "current_alpha_price_all"), [], block=block)
    rows = [
        {
            "netuid": int(row["netuid"]),
            "price_rao": int(row["price"]),
            "pool_rao": pool.get(int(row["netuid"]), 0),
            "tao_in_rao_per_day": (liquidity.get(int(row["netuid"]), 0) + bought.get(int(row["netuid"]), 0))
            * BLOCKS_PER_DAY,
            "alpha_out_rao_per_day": alpha.get(int(row["netuid"]), 0) * BLOCKS_PER_DAY,
        }
        for row in prices
        if int(row["netuid"])
    ]
    rows.sort(key=lambda row: (-row["price_rao"], row["netuid"]))
    depth = int(link.query(("SubtensorModule", "FlowPriceLiquidityK"), block=block))
    enabled = every("SubnetEmissionEnabled")
    gate = link.runtime(("SubnetInfoRuntimeApi", "get_all_emission_gate_info"), [], block=block)
    subnets = {
        g["netuid"]: (
            g["raw_price"] / ONE,
            pool[g["netuid"]] / RAO,
            (g["unmatured_u"] + g["initial_funding_u"]) / ONE / RAO,
            bool(enabled.get(g["netuid"], 1)),
        )
        for g in gate
    }
    ours = split(subnets, depth / RAO)
    if (off := max(abs(ours[g["netuid"]] - g["final_weight"] / ONE) for g in gate)) > 1e-4:
        raise SystemExit(f"the chain divides new TAO in another way than this program: {off}")
    day = sum(row["tao_in_rao_per_day"] for row in rows) / RAO
    price = sorted((price for price, *_ in subnets.values()), reverse=True)[BAR - 1]
    small = [
        {
            "pool": size,
            "tao_per_day": [newcomer(subnets, k, price, size) * day for k in (0, depth / RAO)],
            "price": [price_for(subnets, k, size, TARGET / day) for k in (0, depth / RAO)],
        }
        for size in POOLS
    ]
    moment = int(link.query(("Timestamp", "Now"), block=block)) // 1000
    OUT.write_text(
        json.dumps(
            {
                "block": block,
                "time": f"{datetime.fromtimestamp(moment, UTC):%Y-%m-%d %H:%M}",
                "pool_depth_rao": depth,
                "newcomer": {"price": price, "pools": small},
                "subnets": rows,
            },
            indent=1,
        )
        + "\n"
    )
    for rank in (48, 80):
        print(rank, rows[rank - 1])
    print(f"largest difference from the chain: {off:.1e} of all new TAO")


if __name__ == "__main__":
    main()
