package main

import (
	"math/big"
	"slices"
	"strings"
)

func credit(v int64) int64 {
	valid(v >= 0 && v <= M/2)
	power, sum := M*M, int64(0)
	for k := int64(1); k <= 59 && power > 0; k++ {
		power = power * v / M
		sum += power / k
	}
	return sum / M
}

func saving(own, rival any, p obj) (any, any) {
	if rival == nil {
		return nil, nil
	}
	cap := n(p["cap_ppm"])
	if own == nil {
		return -cap, -cap
	}
	l, r := integer(own), integer(rival)
	valid(l.Sign() > 0 && r.Sign() > 0)
	loss := l.Cmp(r) > 0
	delta := new(big.Int).Sub(r, l)
	delta.Mul(delta, big.NewInt(M)).Div(delta, r)
	relative := -cap
	if delta.IsInt64() {
		relative = min(cap, max(-cap, delta.Int64()))
	}
	if !loss {
		l, r = r, l
	}
	h := int64(l.BitLen() - r.BitLen())
	r.Lsh(r, uint(h))
	if r.Cmp(l) > 0 {
		r.Rsh(r, 1)
		h--
	}
	delta.Sub(l, r).Mul(delta, big.NewInt(M))
	gain := h * (credit(M/2) + flag(loss))
	if delta.Sign() > 0 {
		if loss {
			delta.Add(delta, l).Sub(delta, big.NewInt(1))
		}
		gain += credit(delta.Div(delta, l).Int64()) + flag(loss)
	}
	if loss {
		gain = -gain
	}
	return relative, min(n(p["start_cap_ppm"]), max(-cap, gain))
}

func cost(patch, framing, charged any) *big.Int {
	v, w, c := integer(patch), integer(framing), integer(charged)
	valid(v.Sign() >= 0 && w.Sign() >= 0 && c.Sign() >= 0)
	v.Add(v, w).Add(v, c)
	valid(v.Sign() > 0)
	return v
}

func resultRow(x obj) obj {
	job := o(x["job"])
	row := subset(job, "domain", "entry", "index", "role", "round")
	row["v"] = version
	for _, k := range []string{"cost", "patch_bytes", "patch_sha256", "output_sha256", "fuel_pack", "fuel_unpack", "saving_ppm"} {
		row[k] = nil
	}
	rival := x["rival_cost"]
	valid(match("hash", x["expected_sha256"]) && (rival == nil || integer(rival).Sign() > 0))
	pack := o(x["pack"])
	code := s(pack["code"])
	if code == "ok" {
		code = s(o(x["unpack"])["code"])
	}
	valid(match("code", code) && (code == "ok" || strings.HasPrefix(code, "X_") || strings.HasPrefix(code, "I_")))
	if code == "ok" {
		unpack := o(x["unpack"])
		patch, output := o(pack["output"]), o(unpack["output"])
		valid(match("hash", patch["sha256"]) && match("hash", output["sha256"]) && match("big", pack["fuel"]) && match("big", unpack["fuel"]))
		if output["sha256"] != x["expected_sha256"] {
			code = "X_HASH"
		} else {
			row["patch_bytes"] = patch["size"]
			row["patch_sha256"] = patch["sha256"]
			row["output_sha256"] = output["sha256"]
			row["fuel_pack"] = pack["fuel"]
			row["fuel_unpack"] = unpack["fuel"]
			row["cost"] = cost(patch["size"], x["framing_bytes"], x["charged_bytes"])
		}
	}
	row["code"] = code
	if job["role"] == "challenger" {
		row["saving_ppm"], _ = saving(row["cost"], rival, params)
	}
	return row
}

func jobLimits(x obj) obj {
	kind := s(x["kind"])
	oldBytes, newBytes := integer(x["old_bytes"]), integer(x["new_bytes"])
	valid((kind == "check" || kind == "pack" || kind == "unpack") && oldBytes.Sign() >= 0 && newBytes.Sign() >= 0)
	mib := new(big.Int).Add(oldBytes, newBytes)
	mib.Add(mib, big.NewInt(1_048_576-1)).Div(mib, big.NewInt(1_048_576))
	fuel := big.NewInt(0)
	if kind != "check" {
		fuel.Mul(integer(params["fuel_"+kind+"_per_mib"]), mib).Add(fuel, integer(params["fuel_"+kind+"_fixed"]))
	}
	compileMs := new(big.Int).Mul(integer(params["max_compile_seconds"]), big.NewInt(1000))
	minRate := integer(params["min_fuel_per_second"])
	valid(minRate.Sign() > 0)
	runMs := new(big.Int).Mul(fuel, big.NewInt(1000))
	runMs.Add(runMs, minRate).Sub(runMs, big.NewInt(1)).Div(runMs, minRate)
	wallMs := new(big.Int).Add(compileMs, runMs)
	return obj{
		"compile_ms": compileMs,
		"fuel":       fuel.String(),
		"memory":     integer(params["guest_memory_bytes"]),
		"output":     newBytes,
		"wall_ms":    wallMs,
	}
}

func score(fn string, x obj) any {
	switch fn {
	case "job_limits":
		return jobLimits(x)
	case "cost":
		c := integer(x["unpacker_bytes"])
		valid(c.Sign() >= 0)
		c.Mul(c, integer(params["unpacker_share_ppm"])).Add(c, big.NewInt(M-1)).Div(c, big.NewInt(M))
		return obj{"cost": cost(x["patch_bytes"], x["framing_bytes"], c), "charged_bytes": c}
	case "result_row":
		return resultRow(x)
	case "saving":
		r, g := saving(x["own"], x["rival"], params)
		return list{r, g}
	}
	b := newTest(params, n(x["test"]), nil)
	for _, raw := range a(x["costs"]) {
		t := a(raw)
		r, _ := saving(t[2], t[1], params)
		_, g := saving(t[2], t[0], params)
		b.pair.update(r)
		b.start.update(g)
	}
	return obj{"goal": new(big.Int).Rsh(&b.goal, 64).String(), "present": b.pair.rows[0].mean.String(), "proven": b.proof(b.pair), "start": b.proof(b.start)}
}

var initial = new(big.Int).Lsh(big.NewInt(1), 64)

type rung struct {
	margin     int64
	bets       []int64
	wealth     []big.Int
	mean, peak big.Int
}
type ladder struct {
	rows    []rung
	divisor int64
}
type evidenceTest struct {
	pair, start ladder
	goal        big.Int
}

func (l *ladder) add(m int64, bets []int64, stored obj, prefix string) {
	if len(bets) == 0 {
		return
	}
	r := rung{margin: m, bets: bets, wealth: make([]big.Int, len(bets))}
	r.peak.Set(initial)
	var values obj
	if stored != nil && len(o(stored[prefix+"wealth"])) != 0 {
		values = o(o(stored[prefix+"wealth"])[dec(m)])
		_, ok := r.peak.SetString(s(o(stored[prefix+"wealth_peak"])[dec(m)]), 10)
		valid(ok)
	}
	for i, b := range bets {
		if values == nil {
			r.wealth[i].Set(initial)
		} else {
			_, ok := r.wealth[i].SetString(s(values[dec(b)]), 10)
			valid(ok)
		}
	}
	r.average()
	l.rows = append(l.rows, r)
}

func (r *rung) average() {
	r.mean.Set(&r.wealth[0])
	for i := 1; i < len(r.wealth); i++ {
		r.mean.Add(&r.mean, &r.wealth[i])
	}
	if len(r.bets) == 2 {
		r.mean.Rsh(&r.mean, 1)
	} else if len(r.bets) > 2 {
		r.mean.Div(&r.mean, big.NewInt(int64(len(r.bets))))
	}
	if r.mean.Cmp(&r.peak) > 0 {
		r.peak.Set(&r.mean)
	}
}

func newTest(p obj, test int64, stored obj) *evidenceTest {
	t := &evidenceTest{}
	t.pair.divisor = M
	t.start.divisor = 4 * M
	entries, err := integer(p["max_entries"]), integer(p["season_error_ppm"])
	valid(entries.Sign() > 0 && err.Sign() > 0 && test >= 0)
	entries.Mul(entries, big.NewInt(M)).Add(entries, err).Sub(entries, big.NewInt(1)).Div(entries, err)
	t.goal.Lsh(entries, uint(test+64))
	cap, step := n(p["cap_ppm"]), n(p["ladder_step_ppm"])
	valid(step > 0 && cap <= M/2 && n(p["margin_ppm"]) < cap)
	bets := []int64{}
	for _, b := range a(p["bets"]) {
		bets = append(bets, n(b))
	}
	largest := slices.Max(bets)
	addStart := func(m int64) {
		bs := []int64{}
		for _, b := range bets {
			if b*(cap+m) < M {
				bs = append(bs, 4*b)
			}
		}
		if len(bs) < len(bets) {
			for _, b := range []int64{6, 4, 3, 2} {
				if b < 4*largest && b*(cap+m) < 4*M && !slices.Contains(bs, b) {
					bs = append(bs, b)
					break
				}
			}
		}
		t.start.add(m, bs, stored, "start_")
	}
	var last int64
	for m := n(p["margin_ppm"]); m < cap; m += step {
		t.pair.add(m, bets, stored, "")
		last = credit(m)
		addStart(last)
	}
	for m := (last/(2*step) + 1) * 2 * step; m <= n(p["start_cap_ppm"]); m += 2 * step {
		addStart(m)
	}
	return t
}

func (l *ladder) update(value any) {
	if value == nil {
		return
	}
	x := n(value)
	var scale big.Int
	d := big.NewInt(l.divisor)
	for i := range l.rows {
		r := &l.rows[i]
		for j, b := range r.bets {
			w := &r.wealth[j]
			scale.SetInt64(l.divisor + b*(x-r.margin))
			w.Mul(w, &scale).Div(w, d)
		}
		r.average()
	}
}

func (t *evidenceTest) proof(l ladder) int64 {
	var m int64
	for i := range l.rows {
		if l.rows[i].peak.Cmp(&t.goal) < 0 {
			break
		}
		m = l.rows[i].margin
	}
	return m
}

func (t *evidenceTest) save(e obj) {
	e["proven_ppm"] = t.proof(t.pair)
	e["start_ppm"] = t.proof(t.start)
	for k, l := range map[string]ladder{"wealth": t.pair, "start_wealth": t.start} {
		wealth, peaks := obj{}, obj{}
		for i := range l.rows {
			r := &l.rows[i]
			values := obj{}
			for j, b := range r.bets {
				values[dec(b)] = r.wealth[j].String()
			}
			wealth[dec(r.margin)] = values
			peaks[dec(r.margin)] = r.peak.String()
		}
		e[k] = wealth
		e[k+"_peak"] = peaks
	}
}
