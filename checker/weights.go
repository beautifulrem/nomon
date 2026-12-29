package main

import (
	"math/big"
	"slices"
)

func live(g list, round int64) *big.Int {
	x := integer(g[1])
	unit := big.NewInt(U)
	x.Mul(x, unit)
	decay := integer(g[2])
	valid(decay.Sign() >= 0 && decay.Cmp(unit) <= 0)
	if decay.Cmp(unit) != 0 {
		for age := round - n(g[0]); age > 0 && x.Sign() > 0; age-- {
			x.Mul(x, decay).Div(x, unit)
		}
	}
	return x
}

func shares(line list, round int64, p obj) list {
	mass := map[string]*big.Int{}
	full := n(p["full_gain_ppm"])
	total := new(big.Int)
	for i, item := range line {
		c := o(item)
		grants := a(c["gains"])
		if len(grants) == 0 {
			continue
		}
		key := s(c["hotkey"])
		m := mass[key]
		if m == nil {
			m = new(big.Int)
			mass[key] = m
		}
		for _, g := range grants {
			m.Add(m, live(a(g), round))
		}
		if i == len(line)-1 {
			m.Add(m, big.NewInt(mulDiv(full, n(p["standing_ppm"]), M)*U))
		}
	}
	for _, v := range mass {
		total.Add(total, v)
	}
	floor := new(big.Int).Mul(big.NewInt(full), big.NewInt(U))
	if total.Cmp(floor) < 0 {
		total = floor
	}
	result := obj{}
	rest := M
	for k, v := range mass {
		w := v.Mul(v, big.NewInt(M)).Div(v, total).Int64()
		if w > 0 {
			result[k] = w
			rest -= w
		}
	}
	return list{result, rest}
}

func domainShares(x, p obj) list {
	round, domain, ran := n(x["round"]), s(x["domain"]), n(x["ran"])
	valid(ran == 0 || ran == 1)
	book := a(x["book"])
	last := int64(-1)
	for i := len(book) - 1; i >= 0; i-- {
		r := o(book[i])
		if n(r["round"]) <= round && s(r["domain"]) == domain && s(r["kind"]) == "record" && n(r["credit_ppm"]) > 0 {
			last = n(r["round"])
			break
		}
	}
	out := shares(a(x["line"]), round, p)
	if round-last < n(p["dry_rounds"]) {
		return out
	}
	keep := n(p["dry_share_ppm"])
	cut := obj{}
	rest := M
	for k, v := range o(out[0]) {
		w := mulDiv(n(v), keep, M)
		if w > 0 {
			cut[k] = w
			rest -= w
		}
	}
	return list{cut, rest}
}

func checkTotals(m obj, known bool, limit int64) int64 {
	var sum int64
	for k, v := range m {
		check(!known || base[k] != nil, "W_CHECK")
		val := n(v)
		check(val >= 0 && val <= limit-sum, "W_CHECK")
		sum += val
	}
	return sum
}

func mechanism(claims, p obj) obj {
	pool := n(p["steer_pool_ppm"])
	free := pool - checkTotals(claims, true, pool)
	out := obj{}
	for _, d := range domains {
		out[d] = (nz(claims[d]) + free*n(base[d])/M) * M / pool
	}
	return out
}

func steer(x, p obj) obj {
	stakes, prefs, prev := o(x["stakes"]), o(x["preferences"]), o(x["previous"])
	total := new(big.Int)
	for _, v := range stakes {
		total.Add(total, integer(v))
	}
	support := map[string]*big.Rat{}
	for _, d := range domains {
		support[d] = new(big.Rat)
	}
	if total.Sign() > 0 {
		for wallet, raw := range prefs {
			weight := new(big.Rat)
			if v := stakes[wallet]; v != nil {
				weight.SetFrac(integer(v), total)
			}
			sum := new(big.Int)
			for d, v := range o(raw) {
				valid(base[d] != nil && integer(v).Sign() >= 0)
				sum.Add(sum, integer(v))
			}
			if sum.Cmp(big.NewInt(M)) < 0 {
				sum.SetInt64(M)
			}
			for d, v := range o(raw) {
				fraction := new(big.Rat).SetFrac(integer(v), sum)
				support[d].Add(support[d], fraction.Mul(fraction, weight))
			}
		}
	}
	pool, step := n(p["steer_pool_ppm"]), n(p["season_step_ppm"])
	demand := new(big.Rat)
	for _, v := range support {
		if v.Sign() == 0 {
			continue
		}
		denom := new(big.Rat).Add(v, big.NewRat(n(p["half_support_ppm"]), M))
		v.Mul(v, big.NewRat(n(p["domain_cap_ppm"]), 1)).Quo(v, denom)
		demand.Add(demand, v)
	}
	claims := obj{}
	var used, rises int64
	for _, d := range domains {
		v := support[d]
		old := nz(prev[d])
		if demand.Cmp(big.NewRat(pool, 1)) > 0 {
			v.Mul(v, big.NewRat(pool, 1)).Quo(v, demand)
		}
		claim := min(old+step, max(old-step, new(big.Int).Div(v.Num(), v.Denom()).Int64()))
		used += claim
		rises += max(0, claim-old)
		claims[d] = claim
	}
	if used > pool {
		for _, d := range domains {
			rise := n(claims[d]) - nz(prev[d])
			if rise > 0 {
				claims[d] = n(claims[d]) + floor(-(used-pool)*rise, rises)
			}
		}
	}
	return obj{"claims": claims, "mechanism_0": base, "mechanism_1": mechanism(claims, p)}
}

func weightRefusal() {
	if reason := recover(); reason != nil {
		if reason == refusal("W_KEY") || reason == refusal("W_UNCONFIRMED") {
			panic(reason)
		}
		panic(refusal("W_CHECK"))
	}
}

func weights(x, p obj) any {
	defer weightRefusal()
	owner := s(x["owner"])
	reg := a(x["registered"])
	ds := o(x["domain_shares"])
	check(has(reg, owner), "W_CHECK")
	for d, m := range ds {
		check(base[d] != nil, "W_CHECK")
		checkTotals(o(m), false, M)
	}
	assign := func(dist obj) obj {
		checkTotals(dist, true, M)
		sum, out := obj{}, obj{}
		rest := M
		for d, m := range ds {
			for k, v := range o(m) {
				if k != owner && has(reg, k) {
					sum[k] = nz(sum[k]) + n(v)*nz(dist[d])
				}
			}
		}
		for k, v := range sum {
			w := n(v) / M
			if w > 0 {
				out[k] = w
				rest -= w
			}
		}
		if rest > 0 {
			out[owner] = rest
		}
		return out
	}
	if dist := x["mechanism_domains"]; dist != nil {
		return assign(o(dist))
	}
	plans := list{}
	for i, dist := range []obj{base, mechanism(o(x["claims"]), p)} {
		alloc := assign(dist)
		rows := list{}
		for _, k := range keys(alloc) {
			label := "outside"
			if k == owner {
				label = "burned"
			} else if has(x["team"], k) {
				label = "team"
			}
			rows = append(rows, list{k, alloc[k], label})
		}
		plans = append(plans, obj{"block": x["block"], "round": x["round"], "mechanism": i, "rows": rows, "v": version, "version_key": x["version_key"]})
	}
	return plans
}

func upscale(values list) list {
	var top int64
	for _, v := range values {
		check(n(v) >= 0 && n(v) <= 65535, "W_CHECK")
		top = max(top, n(v))
	}
	if top == 0 {
		return values
	}
	const F int64 = 1 << 32
	out := list{}
	for _, v := range values {
		var z int64
		if top > 32768 {
			z = n(v) * (65535 * F / top)
		} else {
			z = n(v) * 65535 * F / top
		}
		out = append(out, (z+F/2)/F)
	}
	return out
}

func quantize(fn string, x obj) list {
	defer weightRefusal()
	if fn == "readback" {
		check(n(x["version_key"]) >= n(x["required"]), "W_KEY")
		v := upscale(a(x["planned"]))
		check(string(wire(v)) == string(wire(x["returned"])), "W_UNCONFIRMED")
		return v
	}
	if raw := x["raw_u16"]; raw != nil {
		return upscale(a(raw))
	}
	hot := a(x["hotkeys"])
	idx := map[string]int{}
	for i, k := range hot {
		_, exists := idx[s(k)]
		check(!exists, "W_CHECK")
		idx[s(k)] = i
	}
	dst, ok := idx[s(x["owner"])]
	check(ok, "W_CHECK")
	vals := make([]big.Int, len(hot))
	for key, w := range o(x["vector"]) {
		v := integer(w)
		check(v.Sign() >= 0, "W_CHECK")
		i, exists := idx[key]
		if !exists {
			i = dst
		}
		vals[i].Add(&vals[i], v)
	}
	top := slices.MaxFunc(vals, func(a, b big.Int) int { return a.Cmp(&b) })
	check(top.Sign() > 0, "W_CHECK")
	out := list{}
	for i := range vals {
		prod := new(big.Int).Mul(&vals[i], big.NewInt(65535))
		q, r := new(big.Int).QuoRem(prod, &top, new(big.Int))
		rel := r.Lsh(r, 1).Cmp(&top)
		v := q.Int64()
		if rel > 0 || rel == 0 && v%2 == 1 {
			v++
		}
		if v > 0 {
			out = append(out, list{i, v})
		}
	}
	return out
}
