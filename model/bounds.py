"""Range certificates for valid protocol inputs. All scalar extrema below use integers."""

import ast
import sys
from fractions import Fraction
from itertools import product

from spec import cost, entries, formats, limits, params, records, rewards, steering, tasks, weights
from spec.params import PPM

JSON = formats.MAX_INTEGER
U64 = (1 << 64) - 1
U16 = weights.U16_MAX
UNIT = rewards.UNIT


def rejected(fn, *args):
    try:
        fn(*args)
    except ValueError:
        return
    raise AssertionError((fn, args))


def schema():
    assert JSON == (1 << 53) - 1 < U64
    for kind, (low, high) in formats.RANGES.items():
        assert -JSON <= low <= high <= JSON
        for v in (low - 1, low, high, high + 1, True, None):
            assert formats.fits(kind, v) == (type(v) is int and low <= v <= high)
    for sign in (-1, 1):
        data = formats.encode([sign * JSON])
        assert formats.decode(data, len(data)) == [sign * JSON]
        rejected(formats.encode, sign * (JSON + 1))
        rejected(formats.decode, str(sign * (JSON + 1)).encode(), 32)
    for n in (0, JSON, JSON + 1, U64, U64 + 1, 10**1000 - 1):
        assert formats.fits("big", str(n)) and not formats.fits("big", n)
    for bad in ("00", "-1", "+1", str(10**1000)):
        assert not formats.fits("big", bad)
    wire_fields()


def wire_fields():
    for kind in ("l", "t", "s"):
        hashes = ["f" * 64] * (len(formats.TEXTS[kind]) - 1)
        assert formats.read_text(formats.write_text(kind, JSON, *hashes))[1] == JSON
        rejected(formats.write_text, kind, JSON + 1, *hashes)
    args = ("f" * 64, JSON, JSON, JSON)
    assert formats.read_preference(formats.write_preference(*args, params.domains()))["nonce"] == JSON
    rejected(formats.write_preference, *args, dict.fromkeys(formats.DOMAINS, PPM))
    fields = formats.FILES
    pending = list(fields.values())
    while pending:
        node = pending.pop()
        if isinstance(node, list):
            assert node  # check() indexes lists modulo len(kind)
            pending.extend(node)
        elif isinstance(node, dict):
            pending.extend(node.values())
    for field in ("wealth", "start_wealth"):
        assert fields["evidence"][0][field] == {"<big>": {"<big>": "big"}}
        assert fields["evidence"][0][field + "_peak"] == {"<big>": "big"}
    assert fields["stakes"]["rows"][0]["alpha"] == fields["stakes"]["total"] == "big"
    assert fields["stakes"]["support"] == {"<domain>": "big"}
    for field in ("fuel_pack", "fuel_unpack"):
        assert all(t[field] == "big?" for t in (formats.RESULT_ROW, fields["measured"][0], fields["receipt"]["result"]))
    assert fields["job"]["limits"]["fuel"] == "big" and fields["result"]["fuel"] == "big?"
    assert all(0 <= n <= JSON for n in params.meta().values())


def clock(p):
    # Last complete round with a representable publish block. Translation by first preserves differences.
    period, seasons = p["round_blocks"], p["season_rounds"]
    assert 0 < period <= p["publish_block"] and seasons >= 3 and entries.DRAND_SECONDS > 0
    last = (JSON - p["publish_block"]) // period
    for r in (0, 1, seasons - 1, seasons, last):
        boundary = entries.cutoff_block(r, 0, p)
        assert 0 <= boundary <= JSON - p["publish_block"]
        assert entries.round_of(boundary - 1, 0, p) == r
        assert entries.round_of(boundary, 0, p) == r + 1
        assert entries.season(r, p) == steering.season_at(boundary, 0, p) == r // seasons
    for n in (1, last // seasons):
        end = steering.season_start(n, 0, p)
        a, b, c = steering.snapshot_blocks(n, 0, p)
        assert 0 <= a < b < c == end - 1 <= JSON
    for t in (entries.DRAND_START, JSON - entries.DRAND_SECONDS):
        r = entries.drand_round_at(t)
        assert 1 <= r <= JSON and entries.drand_time(r - 1) < t <= entries.drand_time(r) <= JSON
    assert 0 < p["open_blocks"] < period
    assert 0 < p["sealed_rounds"] * period * U16 <= JSON
    assert 0 <= last + p["sealed_rounds"] < JSON


def selection(p):
    assert 0 < p["project_min_days"] * tasks.DAY <= p["young_project_days"] * tasks.DAY <= JSON
    size, count = p["max_task_bytes"], p["tasks_per_round"]
    assert 0 < p["large_task_bytes"] <= size and 0 < p["sample_bytes"] <= size
    assert 0 < p["screen_tasks"] <= count
    assert 0 < p["source_max"] <= count and 0 <= p["young_projects_max"] <= count
    # At most three entries plus the start, holder and predecessor, in every domain.
    assert len(formats.DOMAINS) * (6 + 3 * p["sealed_rounds"]) * count * size <= JSON
    job = ("f" * 64, "project", "revision")
    rejected(tasks.sample_offset, *job, p["sample_bytes"] - 1, p)
    for length in (p["sample_bytes"], p["sample_bytes"] + 3, size, JSON):
        offset = tasks.sample_offset(*job, length, p)
        assert 0 <= offset <= length - p["sample_bytes"] and offset % 4 == 0
    item = ("A", "native")
    for diff in (-1, 0, 1):
        load = p["max_run_bytes"] + diff
        out = entries.starts([item], [("B", "native")], {"native": 1}, {"native": 1}, {item: load - 3}, p)
        assert out == ([item] if diff <= 0 else [])


def costs(p):
    size, module = p["max_task_bytes"], p["max_unpacker_bytes"]
    assert 0 <= p["unpacker_share_ppm"] <= PPM and module * PPM <= U64
    # Even with a second task's worth of framing, the affine cost and the signed saving numerator fit.
    high = cost.cost(size, module, p, size)
    assert 0 < high <= 2 * size + module <= JSON and high * PPM < 1 << 63
    for patch, unpack, framing in product((0, size), (0, module), (0, size)):
        charge = cost.unpacker_share(unpack, p)
        assert (charge - 1) * PPM < unpack * p["unpacker_share_ppm"] <= charge * PPM
        if patch + charge + framing:
            assert cost.cost(patch, unpack, p, framing) == patch + charge + framing <= high
        else:
            rejected(cost.cost, patch, unpack, p, framing)
    for side in ("pack", "unpack"):
        fuel = p[f"fuel_{side}_fixed"] + p[f"fuel_{side}_per_mib"] * -(-size // (1 << 20))
        assert 0 < fuel <= U64 and formats.fits("big", str(fuel))
    savings(high, p["cap_ppm"], p["start_cap_ppm"])
    job = {
        "domain": "native",
        "entry": "5" * 48 + ":1",
        "role": "challenger",
        "round": JSON,
        "index": p["tasks_per_round"] - 1,
    }
    digest = "f" * 64
    report = {"code": "ok", "fuel": str(U64), "output": {"size": size, "sha256": digest}}
    row = cost.result_row(job, digest, cost.unpacker_share(module, p), report, report, p, 1, size)
    assert row["cost"] == high and row["saving_ppm"] == -p["cap_ppm"]
    assert formats.dump("results", [row])


def savings(high, cap, start):
    # log_gain doubles the smaller operand until 1 <= larger/smaller < 2.
    # Thus the numerator sent to credit is in [0, PPM/2], including an upward rounding.
    assert 2 * high <= U64 and high.bit_length() * (rewards.credit(PPM // 2) + 1) <= JSON
    for a in (1, high):
        values = sorted({1, max(1, a // 2), max(1, a // 2 + 1), a, high})
        paired = [records.capped_saving(a, b, cap) for b in values]
        logs = [records.log_gain(a, b, cap, start) for b in values]
        decreasing(paired, -cap, cap)
        decreasing(logs, -cap, start)
        rejected(records.capped_saving, a, 0, cap)
        rejected(records.log_gain, a, 0, cap, start)
    assert records.saving(None, high, cap) == -cap and records.saving(high, None, cap) is None


def decreasing(values, low, high):
    assert values == sorted(values, reverse=True) and low <= min(values) <= max(values) <= high


def ladders(p):
    assert 0 < p["margin_ppm"] < p["cap_ppm"] <= PPM // 2
    assert p["ladder_step_ppm"] > 0
    assert 0 < p["season_error_ppm"] <= PPM
    assert p["max_entries"] >= 3
    threshold = records.threshold(p)
    assert (threshold - 1) * p["season_error_ppm"] < p["max_entries"] * PPM <= threshold * p["season_error_ppm"]
    assert all(records.goal(p, n) == threshold * 2**n <= U64 for n in range(1, 5))
    ev, start = records.Evidence.new(p), records.StartEvidence.new(p)
    for m, _, bets, *_ in start.rows:
        assert bets == records.StartEvidence.bets_for(start.cap_loss, m, p["bets"])
    specs = [(m, ev.bets, PPM, ev.cap_ppm) for m in ev.ladder_ppm]
    specs += [(m, bs, 4 * PPM, start.cap_gain) for m, _, bs, *_ in start.rows]
    assert ev.ladder_ppm and start.rows
    assert records.ONE == U64 + 1
    horizon = p["sealed_rounds"] + p["term_rounds"] + p["wait_rounds"] + p["growth_rounds"]
    steps = horizon * p["tasks_per_round"]
    assert 0 < steps <= JSON
    assert 0 <= p["screen_wealth_ppm"] <= PPM
    for m, bets, den, top in specs:
        assert 0 < m <= top <= JSON and bets
        for b in bets:
            # The multiplier is affine increasing. All wealth and its mean lie in the same positive envelope.
            assert b > 0 and 0 < den - b * (ev.cap_ppm + m)
            factor = den + b * (top - m)
            assert den <= factor <= U64
            assert records.ONE * factor**steps < 10**1000 * den**steps
    ladder_edges(ev, start, p)


def ladder_edges(ev, start, p):
    for gain in (-ev.cap_ppm, 0, ev.cap_ppm):
        ev.add(gain)
        start.add(gain)
    start.add(start.cap_gain)
    assert records.Evidence.read(ev.write(), p) == ev
    assert records.StartEvidence.read(start.write(), p) == start
    assert ev.proven_ppm(1) <= ev.cap_ppm and start.proven_ppm(1) <= start.cap_gain
    rejected(ev.add, ev.cap_ppm + 1)
    rejected(start.add, -start.cap_loss - 1)


def payments(p):
    # credit: non-negative power and sum are monotone in s by induction (positive k, PPM).
    # Bound both accumulators after every iteration with the upper endpoint s = PPM/2.
    power, total = PPM**2, 0
    for k in range(1, 60):
        assert power * (PPM // 2) <= U64
        power = power * (PPM // 2) // PPM
        total += power // k
        assert 0 <= total <= PPM**2
    assert rewards.credit(0) == 0 and rewards.credit(PPM // 2) == total // PPM
    rejected(rewards.credit, PPM // 2 + 1)
    decay, full = p["decay_ppb"], p["full_gain_ppm"]
    assert 0 < decay < UNIT and 0 < full <= PPM and 0 <= p["standing_ppm"] <= PPM
    # Each round admits one crown, each line at most three granted entries.
    # Spent is moved, never added on top of the same grant. Growth pays just the increment.
    cap = rewards.credit(p["cap_ppm"])
    assert 3 * cap + full <= JSON and (3 * cap + full) * UNIT <= U64
    for v in (0, 1, cap):
        last = v * UNIT
        for age in range(p["growth_rounds"] + 1):
            value = rewards.live(v, age, decay)
            assert 0 <= value <= last and value // UNIT + rewards.faded(v, age, decay) == v
            last = value
    # Multiplying a live balance by decay and mass by PPM deliberately uses wide integers.
    assert 0 < full * UNIT <= U64
    assert 0 <= p["growth_rounds"] <= JSON and 0 <= p["wait_rounds"] <= JSON
    # A dry cut scales a share of at most PPM and leaves all rounding dust vacant.
    dry, keep = p["dry_rounds"], p["dry_share_ppm"]
    assert 0 < dry <= JSON
    assert 0 <= keep <= PPM
    assert PPM**2 <= JSON
    line = [{"hotkey": "a", "gains": [[0, full, decay]]}]
    book = [{"kind": "record", "domain": "native", "round": 0, "credit_ppm": full}]
    ordinary, _ = rewards.shares(line, dry, p)
    paid, vacant = rewards.domain_shares(line, book, "native", dry, True, p)
    assert paid.get("a", 0) == ordinary.get("a", 0) * keep // PPM
    assert 0 <= vacant <= PPM
    assert sum(paid.values()) + vacant == PPM
    record_extrema(p, cap)


def record_extrema(p, limit):
    # For each domain at most one start, one crown and growth per round, one end per entry per round.
    rounds = p["sealed_rounds"] + 3
    assert len(formats.DOMAINS) * (1 + rounds * (2 + 3)) <= JSON
    assert rounds * p["tasks_per_round"] <= JSON and 3 <= p["max_entries"] <= JSON
    # Test each corner of the three grants, including deletion of each predecessor in turn.
    for grants in product((0, limit), repeat=3):
        line = []
        for i, value in enumerate((0, *grants)):
            row = {"kind": "record" if i else "start", "entry": str(i), "hotkey": str(i), "bundle": None, "round": i}
            records.enter(line, row | {"credit_ppm": value, "gain_ppm": p["cap_ppm"], "decay_ppb": p["decay_ppb"]})
        for i in (1, 2, 3):
            records.enter(line, {"kind": "end", "entry": str(i), "round": 3, "reason": "R_FAILED"})
            assert 0 <= records.already_paid(line) <= records.domain_credit(line) <= sum(grants) <= 3 * limit
            assert max(c["proven_ppm"] for c in line) <= 3 * limit
        assert records.domain_credit(line) == sum(grants[:2])


def allocation(p):
    pool, cap, step = (p[name + "_ppm"] for name in ("steer_pool", "domain_cap", "season_step"))
    assert 0 < p["half_support_ppm"] <= PPM
    assert 0 < step <= cap <= pool <= PPM
    base = params.domains()
    assert sum(base.values()) == PPM and min(base.values()) >= 0
    # Fraction denominators are total*spread (>0), half+support (>0) and mass (>pool).
    for stake in (0, 1, U64):
        support = steering.support({"a": stake}, {"a": base}, list(base))
        assert sum(support.values()) == int(stake > 0)
    steering_corners(base, step, cap, pool, p)
    # If an excess E exists, E <= total rise R because old <= pool. For each rise r,
    # ceil(r E / R) <= r and the sum of those deductions is at least E.
    assert len(base) * cap * step <= U64
    assert PPM**2 <= JSON
    paid = {k: {k: PPM} for k in base}
    for flags in product((False, True), repeat=len(base)):
        keys = [k for k, flag in zip(base, flags, strict=True) if flag]
        vector = weights.hotkey_weights(paid, base, [*keys, "burn"], "burn")
        assert sum(vector.values()) == PPM and vector.get("burn", 0) == PPM - sum(base[k] for k in keys)


def steering_corners(base, step, cap, pool, p):
    for values in product((0, step, cap), repeat=len(base)):
        if sum(values) > pool:
            continue
        old = dict(zip(base, values, strict=True))
        for d in base:
            backing = {k: Fraction(int(k == d)) for k in base}
            claims = steering.steer(backing, old, p)
            assert all(0 <= x <= cap and abs(x - old[k]) <= step for k, x in claims.items())
            assert sum(claims.values()) <= pool
            for vector in steering.mechanism_vectors(base, claims, p):
                assert min(vector.values()) >= 0 and sum(vector.values()) <= PPM


def quantization():
    # A rounded value is monotone. Below top, q <= U16-1, and at top the remainder vanishes.
    shift = weights.FIXED_SHIFT
    assert U16 == 2**16 - 1 and 0 < shift < 64 and PPM * U16 < U64
    assert (weights.I32F32_THRESHOLD * U16 << shift) + (1 << (shift - 1)) < 1 << 63
    assert (U16 << shift) + (1 << (shift - 1)) < 1 << 63
    for top in range(1, U16 + 1):
        # Both branches multiply by a non-negative constant. Enumerate every possible maximum.
        assert weights.chain_upscale_u16([0, top]) == [0, U16]
    assert weights.chain_upscale_u16([0]) == [0]
    assert weights.chain_upscale_u16(list(range(U16 + 1))) == list(range(U16 + 1))
    for top in (1, 2, U16, PPM):
        data = sorted({0, 1, top // 2, top - 1, top})
        out = weights.quantize_u16(dict(enumerate(data)))
        assert list(out.values()) == sorted(out.values()) and 0 < min(out.values()) <= max(out.values()) == U16
    rejected(weights.quantize_u16, {0: 0})
    rejected(weights.quantize_u16, {U16 + 1: 1})
    assert weights.quantize_u16({0: 0, U16: PPM}) == {U16: U16}


def job_bounds(p):
    assert limits.MIB > 0 and limits.MS > 0 and p["min_fuel_per_second"] > 0
    task = p["max_task_bytes"]
    for kind in ("check", "pack", "unpack"):
        for old_b, new_b in ((0, 0), (0, task), (task, 0), (task // 2, task - task // 2)):
            lim = limits.job_limits(kind, old_b, new_b, p)
            assert formats.fits("big", lim["fuel"])
            assert 0 <= int(lim["fuel"]) <= U64
            for key in ("compile_ms", "memory", "output", "wall_ms"):
                assert 0 <= lim[key] <= JSON
    rejected(limits.job_limits, "pack", -1, 0, p)
    rejected(limits.job_limits, "unpack", 0, -1, p)


def inventory():
    """Check all functions, including nested ones. New arithmetic needs a reviewed range and divisor argument."""
    found = {}
    divisors = set()
    for path in sorted(params.SPEC_DIR.rglob("*.py")):
        tree = ast.parse(path.read_text())
        for n in ast.walk(tree):
            if isinstance(n, ast.FunctionDef):
                line = n.decorator_list[0].lineno if n.decorator_list else n.lineno
                found[str(path), line, n.name] = path.stem
            if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.FloorDiv, ast.Mod)):
                divisors.add(ast.unparse(n.right))
            if isinstance(n, ast.Call) and ast.unparse(n.func) in {"Fraction", "divmod"} and len(n.args) == 2:
                divisors.add(ast.unparse(n.args[1]))
    assert divisors == {
        "MIB",
        "PPM",
        "2",
        "3",
        "4",
        "k",
        "UNIT",
        "DRAND_SECONDS",
        "p['min_fuel_per_second']",
        "p['round_blocks']",
        "p['season_rounds']",
        "p['season_error_ppm']",
        "p['steer_pool_ppm']",
        "season_start(1, first, p) - first",
        "len(kind)",
        "places",
        "record_cost",
        "base",
        "own",
        "n",
        "len(self.bets)",
        "len(bs)",
        "step",
        "den",
        "full",
        "total * spread",
        "half + s",
        "mass",
        "sum(rise.values())",
        "top",
    }, divisors
    return found


def catalog():
    version = params.version_path(params.meta()["version"])
    assert formats.rules_hash(version) == formats.rules_hash()
    assert formats.fits("hash", formats.spec_hash())
    assert list(params.sources()) == formats.DOMAINS
    assert params.aliases("task_licences")
    for name in params.names("subnets"):
        assert formats.fits("int", params.subnet(name)["since"])
    for kind in ("records", "results", "evidence"):
        assert formats.dump(kind, []) == b"[]"
    assert not entries.is_reveal([], "f" * 64)


def boundaries():
    catalog()
    schema()
    quantization()
    for network in ("mainnet", "testnet", "localnet"):
        p = params.load(network)
        contest = records._Round(records.new(), {"round": 0, "rules": "v", "results": [], "tasks": []}, {"v": p})
        assert contest.racing({"rules": "v", "row": records.Evidence.new(p).write()})
        clock(p)
        selection(p)
        costs(p)
        job_bounds(p)
        ladders(p)
        payments(p)
        allocation(p)


def prove():
    from vectors.make import CASES, HERE, lines

    found = inventory()
    missing = set(found)

    def witness(frame, event, value):
        if event != "return":
            return
        code = frame.f_code
        key = code.co_filename, code.co_firstlineno, code.co_name
        if key in found:
            missing.discard(key)
            if type(value) is int:
                assert -JSON <= value <= JSON or code.co_name in ("live", "present", "goal"), key

    prior = sys.getprofile()
    sys.setprofile(witness)
    try:
        boundaries()
        for name in CASES:
            assert lines(name) == (HERE / f"{name}.jsonl").read_bytes().splitlines(), name
    finally:
        sys.setprofile(prior)
    assert not missing, sorted(missing)
    return len(found)
