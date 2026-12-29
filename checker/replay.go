package main

import (
	"maps"
	"math/big"
	"slices"
	"strings"
)

type job struct {
	pair
	round, index int64
}

func (c *contest) request(key pair, r, i int64) obj {
	k := job{key, r, i}
	c.requested[k] = true
	role := c.roles[key]
	if role == "" {
		role = "challenger"
	}
	if row := c.jobs[k]; row != nil {
		valid(row["role"] == role && (role == "challenger" || row["saving_ppm"] == nil))
		return row
	}
	valid(c.compact)
	table := o(c.facts["outcomes"])
	value := table[key.id+"@"+dec(r)+":"+dec(i)]
	if value == nil {
		value = table[key.id]
	}
	if value == nil {
		value = int64(100000)
	}
	row := obj{"role": role, "cost": value, "code": "ok"}
	if code, ok := value.(string); ok {
		row["code"] = code
		row["cost"] = nil
	}
	c.jobs[k] = row
	return row
}

func (c *contest) evaluate(d string, e obj) {
	k := identity(d, e)
	ev := c.evidence[k]
	p := c.rulesFor(e)
	t := c.tests[k]
	if t == nil {
		t = newTest(p, n(ev["test"]), ev)
		c.tests[k] = t
	}
	rival := pair{d, s(ev["rival"])}
	start := pair{d, "start:" + d}
	threshold := new(big.Int).Mul(initial, integer(p["screen_wealth_ppm"]))
	for _, raw := range append(a(e["sealed"]), c.triple(d)) {
		triple := a(raw)
		r, count := n(triple[0]), n(triple[1])
		screen := min(n(p["screen_tasks"]), count)
		for _, batch := range [][2]int64{{0, screen}, {screen, count}} {
			if batch[0] == batch[1] {
				continue
			}
			if batch[0] == screen && t.proof(t.pair) == 0 && new(big.Int).Mul(&t.pair.rows[0].mean, big.NewInt(M)).Cmp(threshold) < 0 {
				continue
			}
			failed := false
			var tasks int64
			for i := batch[0]; i < batch[1]; i++ {
				own, other, anchor := c.request(k, r, i), c.request(rival, r, i), c.request(start, r, i)
				rel, _ := saving(own["cost"], other["cost"], p)
				if other["role"] == "previous" && other["cost"] == nil {
					rel = -n(p["cap_ppm"])
				}
				if own["role"] == "challenger" && !c.compact {
					value := own["saving_ppm"]
					valid((value == nil && rel == nil) || (value != nil && rel != nil && n(value) == n(rel)))
				}
				if own["code"] != "ok" {
					failed = true
				}
				if !failed {
					_, gain := saving(own["cost"], anchor["cost"], p)
					t.pair.update(rel)
					t.start.update(gain)
					if rel != nil {
						tasks++
					}
				}
			}
			if failed {
				return
			}
			ev["tasks"] = n(ev["tasks"]) + tasks
		}
		ev["rounds"] = n(ev["rounds"]) + 1
	}
	t.save(ev)
	e["sealed"] = list{}
}

func (c *contest) judge() {
	for k := range c.roles {
		for i := int64(0); i < nz(c.counts[k.domain]); i++ {
			c.request(k, c.round, i)
		}
	}
	for _, d := range c.order {
		if nz(c.counts[d]) == 0 {
			continue
		}
		for _, v := range a(c.domain(d)["entries"]) {
			e := o(v)
			if e["state"] == "testing" || e["state"] == "record" {
				c.evaluate(d, e)
			}
		}
	}
	valid(len(c.jobs) == len(c.requested))
	failures := []job{}
	for k, v := range c.jobs {
		if v["code"] != "ok" && v["role"] != "previous" {
			failures = append(failures, k)
		}
	}
	slices.SortFunc(failures, func(x, y job) int {
		if x.domain != y.domain {
			return strings.Compare(x.domain, y.domain)
		}
		if x.id != y.id {
			return strings.Compare(x.id, y.id)
		}
		if x.round != y.round {
			return int(x.round - y.round)
		}
		return int(x.index - y.index)
	})
	seen := map[string]bool{}
	holders := obj{}
	for _, d := range c.order {
		holders[d] = last(a(c.domain(d)["line"]))["entry"]
	}
	for _, k := range failures {
		if !seen[k.id] {
			c.refuse(k.id, s(c.jobs[k]["code"]), true)
			seen[k.id] = true
		}
	}
	for _, d := range c.order {
		if nz(c.counts[d]) > 0 && last(a(c.domain(d)["line"]))["entry"] == holders[d] {
			c.decide(d)
		}
	}
}

func (c *contest) transition(f obj) {
	c.facts = f
	c.round = n(f["round"])
	c.p = o(c.rules[s(f["rules"])])
	c.records = list{}
	if nz(f["void"]) != 0 {
		return
	}
	valid(c.state["round"] == nil || c.round > n(c.state["round"]))
	c.counts, c.sizes = obj{}, obj{}
	c.jobs = map[job]obj{}
	c.requested = map[job]bool{}
	if c.compact {
		count := n(f["tasks"])
		valid(count >= 0)
		c.counts["native"] = count
		c.sizes["native"] = count * 1000
	} else {
		for _, raw := range a(f["tasks"]) {
			task := o(raw)
			d := s(task["domain"])
			c.counts[d] = nz(c.counts[d]) + 1
			c.sizes[d] = nz(c.sizes[d]) + n(task["new_tree_bytes"]) + n(task["old_tree_bytes"])
		}
		for _, raw := range a(f["results"]) {
			row := o(raw)
			k := job{identity(s(row["domain"]), row), n(row["round"]), n(row["index"])}
			valid(c.jobs[k] == nil && (row["code"] == "ok") == (row["cost"] != nil))
			c.jobs[k] = row
		}
	}
	c.prepare()
	c.arrivals()
	c.align()
	c.queue()
	c.judge()
	c.closeRound()
}

func (c *contest) report(claims obj, owner, block, key any) obj {
	evidence := list{}
	all, dist := obj{}, obj{}
	for _, d := range c.order {
		dom := c.domain(d)
		for _, raw := range a(dom["entries"]) {
			if ev := c.evidence[identity(d, o(raw))]; ev != nil {
				evidence = append(evidence, ev)
			}
		}
		sh := shares(a(dom["line"]), c.round, c.p)
		all[d] = sh
		dist[d] = sh[0]
	}
	slices.SortFunc(evidence, func(x, y any) int { return byFields(x, y, list{"domain", "entry"}) })
	plans := weights(obj{"round": c.round, "owner": owner, "block": block, "version_key": key, "team": c.facts["team"], "registered": c.facts["registered"], "domain_shares": dist, "claims": claims}, c.p)
	return obj{"claims": claims, "records": c.records, "state": digest("state", c.state), "evidence": digest("evidence", evidence), "shares": all, "weights": plans}
}

func replay(fn string, x obj, line []byte) any {
	c := contest{compact: fn != "round", evidence: map[pair]obj{}, tests: map[pair]*evidenceTest{}}
	if !c.compact {
		c.rules = o(x["rules"])
		c.state = o(x["before"])
		c.order = keys(o(c.state["domains"]))
		if len(c.order) > 1 {
			c.order = storedOrder(line)
		}
		for _, v := range a(c.state["evidence"]) {
			ev := o(v)
			k := identity(s(ev["domain"]), ev)
			valid(c.evidence[k] == nil)
			c.evidence[k] = ev
		}
		delete(c.state, "evidence")
		c.transition(o(x["facts"]))
		return c.report(o(x["claims"]), x["owner"], x["block"], x["version_key"])
	}
	c.state = obj{"domains": obj{}, "previous": nil, "round": nil, "sequence": 0, "v": version}
	p := maps.Clone(params)
	if x["rules_override"] != nil {
		maps.Copy(p, o(x["rules_override"]))
	}
	hash := strings.Repeat("ab", 32)
	c.rules = obj{hash: p}
	events, states, history := list{}, list{}, list{}
	claims := obj{}
	season := int64(-1)
	for _, raw := range a(x["steps"]) {
		f := o(raw)
		f["rules"] = hash
		f["start"] = obj{"native": strings.Repeat("cd", 32)}
		f["team"] = list{}
		c.transition(f)
		if fn == "step" {
			states = append(states, digest("state", c.state))
			for _, v := range c.records {
				row := o(v)
				value := row["reason"]
				if value == nil {
					value = row["gain_ppm"]
				}
				events = append(events, list{c.round, row["kind"], row["entry"], value})
			}
			continue
		}
		if nz(f["void"]) != 0 && len(history) > 0 {
			prev := maps.Clone(last(history))
			prev["records"] = list{}
			history = append(history, prev)
			continue
		}
		current := c.round / n(p["season_rounds"])
		if current != season && nz(f["void"]) == 0 {
			claims = o(steer(obj{"stakes": f["stakes"], "preferences": f["preferences"], "previous": claims}, p)["claims"])
			season = current
		}
		block := c.round*n(p["round_blocks"]) + n(p["plan_block"])
		history = append(history, c.report(claims, owner, block, version))
	}
	if fn == "step" {
		return obj{"events": events, "states": states}
	}
	return history
}
