"""X14: the payout formula of `research/money` against calculations by hand, a fake chain and recorded epochs."""

import ast
import json
from copy import deepcopy
from pathlib import Path

import pytest

from nomon.chain import Chain
from research.money import payout, pools, read, yuma
from research.money.fixed import I32F32, U96F32, cumulative, largest_remainder
from research.money.ranks import split

ROOT = Path(__file__).resolve().parents[1]
M = 2**64 - 1  # u64::MAX, the "one" of emission weights and childkey proportions
SN611 = [0, 0, 3_320_329_489_486_196_244, 7_563_207_292_111_677_685, 7_563_207_292_111_677_686]  # 0, 0, 18%, 41%, 41%


def test_formula_is_separate_code():
    """INC-06 checks the publisher with this formula, so it may use nothing of the engine or of `spec`."""
    used = set()
    for name in ("fixed", "payout", "pools", "yuma"):
        for node in ast.walk(ast.parse((ROOT / f"research/money/{name}.py").read_text())):
            if isinstance(node, ast.ImportFrom):
                used.add(node.module)
            elif isinstance(node, ast.Import):
                used.update(alias.name for alias in node.names)
    assert used == {"copy", "dataclasses", "research.money", "research.money.fixed"}


def test_largest_remainder_by_hand():
    # 7 rao by 0:0:18:41:41. Floors 1, 2, 2 leave 2 rao; the remainders are 26, 87, 87 (in hundredths).
    # Equal remainders go to the larger share ([1, 3] for 2 -> [0, 2]), then the earlier place ([1, 1] for 1 -> [1, 0]).
    assert largest_remainder([0, 0, 18, 41, 41], 7) == [0, 0, 1, 3, 3]
    assert largest_remainder([1, 3], 2) == [0, 2]
    assert largest_remainder([1, 1], 1) == [1, 0]
    assert largest_remainder([0, 0], 7) == [0, 0]


def test_cumulative_by_hand():
    # 10 rao by 1:1:1. Running totals 1/3, 2/3, 3/3 of 10 round down to 3, 6, 10, so the last place gets 4.
    assert cumulative([1, 1, 1], 10) == [3, 3, 4]


def test_block_split_by_hand():
    # One alpha of SN611 by its vector, parts of u64::MAX:
    #   owner      1e9 * 3320329489486196244 / M = 179995422, remainder 5412846395627293470
    #   validator  1e9 * 7563207292111677685 / M = 410002288, remainder 15740320875395904880
    #   miner      1e9 * 7563207292111677686 / M = 410002288, remainder 15740320876395904880
    # The floors add up to 999999998; the two largest remainders, miner then validator, get one rao each.
    # Root: tao weight M/M = 1, so x = 1e9 root TAO; issuance 2e9 + 1e9 created + 0 in = 3e9; x / (x + A) = 1/4.
    # Owner cut 0, so V0 = (M // 2) / M, as U96F32 bits (M // 2 << 32) // M = 2147483647. The base share is
    # (2^30 * 2147483647) >> 32 = 536870911, and root gets 1e9 * 536870911 >> 32 = 124999999 of the validator slot.
    assert payout.validator_default(11796) == SN611[3]
    assert payout.validator_default(1) == (M - 281479271743489) // 2
    block = {"issuance": 2 * 10**9, "alpha_in": 0, "vector": SN611, "gamma": 0, "root_tao": 10**9}
    split = payout.block_split(block | {"tao_weight": M, "owner_cut": 0, "root_sell": True})
    assert split == {
        "burn": 0,
        "recycle": 0,
        "owner": 179_995_422,
        "validator": 410_002_289 - 124_999_999,
        "miner": 410_002_289,
        "gamma": 0,
        "root": 124_999_999,
    }
    assert sum(split.values()) == 10**9
    unsold = payout.block_split(block | {"tao_weight": M, "owner_cut": 0, "root_sell": False})
    assert (unsold["root"], unsold["recycle"]) == (0, 124_999_999)


def test_root_takes_a_small_slot_whole_by_hand():
    # Two rao of root TAO at half weight and three of issuance give exactly 1 / (1 + 3).
    assert payout.root_proportion(3, 2, 1 << 63) == 1 << 30
    # The base share above is 536870911 / 2^32. In parts of u64::MAX that is 536870911 * 2^32 less an eighth, so
    # 2305843004918726655. A validator slot of that size goes to root whole: 124999999.77 rao and the spare rao of the
    # block. With one part more root gets the truncated share of the block, 124999999, and the validators the last rao.
    block = {"issuance": 2 * 10**9, "alpha_in": 0, "gamma": 0, "root_tao": 10**9, "tao_weight": M, "owner_cut": 0}
    for slot, root in ((2_305_843_004_918_726_655, 125_000_000), (2_305_843_004_918_726_656, 124_999_999)):
        split = payout.block_split(block | {"vector": [0, 0, 0, slot, M - slot], "root_sell": True})
        assert (split["root"], split["validator"]) == (root, 125_000_000 - root)


def test_block_alpha_halves():
    assert payout.block_alpha(0) == 10**9
    assert payout.block_alpha(payout.SUPPLY // 2 - 1) == 10**9
    assert payout.block_alpha(payout.SUPPLY // 2) == 5 * 10**8
    assert payout.block_alpha(payout.SUPPLY * 3 // 4) == 25 * 10**7
    assert payout.block_alpha(payout.SUPPLY) == 0


def test_liquidity_by_hand():
    # One quarter of a TAO, price 2/4, would buy 500M. Root holds 1/4 of weighted issuance,
    # so the pool gets only 250M alpha with 125M TAO. The other 125M buys alpha.
    block = {
        "tao_issuance": 0,
        "weight": 1 << 62,
        "quote": 5 * 10**17,
        "alpha_reserve": 4,
        "tao_reserve": 2,
        "issuance": 3 * 10**9,
        "root_tao": 10**9,
        "tao_weight": M,
    }
    assert payout.liquidity(block) == {"alpha_in": 250000000, "tao_in": 125000000, "excess": 125000000}

    # One third times 3/32 is one Q64 bit below 1/32 after the first division. Converted to Q32 the price is
    # 134217727 bits. The 1/128 TAO buys floor(7812500 * 2^32 / 134217727) = 250000001, one more than at 1/32.
    block.update(weight=1 << 57, quote=75 * 10**16, alpha_reserve=32, tao_reserve=3, issuance=0)
    assert payout.liquidity(block) == {"alpha_in": 250000001, "tao_in": 7812500, "excess": 0}
    # 36893488144 * 10^9 >> 32 is one Q32 bit below 2 rao. At price 2 the quotient is a bit below 1.
    block.update(weight=36_893_488_144, quote=5 * 10**17, alpha_reserve=1, tao_reserve=2)
    assert payout.liquidity(block) == {"alpha_in": 0, "tao_in": 1, "excess": 0}


def test_split_mechanisms_by_hand():
    # 1000 by 90/10 of 65535: 1000 * 58982 // 65535 = 900, 1000 * 6553 // 65535 = 99; mechanism 0 gets the 1 left.
    assert payout.split_mechanisms(1000, [58982, 6553], 2) == [901, 99]
    assert payout.split_mechanisms(1001, None, 2) == [501, 500]
    assert payout.split_mechanisms(1001, [45875, 19660], 2) == [701, 300]


def test_stored_dividends_by_hand():
    # The score 200000 / 2^32 is stored as 3.05, so 3, in two mechanisms with 1/3 and 2/3 of the emission. As Q64 both
    # weights are just too small: 3 * 1/3 stays below 1 and gives 0, 0 + 3 * 2/3 stays below 2. The chain stores 1.
    out = {"incentive": [0], "dividends": [200_000], "bonds": [[]], "server": [0]}
    mechanisms = [out | {"budget": {"total": total}, "emission": [total]} for total in (10, 20)]
    stored = payout.stored({"neurons": [{"uid": 0}]}, mechanisms)
    assert (stored["dividends"], stored["emission"]) == ([1], [30])


def test_stake_weights_by_hand():
    # Root counts half. P lends C a third of its 3 alpha and 5 root, and C has nothing of its own. A third is
    # 1431655765 / 2^32, just too small. C gets 0.9999 alpha, so 0, and 1.67 root, so 1, together 0 + 1/2.
    # P keeps 2.0001 and 3.33, so 2 and 3, together 2 + 3/2.
    edge = M // 3
    links = {"c": ([], [(edge, "p")]), "p": ([(edge, "c")], [])}
    weights = yuma.stake_weights(["c", "p"], {"c": (0, 0), "p": (3, 5)}, links, 1 << 63)
    assert weights == [1 << 63, 7 << 63]


def test_median_by_hand():
    # Three equal stakes are 1431655765 / 2^32 each, 2^32 - 1 together. A majority of two of them, 2863311530, leaves
    # one as the minority: the middle score. One bit more and the minority is smaller than the lowest stake.
    assert yuma.median([1, 1, 1], [9, 5, 0], 2_863_311_530) == 5
    assert yuma.median([1, 1, 1], [9, 5, 0], 2_863_311_531) == 0


def test_interpolate_by_hand():
    # 8 + 1/3 * (1 - 8) = 8 - 2.33. A negative product rounds down too, to -3.
    assert yuma.interpolate([[(0, 8)]], [[(0, 1)]], 1, (1 << 32) // 3) == [[(0, 5)]]


def hand_state() -> dict:
    """A subnet of one validator V (uid 0) and two miners (uids 1 and 2); the second miner is the owner's."""
    v, a, b, owner = (
        "5DFNhJmmJ5gLdjxkxQ8NA57dRUFFDPNoK1B8YNbWwQwzm6Cs",
        "5FBhFWq8qj3LbMF9tL47QGNQxfPcjLVcfodjNfYyKfBTHyoy",
        "5EAWYR16eoEuCFxDmGaUmrZmuXB3aT9jRf4VtgqnpfJFJkUi",
        "5HgHQt2o5XoFRaQoYjWwQ9WwJUsCzsTTHiLvm3TXuhFUYrcZ",
    )

    def account(coldkey: str, alpha: int) -> dict:
        base = {"cold": coldkey, "alpha": alpha, "root": 0, "root_registered": False, "suspended": False}
        return base | {"take": 11796, "childkey_take": 0, "children": [], "parents": [], "auto_stake": None}

    return {
        "block": {
            "issuance": 0,
            "tao_issuance": 0,
            "weight": 0,
            "quote": None,
            "vector": [0, 0, 0, 0, 0],
            "gamma": 0,
            "root_tao": 0,
        }
        | {"tao_weight": 0, "owner_cut": 0, "root_sell": True},
        "pending": {"miner": 1000, "validator": 700, "root": 300, "owner": 400},
        "mechanism_count": 1,
        "split": None,
        "subnet": {
            "block": 1000,
            "activity_cutoff": 5000,
            "stake_threshold": 0,
            "owner_uid": None,
            "max_validators": 64,
            "commit_reveal": False,
            "kappa": 32767,
            "bonds_penalty": 65535,
            "bonds_moving_average": 900_000,
            "bond_cutoff": 500,
        },
        "tao_weight": 0,
        "ck_burn": 0,
        "neurons": [
            {"uid": 0, "hotkey": v, "registered": 10, "permit": True},
            {"uid": 1, "hotkey": a, "registered": 10, "permit": False},
            {"uid": 2, "hotkey": b, "registered": 10, "permit": False},
        ],
        "accounts": {
            v: account("5C" + "V" * 46, 1000) | {"has_stakers": True},
            a: account("5C" + "A" * 46, 0) | {"has_stakers": False},
            b: account(owner, 0) | {"has_stakers": False},
        },
        "owner": {"hotkey": v, "cold": owner, "recycle": False},
        "owner_hotkeys": [b],
        "mechanisms": [
            {
                "last_update": [900, 0, 0],
                "weights": {"0": [[1, 65535], [2, 21845]]},
                "bonds": {},
                "commit_blocks": [None] * 3,
            }
        ],
    }


def test_epoch_by_hand():
    # V weighs the miners 65535 : 21845, which is 3/4 : 1/4 exactly (87380 = 65535 * 4 / 3). Alone, V is the stake
    # weighted median, so nothing is clipped, and the incentive is 0, 3/4, 1/4. With no bonds before, V's bonds are
    # 0.1 of its weights, normalized to 1 in each column, so its dividend is 3/4 + 1/4 = 1 and it gets half of the
    # 1000 + 700 + 300 = 2000 rao of the mechanism, the miners the other half by incentive: 750 and 250.
    state = hand_state()
    out = payout.epoch_payout(state)
    mechanism = out["mechanisms"][0]
    assert mechanism["server"] == [0, 750, 250]
    assert mechanism["validator"] == [1000, 0, 0]
    # Stored as u16: 3/4 * 65535 = 49151.25 and 1/4 * 65535 = 16383.75, rounded down.
    assert out["stored"]["incentive"] == [[0, 49151, 16383]]
    # V's dividend budget: the 700 of its slot plus what the miners did not get, 1000 - 1000 = 0. All of it is V's.
    # Its take is 11796 / 65535 = 773074452 / 2^32 of 700, which is 125.99... and rounds down to 125. Root's 300 has no
    # recipient, since nobody here has root stake, and is recycled. The owner's miner gets 250, which is burned.
    assert out["credits"] == [
        {"kind": "owner", "hotkey": state["owner"]["hotkey"], "cold": state["owner"]["cold"], "alpha": 400},
        {"kind": "incentive", "hotkey": state["neurons"][1]["hotkey"], "cold": "5C" + "A" * 46, "alpha": 750},
        {"kind": "dividend take", "hotkey": state["neurons"][0]["hotkey"], "cold": "5C" + "V" * 46, "alpha": 125},
        {"kind": "dividend", "hotkey": state["neurons"][0]["hotkey"], "alpha": 575, "cold": None},
    ]
    assert (out["burned"], out["recycled"]) == (250, 300)
    paid = sum(credit["alpha"] for credit in out["credits"])
    assert paid + out["burned"] + out["recycled"] == 1000 + 700 + 300 + 400


def test_stake_threshold_by_hand():
    # V has 99 alpha and 1 root that counts half: 99.5, of which the threshold sees 99. At 100 no validator is left,
    # nobody has a score or stake, and all but the owner's cut is recycled: 1000 + 700 + 300.
    state = hand_state()
    state["tao_weight"] = 1 << 63
    state["accounts"][state["neurons"][0]["hotkey"]] |= {"alpha": 99, "root": 1}
    state["subnet"]["stake_threshold"] = 99
    assert payout.epoch_payout(state)["mechanisms"][0]["server"] == [0, 750, 250]
    state["subnet"]["stake_threshold"] = 100
    out = payout.epoch_payout(state)
    assert [credit["kind"] for credit in out["credits"]] == ["owner"]
    assert (out["burned"], out["recycled"]) == (0, 2000)


def test_permits_by_hand():
    # 1 rao beside 2^32: its part, 1 / (2^32 + 1), is less than the last bit of Q32. Stake zero gets no permit.
    state = hand_state()
    for neuron, alpha in zip(state["neurons"], (1 << 32, 1, 0)):
        state["accounts"][neuron["hotkey"]]["alpha"] = alpha
    assert payout.epoch_payout(state)["mechanisms"][0]["new_permits"] == [True, False, False]
    state["accounts"][state["neurons"][1]["hotkey"]]["alpha"] = 2
    assert payout.epoch_payout(state)["mechanisms"][0]["new_permits"] == [True, True, False]


def test_weights_on_a_newer_uid_do_not_count_by_hand():
    # V's weights count from block 900, its oldest live commit is from block 850. A UID that registered in block 900,
    # or after the commit, is another one than V meant, so uid 2 gets the whole 1000.
    state = hand_state()
    state["subnet"]["commit_reveal"] = True
    for commit, registered, server in (
        (None, 899, [0, 750, 250]),
        (None, 900, [0, 0, 1000]),
        (850, 850, [0, 750, 250]),
        (850, 851, [0, 0, 1000]),
    ):
        state["mechanisms"][0]["commit_blocks"][0] = commit
        state["neurons"][1]["registered"] = registered
        assert payout.epoch_payout(state)["mechanisms"][0]["server"] == server


def two_validators(stakes: tuple[int, int]) -> dict:
    """The hand state with uid 1 as a second validator. V weighs uid 2 only, the second one weighs V only."""
    state = hand_state()
    for neuron, alpha in zip(state["neurons"], stakes):
        state["accounts"][neuron["hotkey"]]["alpha"] = alpha
        neuron["permit"] = True
    state["mechanisms"][0] |= {"last_update": [900, 900, 0], "weights": {"0": [[2, 65535]], "1": [[0, 65535]]}}
    return state


def test_consensus_at_kappa_by_hand():
    # Kappa is 32767 / 65535, rounded down to 2147450879 / 2^32. A validator with exactly that part of the stake still
    # carries its own weight, so both targets earn by the stake behind them: 499.99 of 1000 rounds to 499, the rest is
    # 501. With one rao less it is outvoted, and V's target gets everything.
    kappa = 2_147_450_879
    assert payout.epoch_payout(two_validators((2**32 - kappa, kappa)))["mechanisms"][0]["server"] == [499, 0, 501]
    state = two_validators((2**32 - kappa + 1, kappa - 1))
    assert payout.epoch_payout(state)["mechanisms"][0]["server"] == [0, 0, 1000]


def test_bonds_penalty_by_hand():
    # The second validator has a quarter of the stake, so its weight on V is clipped to nothing. A penalty of a third,
    # 1431655765 / 2^32, leaves 1 - 1/3 = 2863311531 / 2^32 of it for the bonds, stored as 43690.00001, so 43690.
    # The moving average is 0, so nothing is left of the old bonds.
    state = two_validators((3, 1))
    state["subnet"] |= {"bonds_penalty": 21845, "bonds_moving_average": 0}
    assert payout.epoch_payout(state)["stored"]["bonds"] == [[[(2, 65535)], [(0, 43690)], []]]


def test_first_bond_by_hand():
    # 900000 ppm is floor(9 * 2^32 / 10) = 3865470566 bits. A unit weight and no old bond leave the complement.
    state = hand_state()
    weights = [[(1, 1 << 32)], [], []]
    bonds = yuma.moved_bonds(payout.subnet_inputs(state), state["mechanisms"][0], weights, weights)
    assert bonds == [[(1, 429496730)], [], []]


def test_parents_share_dividends_by_hand():
    # V has one parent P that lends it all of P's stake: 300 alpha and 900 root at TAO weight 1/3, so 300 + 300.
    # V holds 600 alpha of its own. P's part is 600 / 1200 of V's 100 rao of dividend, less V's childkey take of 1/5:
    # 50 * 4/5 = 40, half as alpha and half as root. V keeps 50 plus the take of 10. Half of the take
    # comes from the root budget, so V has 55 local units and 5 root-take units (run_coinbase.rs:1210-1259).
    state = hand_state()
    v = state["neurons"][0]["hotkey"]
    p = "5GHczYXpzd5xmNwjxWs63hw9DannNBGDp6tG6aPmsqP5WiwM"
    state["tao_weight"] = M // 3 + 1
    third = yuma.tao_weight(state["tao_weight"])
    assert third == U96F32.one // 3
    state["accounts"][v] |= {"alpha": 600, "childkey_take": 13107, "parents": [[M, p]]}
    state["accounts"][p] = {"cold": "5C" + "P" * 46, "alpha": 300, "root": 900, "root_registered": True}
    state["accounts"][p] |= {"suspended": False}
    slices, burn_alpha, burn_root = payout.parent_child(state, v, 100)
    # Q32 truncates 1/3. P contributes 600*2^32 - 300 bits, hence fraction 2^31 - 1.
    # P gets 100*(2^31-1) bits before the take of floor((2^32//5)*100*(2^31-1)/2^32).
    assert dict(slices) == {p: (85_899_345_885, 85_899_345_885, 0), v: (236_223_201_365, 0, 21_474_836_465)}
    assert payout.dividends(state, {v: 100}, 75, 25) == ({p: 20, v: 60}, {p: 20, v: 0}, 0)
    assert (burn_alpha, burn_root) == (0, 0)
    state["accounts"][v]["parents"] = []
    state["accounts"][p] |= {"childkey_take": 0, "children": [], "parents": []}
    assert payout.account(v) < payout.account(p)
    assert payout.dividends(state, {p: 10, v: 10}, 1, 0) == ({v: 1, p: 0}, {v: 0, p: 0}, 0)


def test_parent_shares_round_down_by_hand():
    # Root stakes of 1 rao at a TAO weight of 3 / 2^32 are 3 bits each. V has lent out a third and keeps 2 bits. P lends
    # V a half: 1.5 bits, so 1. P's part of V's 3 rao is therefore a third, 3 * 1431655765 = 2^32 - 1 bits, and V has
    # the rest of 3 * 2^32. Both are on root and have no alpha, so all of it is paid from the root budget.
    state = hand_state()
    v, p = state["neurons"][0]["hotkey"], state["neurons"][1]["hotkey"]
    state["tao_weight"] = 3 * M // 2**32 + 1
    root = {"alpha": 0, "root": 1, "root_registered": True}
    state["accounts"][v] |= root | {"children": [[M // 3, "child"]], "parents": [[M // 2, p]]}
    state["accounts"][p] |= root
    slices, *burned = payout.parent_child(state, v, 3)
    assert dict(slices) == {p: (0, 2**32 - 1, 0), v: (0, 2**33 + 1, 0)}
    assert burned == [0, 0]


def test_fixed_rounds_like_the_runtime():
    third = I32F32.div(I32F32.num(1), I32F32.num(3))
    assert third == (1 << 32) // 3
    assert I32F32.div(I32F32.num(-1), I32F32.num(3)) == -((1 << 32) // 3)  # toward zero
    assert I32F32.mul(third, I32F32.num(3)) == (1 << 32) - 1  # down
    assert I32F32.div(I32F32.num(1), 0) == 0
    assert I32F32.div(I32F32.num(1 << 30), 1) == 0  # an overflow is nothing for safe_div
    assert I32F32.mul(I32F32.num(1 << 30), I32F32.num(4)) == (1 << 63) - 1
    assert I32F32.checked_mul(third, third) == 477218588


def test_pool_members_by_hand():
    # A pool holds 10. The owner holds one share in four. A take of 5 buys 2 shares for the owner.
    # The next 8 are shared. Both now hold 3/6 of 23, quoted down to 11 each, from 2 and 7.
    before = {"v": {"value": 10, "total": [4 * 10**20, -20], "shares": {"a": [10**21, -21], "b": [3 * 10**20, -20]}}}
    credits = [
        {"kind": "dividend take", "hotkey": "v", "cold": "a", "alpha": 5},
        {"kind": "dividend", "hotkey": "v", "cold": None, "alpha": 8},
    ]
    after = pools.apply(before, credits)
    assert pools.stake(after["v"], "a") == 11
    assert pools.normalized(10**21 + 9) == [10**21, 0]
    assert after["v"]["total"] == [6 * 10**20, -20]
    assert pools.changes(before, after) == {"v": {"a": 9, "b": 4}}
    assert before["v"]["value"] == 10


def test_pool_opens_by_hand():
    # The first deposit into an empty pool gets all shares, one for each rao. Shares of a pool without value are void.
    credits = [{"kind": "incentive", "hotkey": "m", "cold": "a", "alpha": 7}]
    for shares in ({}, {"b": [10**21, -21]}):
        empty = {"m": {"value": 0, "total": shares.get("b", [0, 0]), "shares": shares}}
        assert pools.apply(empty, credits) == {
            "m": {"value": 7, "total": [7 * 10**20, -20], "shares": {"a": [7 * 10**20, -20]}}
        }
    # A member that holds all but the last digit of the shares of 1 rao is quoted nothing.
    assert pools.stake({"value": 1, "total": [10**21, -21], "shares": {"a": [10**21 - 1, -21]}}, "a") == 0


def test_no_incentive_and_recycling():
    state = hand_state()
    state["owner"]["recycle"] = True
    out = payout.epoch_payout(state)
    assert (out["burned"], out["recycled"]) == (0, 550)
    state["mechanisms"][0]["weights"] = {}
    out = payout.epoch_payout(state)
    assert out["mechanisms"][0]["miners"] == {"paid": 0, "withheld": 0, "to_validators": 1000}
    assert out["to_validators"] == 1700


def test_inactive_validator_by_hand():
    # V's weights are from block 900. In block 1000 a cutoff of 100 blocks still counts them. With 99 V has no active
    # stake and nobody has a score, so the emission goes by all stake, which is V's: 700 and the miners' 1000.
    state = hand_state()
    state["subnet"]["activity_cutoff"] = 100
    assert payout.epoch_payout(state)["mechanisms"][0]["server"] == [0, 750, 250]
    state["subnet"]["activity_cutoff"] = 99
    out = payout.epoch_payout(state)
    assert out["mechanisms"][0]["server"] == [0, 0, 0]
    assert sum(credit["alpha"] for credit in out["credits"] if credit["kind"] != "owner") == 1700


# --- The reader against a fake chain ---


class Link:
    """A single validator, the owner. Its weight on itself burns the entire miner budget."""

    finalized_block = 101
    hot = hand_state()["owner"]["hotkey"]
    cold = hand_state()["owner"]["cold"]
    started: int | None = 100
    spec = read.SAME_PAYOUT[-1]
    lost = False

    def query(self, item, params=(), block=None):
        if item == ("System", "BlockHash"):
            return "genesis"
        assert block is not None
        if item == ("System", "ParentHash"):
            return f"0x{block - 1:064x}"
        if item == ("Timestamp", "Now"):
            return block * 12000
        if self.lost and item != ("System", "LastRuntimeUpgrade") and item[1] != "FirstEmissionBlockNumber":
            raise ConnectionError("lost")
        assert block in (99, 100)
        if item == ("System", "Events"):
            assert block == 100
            return [
                {
                    "phase": "Initialization",
                    "module_id": read.S,
                    "event_id": "IncentiveAlphaEmittedToMiners",
                    "attributes": {"netuid": 772, "emissions": [10**9]},
                }
            ]
        return {
            "LastRuntimeUpgrade": {"spec_version": self.spec},
            "FirstEmissionBlockNumber": self.started,
            "LastEpochBlock": 100 if block == 100 else 90,
            "SubnetOwner": self.cold,
            "SubnetOwnerHotkey": self.hot,
            "OwnedHotkeys": [self.hot],
            "SubnetworkN": 1,
            "SubnetEpochConsensus": "Yuma",
            "Yuma3On": True,
            "ValidatorPermit": [True],
            "MechanismCountCurrent": 1,
            "MechanismEmissionSplit": None,
            "SubnetUidToLeaseId": None,
            "SubnetEmissionWeights": [0, 0, 0, 0, M],
            "SubnetGammaEmission": [],
            "Tempo": 10,
            "ActivityCutoffFactorMilli": 2345,
            "Kappa": 32767,
            "MaxAllowedValidators": 1,
            "LastUpdate": [99],
            "LastYumaStepBlock": 90,
            "PendingOwnerCut": 100 if block == 99 else 0,
            "MinerBurned": {"bits": 1 << 32},
            "SubnetAlphaOutEmission": 10**9,
            "SubnetAlphaOut": 10**9 if block == 100 else 0,
            "Incentive": [65535],
            "Dividends": [65535],
            "Emission": [10**9],
        }.get(item[1], 0)

    def query_batch(self, item, keys, block):
        assert block in (99, 100)
        shares = {"mantissa": 101 * 10**18, "exponent": -18} if block == 100 else {"mantissa": 10**21, "exponent": -21}
        return [
            {
                "Owner": self.cold,
                "ParentKeys": [],
                "ChildKeys": [],
                "AutoStakeDestination": None,
                "ChildkeyThresholdSuspended": None,
                "TotalHotkeyAlpha": (101 if block == 100 else 1) if k[-1] == 772 else 0,
                "TotalHotkeySharesV2": shares,
                "AlphaV2": shares,
                "AlphaSharePoolEpoch": 2,
                "AlphaShareEpoch": 2,
                "Account": {"data": {"free": 500}},
            }.get(item[1], 0)
            for k in keys
        ]

    def query_map(self, item, params, block):
        assert block in (99, 100)
        if item[1] == "AlphaV2":
            shares = self.query_batch(item, [[self.hot, self.cold, 772]], block)[0]
            return [((self.cold, 772), shares)]
        if item[1] == "Keys":
            return [(0, self.hot)]
        if item[1] == "Weights" or (item[1] == "Bonds" and block == 100):
            return [(0, [(0, 65535)])]
        return []

    def runtime(self, method, params, block):
        assert block == 99 and method == ("SubnetInfoRuntimeApi", "get_all_emission_gate_info")
        return [{"netuid": 772, "raw_price": 0, "final_weight": 0}]

    def constant(self, item):
        assert item == (read.S, "InitialSubnetOwnerCut")
        return 11796


@pytest.fixture
def link(monkeypatch):
    link = Link()
    chain = Chain({"endpoints": ["fake"], "genesis": "genesis"}, connect=lambda _: link)
    monkeypatch.setattr(read, "Chain", lambda _: chain)
    return link


def test_reopened_pool_ignores_old_owner_shares(link, monkeypatch):
    # The old owner's row is still present, and happens to equal the entire new pool.
    original = link.query_batch

    def batch(item, keys, block):
        if item[1] == "AlphaShareEpoch":
            return [1 if cold == link.cold else 2 for _, cold, _ in keys]
        return original(item, keys, block)

    shares = original((read.S, "AlphaV2"), [[link.hot, link.cold, 772]], 99)[0]
    rows = [((cold, 772), shares) for cold in (link.cold, "new")]
    monkeypatch.setattr(link, "query_batch", batch)
    monkeypatch.setattr(link, "query_map", lambda *args, **kwargs: rows)
    accounts = {link.hot: {"cold": link.cold, "alpha": 1}}
    before = read.read_pools(link, 772, accounts, [link.hot], {}, 99)
    assert before[link.hot]["shares"] == {"new": [10**21, -21]}


def test_reader(link, tmp_path, capsys):
    path = tmp_path / "result.json"
    args = ["--netuid", "772", "--from", "90", "--to", "100", "--epochs", "1", "--out", str(path)]
    assert read.main(args) == 0
    (epoch,) = json.loads(path.read_text())["epochs"]
    assert epoch["hashes"] == {"before": f"{99:064x}", "at": f"{100:064x}"}
    assert epoch["predicted"]["burned"] == 10**9
    assert epoch["predicted"]["coldkey_change"] == {link.hot: {link.cold: 100}}
    assert epoch["observed"]["free"] == {link.cold: 500}
    assert epoch["inputs"]["subnet"]["activity_cutoff"] == 23
    assert read.main(args + ["--epochs", "10"]) == 4
    link.started = None
    assert read.main(args) == 3
    assert "no emission" in capsys.readouterr().out
    link.spec = max(read.SAME_PAYOUT) + 1
    assert read.main(args) == 2
    assert f"runtime {link.spec}" in capsys.readouterr().err


def test_reader_goes_on_where_it_stopped(link, monkeypatch, tmp_path, capsys):
    path = tmp_path / "result.json"
    args = ["--netuid", "772", "--from", "90", "--to", "100", "--out", str(path)]
    epoch = read.read_epoch

    def fails_at_101(link, netuid, before, at):
        if at.number == 101:
            raise ConnectionError("lost")
        return epoch(link, netuid, before, at)

    monkeypatch.setattr(read, "epoch_blocks", lambda *_: [100, 101])
    monkeypatch.setattr(read, "read_epoch", fails_at_101)
    assert read.main(args) == 2
    assert "lost" in capsys.readouterr().err
    first = json.loads(path.read_text())["epochs"]
    assert [e["block"] for e in first] == [100]
    # The second run takes epoch 100 from the file: the chain does not give its state any more.
    monkeypatch.setattr(read, "epoch_blocks", lambda *_: [100])
    link.lost = True
    assert read.main([*args, "--epochs", "1"]) == 0
    assert json.loads(path.read_text())["epochs"] == first
    # A stored epoch of another block is no use.
    first[0]["hashes"]["at"] = "0" * 64
    path.write_text(json.dumps({"netuid": 772, "epochs": first}))
    assert read.main([*args, "--epochs", "1"]) == 2


# --- What a new subnet gets ---


def test_a_small_pool_gets_less_than_its_price_and_a_switched_off_subnet_nothing():
    deep = {n: (0.01, 10**15, 0.0, True) for n in range(48)}  # so deep that the discount leaves them alone
    parts = split(deep | {48: (0.01, 1_000, 0.0, True), 49: (0.01, 10**15, 0.0, False)}, 1_000)
    # Half the price is half the share. The gate takes half of the others and leaves 1 / (1 + 2^3) of this one.
    assert parts[48] / parts[0] == pytest.approx(1 / 2 * (1 / 9) / (1 / 2))
    assert parts[49] == 0 and sum(parts.values()) == pytest.approx(1)
    parts = split(deep | {48: (0.01, 1_000, 0.0, True)}, 0)
    assert parts[48] == pytest.approx(parts[0])
    assert split(deep | {48: (0.01, 1_000, 1_000.0, True)}, 0)[48] == 0, "all of it is new money"


# --- Epochs read from testnet ---

RECORDS = sorted((ROOT / "research/money").glob("epochs-*.json"))


@pytest.mark.parametrize("path", RECORDS, ids=lambda path: path.stem)
def test_records_replay(path):
    """The formula gives the stored prediction and the stored differences again, without a network."""
    report = json.loads(path.read_text())
    assert report["formula_spec"] == read.FORMULA_SPEC and report["spec_version"] in read.SAME_PAYOUT
    if not report["epochs"]:
        assert report["netuid"] == 772 and report["emission_since"] is None
        assert f"no emission at block {report['head']['number']}" in read.summary(report)
    for epoch in report["epochs"]:
        predicted = payout.epoch_payout(epoch["inputs"])
        assert json.loads(json.dumps(read.shown(predicted))) == epoch["predicted"]
        assert read.compare(epoch["inputs"], predicted, epoch["observed"]) == epoch["differences"]
        paid = sum(credit["alpha"] for credit in predicted["credits"])
        assert paid + predicted["burned"] + predicted["recycled"] == sum(predicted["pending"].values())
        for mechanism in predicted["mechanisms"]:
            assert sum(mechanism["miners"].values()) == mechanism["budget"]["miner"]


def recorded() -> dict:
    return json.loads((ROOT / "research/money/epochs-611.json").read_text())


def test_ten_epochs_of_611_match():
    epochs = recorded()["epochs"]
    assert [epoch["block"] for epoch in epochs] == list(range(8_733_264, 8_736_505, 360))
    for epoch in epochs:
        assert epoch["observed"]["previous"] == epoch["block"] - 360
        assert epoch["differences"] == []
        assert [sum(amount > 0 for amount in server) for server in epoch["observed"]["server"]] == [19, 1]
        assert len(epoch["observed"]["alpha_dividends"]) == 4
        assert len(epoch["observed"]["stake_change"]) == 25
        assert len(epoch["observed"]["free"]) == 21
        assert sum(len(pool["shares"]) for pool in epoch["observed"]["pools"].values()) == 32


@pytest.mark.parametrize(
    "plant",
    [
        lambda s: s["pending"].update(miner=s["pending"]["miner"] + 1),
        lambda s: s["accounts"][s["neurons"][0]["hotkey"]].update(take=11797),
        lambda s: s["mechanisms"][0]["weights"]["0"][0].__setitem__(1, 65534),
    ],
)
def test_recorded_epoch_notices_a_change(plant):
    epoch = recorded()["epochs"][0]
    state = deepcopy(epoch["inputs"])
    plant(state)
    assert read.compare(state, payout.epoch_payout(state), epoch["observed"])


def test_stake_mismatch_even_with_a_commitment():
    epoch = recorded()["epochs"][0]
    seen = epoch["observed"]
    hot = seen["extrinsic_events"][0]["attributes"]["who"]
    seen["stake_change"][hot] += 1
    assert any(hot in d for d in read.compare(epoch["inputs"], epoch["predicted"], seen))
