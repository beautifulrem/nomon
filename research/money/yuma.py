"""One Yuma epoch of one mechanism, as subtensor runs it at spec 602 (`pallets/subtensor/src/epoch/run_epoch.rs`,
`epoch_mechanism_with_budgets`, lines 673-1306, with the matrix steps of `epoch/math.rs`).

Only the path that our subnet takes is here: Yuma consensus with Yuma 3 on and liquid alpha off. Another path is
refused by the caller, never guessed. Weights, bonds and scores are I32F32 bits; a sparse matrix is a list of rows, each
a list of (column, bits).
"""

from research.money.fixed import I32F32, I64F64, I96F32, U16_MAX, U64_MAX, U96F32, cumulative

F = I32F32
ONE = F.one


def tao_weight(stored: int) -> int:
    """`get_tao_weight`: the stored u64 as a fraction of u64::MAX. U96F32."""
    return U96F32.div(U96F32.num(stored), U96F32.num(U64_MAX))


def stake_weights(hotkeys: list, stakes: dict, links: dict, stored_tao_weight: int) -> list[int]:
    """`get_stake_weights_for_network` (`staking/stake_utils.rs`, 408-500): own stake less what goes to children,
    plus what comes from parents, alpha and root apart and each rounded down, then root times the TAO weight. I64F64.

    `stakes[hotkey]` is (alpha, root), `links[hotkey]` is (children, parents), each a list of (proportion, hotkey)."""
    weight = I64F64.num(tao_weight(stored_tao_weight), U96F32)
    total = []
    for hotkey in hotkeys:
        mine = [U96F32.num(value) for value in stakes[hotkey]]
        children, parents = links[hotkey]
        moved = [[U96F32.num(0), U96F32.num(0)], [U96F32.num(0), U96F32.num(0)]]  # to children, from parents
        for side, edges in enumerate((children, parents)):
            for proportion, other in edges:
                fraction = U96F32.div(U96F32.num(proportion), U96F32.num(U64_MAX))
                source = mine if side == 0 else [U96F32.num(value) for value in stakes[other]]
                for asset in (0, 1):
                    moved[side][asset] = U96F32.add(moved[side][asset], U96F32.mul(source[asset], fraction))
        alpha, root = (U96F32.add(U96F32.sub(mine[a], moved[0][a]), moved[1][a]) for a in (0, 1))
        alpha, root = I64F64.num(U96F32.to_u64(alpha)), I64F64.num(U96F32.to_u64(root))
        total.append(I64F64.add(alpha, I64F64.mul(root, weight)))
    return total


def normalize(values: list[int]) -> list[int]:
    total = sum(values)
    return values if total == 0 else [F.div(value, total) for value in values]


def epoch(sub: dict, mech: dict, emission: int, mining: int) -> dict:
    """What one mechanism's epoch computes: scores, bonds and the two emissions of every UID."""
    n, owner = sub["n"], sub["owner_uid"]
    stake = stake_scores(sub)
    permits = [allowed or uid == owner for uid, allowed in enumerate(sub["permits"])]
    new_permits = [p or uid == owner for uid, p in enumerate(top_nonzero(stake, sub["max_validators"]))]
    active = [updated + sub["activity_cutoff"] >= sub["block"] for updated in mech["last_update"]]
    active_stake = normalize([s if active[i] and permits[i] else 0 for i, s in enumerate(stake)])

    weights = counted_weights(sub, mech, permits)
    kappa = F.div(F.num(sub["kappa"]), F.num(U16_MAX))
    consensus = [median(active_stake, column(weights, j), kappa) for j in range(n)]
    # Above the consensus a weight is cut down to it, and dropped where the consensus is not above zero.
    clipped = [
        [(j, min(consensus[j], w)) for j, w in row if not consensus[j] < w or consensus[j] > 0] for row in weights
    ]
    ranks = [0] * n
    for i, row in enumerate(clipped):
        for j, w in row:
            ranks[j] = F.add(ranks[j], F.mul(active_stake[i], w))
    incentive = normalize(ranks)

    bonds = moved_bonds(sub, mech, weights, clipped)
    per_validator = [sum(F.mul(b, incentive[j]) for j, b in row) for row in col_normalize(bonds, n)]
    dividends = normalize([checked(earned, active_stake[i]) for i, earned in enumerate(per_validator)])
    to_validators, to_all = emission_scores(incentive, dividends, active_stake if sum(active_stake) else stake)
    rao = I96F32.num(emission)
    return {
        "incentive": incentive,
        "dividends": dividends,
        "new_permits": new_permits,
        "server": cumulative([max(0, i) for i in incentive], mining),
        "validator": [I96F32.to_u64(I96F32.mul(I96F32.num(v, F), rao)) for v in to_validators],
        "emission": [I96F32.to_u64(I96F32.mul(I96F32.num(v, F), rao)) for v in to_all],
        "bonds": [[(j, u16(b)) for j, b in row] if new_permits[i] else [] for i, row in enumerate(bonds)],
    }


def stake_scores(sub: dict) -> list[int]:
    """Each UID's part of the stake. What is below the threshold counts as nothing, except for the owner's UID."""
    stake = [
        s if uid == sub["owner_uid"] or I64F64.to_u64(s) >= sub["stake_threshold"] else 0
        for uid, s in enumerate(sub["stake"])
    ]
    total = sum(stake)
    return [F.num(I64F64.div(s, total) if total else s, I64F64) for s in stake]


def counted_weights(sub: dict, mech: dict, permits: list[bool]) -> list:
    """The weights that count, each row normalized (`run_epoch.rs` 847-926). Out are rows without a permit, a weight
    of a UID on itself (the owner's stays), and weights on a UID that registered after they were sent."""
    updated, registered = mech["last_update"], sub["registered"]
    # The earliest live commit of each UID, or None.
    commits = mech["commit_blocks"] if sub["commit_reveal"] else [None] * sub["n"]

    def counts(i: int, j: int) -> bool:
        sent = updated[i] > registered[j] and (commits[i] is None or commits[i] >= registered[j])
        return permits[i] and (j != i or i == sub["owner_uid"]) and sent

    weights = []
    for i, row in enumerate(sparse(mech["weights"], sub["n"], True)):
        kept = [(j, w) for j, w in row if counts(i, j)]
        total = sum(w for _, w in kept)
        weights.append([(j, F.div(w, total)) for j, w in kept] if total > 0 else kept)
    return weights


def moved_bonds(sub: dict, mech: dict, weights: list, clipped: list) -> list:
    """The stored bonds, less those to UIDs that are new since the last epoch, moved toward the weights."""
    n, registered = sub["n"], sub["registered"]
    penalty = F.div(F.num(sub["bonds_penalty"]), F.num(U16_MAX))
    bonds = [[(j, F.div(b, F.num(U16_MAX))) for j, b in row] for row in sparse(mech["bonds"], n, False)]
    # A bond can name a column that is gone since the subnet was trimmed: the runtime reads its registration as 0.
    bonds = [[(j, b) for j, b in row if j >= n or sub["bond_cutoff"] > registered[j]] for row in bonds]
    # run_epoch.rs:1477-1484 drops the low 32 bits of the Q64 quotient. For nonnegative ppm this is one floor.
    alpha = F.sub(ONE, F.sat((sub["bonds_moving_average"] << F.frac) // 1_000_000))
    return ema_rows(interpolate(weights, clipped, n, penalty), bonds, alpha, n)


def emission_scores(incentive: list[int], dividends: list[int], fallback: list[int]) -> tuple[list[int], list[int]]:
    """The validators' and everybody's part of the emission. Without any score both go by stake."""
    combined = [F.add(i, d) for i, d in zip(incentive, dividends)]
    total = sum(combined)
    if total == 0:
        return fallback, fallback
    return [F.div(d, total) for d in dividends], normalize(combined)


def u16(bits: int) -> int:
    """`fixed_proportion_to_u16`: how a score is stored."""
    return min(max(F.mul(bits, F.num(U16_MAX)) >> F.frac, 0), U16_MAX)


def checked(a: int, b: int) -> int:
    product = F.checked_mul(a, b)
    return 0 if product is None else product


def sparse(rows: dict, n: int, columns_below_n: bool) -> list:
    """Stored u16 rows as I32F32 rows. Weights drop columns at or above n, bonds keep them (`get_bonds_sparse`)."""
    out = [[] for _ in range(n)]
    for uid, row in rows.items():
        if int(uid) < n:
            out[int(uid)] = [(j, F.num(v)) for j, v in row if not columns_below_n or j < n]
    return out


def column(matrix: list, j: int) -> list[int]:
    return [dict(row).get(j, 0) for row in matrix]  # of a column that a row names twice, the last counts


def top_nonzero(values: list[int], k: int) -> list[bool]:
    """`is_topk_nonzero`: a stable ascending sort, and all but the last k are out."""
    keep = [v != 0 for v in values]
    if len(values) >= k:
        for at in sorted(range(len(values)), key=lambda i: values[i])[: len(values) - k]:
            keep[at] = False
    return keep


def median(stake: list[int], score: list[int], majority: int) -> int:
    """`weighted_median_col_sparse` for one column: rows with stake, the stake normalized again, then `weighted_median`
    with the middle element as pivot."""
    use = normalize([s for s in stake if s > 0])
    values = [v for s, v in zip(stake, score) if s > 0]
    total = sum(use)
    minority, low, high = F.sub(total, majority), 0, total
    part = list(range(len(use)))
    for _ in range(len(part) + 1):
        if len(part) < 2:
            return values[part[0]] if part else 0
        pivot = values[part[len(part) // 2]]
        lower = [i for i in part if values[i] < pivot]
        upper = [i for i in part if values[i] > pivot]
        low_stake, high_stake = sum(use[i] for i in lower), sum(use[i] for i in upper)
        if minority < F.add(low, low_stake) and lower:
            part, high = lower, F.add(low, low_stake)
        elif F.sub(high, high_stake) <= minority and upper:
            part, low = upper, F.sub(high, high_stake)
        else:
            return pivot
    return 0


def interpolate(first: list, second: list, n: int, ratio: int) -> list:
    """`interpolate_sparse`: first + ratio * (second - first), keeping what is above zero."""
    if ratio in (0, ONE):
        return first if ratio == 0 else second
    out = []
    for a, b in zip(first, second):
        row1, row2 = dense(a, n), dense(b, n)
        mixed = [(j, F.add(row1[j], F.mul(ratio, F.sub(row2[j], row1[j])))) for j in range(n)] if a or b else []
        out.append([(j, v) for j, v in mixed if v > 0])
    return out


def dense(row: list, n: int) -> list[int]:
    out = [0] * n
    for j, v in row:
        if j < n:
            out[j] = v
    return out


def ema_rows(new: list, old: list, alpha: int, n: int) -> list:
    """`mat_ema_sparse`: alpha * new + (1 - alpha) * old, keeping what is above zero."""
    rest, out = F.sub(ONE, alpha), []
    for row_new, row_old in zip(new, old):
        if not row_new and not row_old:
            out.append([])
            continue
        acc = [0] * n
        for j, v in row_new:
            if j < n:
                acc[j] = F.add(acc[j], F.mul(alpha, v))
        for j, v in row_old:
            if j < n:
                acc[j] = F.add(acc[j], F.mul(rest, v))
        out.append([(j, v) for j, v in enumerate(acc) if v > 0])
    return out


def col_normalize(matrix: list, n: int) -> list:
    sums = [0] * n
    for row in matrix:
        for j, v in row:
            if j < n:
                sums[j] = F.add(sums[j], v)
    return [[(j, F.div(v, sums[j]) if j < n and sums[j] else v) for j, v in row] for row in matrix]
