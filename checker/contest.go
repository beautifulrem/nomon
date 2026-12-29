package main

import (
	"cmp"
	"maps"

	"slices"
	"strings"
)

type pair struct{ domain, id string }
type contest struct {
	state, rules, p, facts obj
	round                  int64
	order                  []string
	records                list
	evidence               map[pair]obj
	tests                  map[pair]*evidenceTest
	counts, sizes          obj
	roles                  map[pair]string
	jobs                   map[job]obj
	requested              map[job]bool
	compact                bool
}

func (c *contest) domain(d string) obj { return o(o(c.state["domains"])[d]) }
func (c *contest) rulesFor(e obj) obj {
	p := o(c.rules[s(e["rules"])])
	for _, k := range []string{"max_entries", "season_error_ppm", "season_rounds"} {
		valid(n(p[k]) == n(c.p[k]))
	}
	return p
}

func (c *contest) opening(b obj) int64 {
	return n(b["cutoff_round"]) + n(c.rulesFor(b)["sealed_rounds"])
}

func last(line list) obj            { return o(line[len(line)-1]) }
func identity(d string, e obj) pair { return pair{d, s(e["entry"])} }
func (c *contest) emit(d, kind string, e obj, reason, gain, payment, decay any) {
	row := subset(e, "entry", "hotkey", "bundle")
	maps.Copy(row, obj{"domain": d, "kind": kind, "round": c.round, "reason": reason, "gain_ppm": gain, "credit_ppm": payment, "decay_ppb": decay, "v": version, "sequence": c.state["sequence"], "previous": c.state["previous"]})
	c.state["sequence"] = n(c.state["sequence"]) + 1
	c.state["previous"] = digest("record", row)
	c.records = append(c.records, row)
	if kind == "start" || kind == "record" {
		codec := subset(e, "entry", "hotkey", "bundle")
		codec["gains"] = list{}
		codec["proven_ppm"] = 0
		codec["spent_ppm"] = 0
		dom := c.domain(d)
		dom["line"] = append(a(dom["line"]), codec)
	}
	if gain != nil {
		codec := last(a(c.domain(d)["line"]))
		codec["gains"] = append(a(codec["gains"]), list{c.round, payment, decay})
		codec["proven_ppm"] = credit(n(gain))
	}
}

func (c *contest) finish(d string, i int, reason string) {
	dom := c.domain(d)
	line := a(dom["line"])
	valid(i > 0)
	codec, prev := o(line[i]), o(line[i-1])
	c.emit(d, "end", codec, reason, nil, nil, nil)
	if reason == "R_BEATEN" {
		return
	}
	spent := n(prev["spent_ppm"])
	for _, raw := range a(codec["gains"]) {
		g := a(raw)
		spent += n(g[1])
		if i == len(line)-1 {
			spent -= live(g, c.round).Int64() / U
		}
	}
	codec["gains"] = list{}
	prev["spent_ppm"] = spent
	if reason == "R_LEFT" {
		return
	}
	prev["spent_ppm"] = spent + n(codec["spent_ppm"])
	if i+1 < len(line) {
		next := o(line[i+1])
		next["proven_ppm"] = n(next["proven_ppm"]) + n(codec["proven_ppm"])
	}
	dom["line"] = slices.Delete(line, i, i+1)
}

func (c *contest) setState(d string, e obj, state string, reason any) {
	e["state"] = state
	e["reason"] = reason
	if ev := c.evidence[identity(d, e)]; ev != nil {
		ev["state"] = state
	}
}

func (c *contest) refuse(id, reason string, failed bool) {
	for _, d := range c.order {
		dom := c.domain(d)
		for _, v := range a(dom["entries"]) {
			if o(v)["entry"] == id {
				c.setState(d, o(v), "refused", reason)
			}
		}
		for i, v := range a(dom["line"]) {
			if i == 0 || o(v)["entry"] != id {
				continue
			}
			end := reason
			if failed {
				end = "R_FAILED"
			}
			valid(end == "R_BROKEN_TERMS" || end == "R_NOT_REBUILT" || end == "R_FAILED")
			c.finish(d, i, end)
			break
		}
	}
}

func (c *contest) reset(d string, e obj, test int64) {
	id := identity(d, e)
	rival := last(a(c.domain(d)["line"]))["entry"]
	e["state"] = "testing"
	e["waited"] = 0
	ev := obj{"domain": d, "entry": id.id, "rival": rival, "test": test, "rounds": 0, "tasks": 0, "state": "testing", "v": version}
	c.evidence[id] = ev
	c.tests[id] = newTest(c.rulesFor(e), test, nil)
	c.tests[id].save(ev)
}

func (c *contest) align() {
	for _, d := range c.order {
		dom := c.domain(d)
		line := a(dom["line"])
		holder := last(line)
		keep := list{}
		for _, raw := range a(dom["entries"]) {
			e := o(raw)
			key := identity(d, e)
			ev := c.evidence[key]
			switch e["state"] {
			case "testing":
				if ev["rival"] != holder["entry"] {
					c.reset(d, e, n(ev["test"])+1)
					dom["waited"] = nil
				}
			case "record":
				if n(e["grows"]) <= 0 || holder["entry"] != e["entry"] || len(line) < 2 || o(line[len(line)-2])["entry"] != ev["rival"] || len(a(holder["gains"])) == 0 {
					delete(c.tests, key)
					delete(c.evidence, key)
					continue
				}
			}
			keep = append(keep, e)
		}
		dom["entries"] = keep
	}
}

func (c *contest) prepare() {
	for _, d := range c.order {
		dom := c.domain(d)
		keep := list{}
		for _, raw := range a(dom["entries"]) {
			e := o(raw)
			key := identity(d, e)
			switch e["state"] {
			case "testing", "waiting", "record":
				c.rulesFor(e)
				keep = append(keep, e)
			default:
				delete(c.evidence, key)
				delete(c.tests, key)
			}
		}
		dom["entries"] = keep
	}
	start := o(c.facts["start"])
	for _, d := range keys(start) {
		if o(c.state["domains"])[d] != nil {
			continue
		}
		valid(base[d] != nil)
		o(c.state["domains"])[d] = obj{"charged": obj{}, "entries": list{}, "line": list{}, "recent": list{}, "waited": nil}
		c.order = append(c.order, d)
		c.emit(d, "start", obj{"entry": "start:" + d, "hotkey": nil, "bundle": start[d]}, nil, nil, nil, nil)
	}
}

func (c *contest) arrivals() {
	bundles := a(c.facts["bundles"])
	slices.SortStableFunc(bundles, func(x, y any) int { return byFields(x, y, list{"block", "hotkey"}) })
	for _, v := range bundles {
		b := o(v)
		opening := c.opening(b)
		if opening > c.round || c.state["round"] != nil && opening <= n(c.state["round"]) {
			continue
		}
		valid(b["state"] == "fetched" || b["state"] == "admitted" || b["state"] == "refused")
		if b["reason"] == "C_SECOND" || b["reason"] == "C_UNREGISTERED" {
			continue
		}
		for _, d := range c.order {
			if b["domains"] != nil && !strings.Contains(s(b["domains"]), d[:1]) {
				continue
			}
			dom := c.domain(d)
			charged := o(dom["charged"])
			season := opening / n(c.p["season_rounds"])
			valid(n(c.p["max_entries"]) > 0)
			for nz(charged[dec(season)]) >= n(c.p["max_entries"]) {
				season++
			}
			charged[dec(season)] = nz(charged[dec(season)]) + 1
			if b["state"] == "refused" {
				continue
			}
			for _, raw := range a(dom["entries"]) {
				e := o(raw)
				ev := c.evidence[identity(d, e)]
				if e["hotkey"] == b["hotkey"] && (e["state"] == "waiting" || e["state"] == "testing") && nz(ev["proven_ppm"]) == 0 {
					c.setState(d, e, "expired", nil)
				}
			}
			sealed := list{}
			for _, triple := range a(dom["recent"]) {
				if n(a(triple)[0]) >= n(b["cutoff_round"]) {
					sealed = append(sealed, triple)
				}
			}
			e := subset(b, "entry", "hotkey", "cutoff_round", "rules")
			maps.Copy(e, obj{"place": place(b, a(c.facts["team"]), c.facts["cutoff_hashes"]), "bundle": b["manifest"], "season": season, "sealed": sealed, "waited": 0, "grows": 0, "state": "waiting", "reason": nil})
			dom["entries"] = append(a(dom["entries"]), e)
		}
	}
	for _, d := range c.order {
		sortEntries(a(c.domain(d)["entries"]))
	}
	for _, v := range bundles {
		b := o(v)
		if b["state"] == "refused" {
			c.refuse(s(b["entry"]), s(b["reason"]), false)
		}
	}
}

func (c *contest) queue() {
	fetched := map[string]bool{}
	for _, v := range a(c.facts["bundles"]) {
		if o(v)["state"] == "fetched" {
			fetched[s(o(v)["entry"])] = true
		}
	}
	c.roles = map[pair]string{}
	waiting := map[pair]obj{}
	order := []pair{}
	running := list{}
	codecs := obj{}
	for _, d := range c.order {
		dom := c.domain(d)
		line := a(dom["line"])
		active := nz(c.counts[d]) > 0
		for _, v := range a(dom["entries"]) {
			e := o(v)
			key := identity(d, e)
			switch e["state"] {
			case "waiting":
				if !fetched[key.id] && n(e["season"]) <= c.round/n(c.p["season_rounds"]) {
					order = append(order, key)
					waiting[key] = e
				}
			case "testing":
				if active {
					running = append(running, list{key.id, d})
				}
			case "record":
				c.roles[identity(d, o(line[len(line)-2]))] = "previous"
			}
		}
		c.roles[identity(d, last(line))] = "holder"
		c.roles[identity(d, o(line[0]))] = "start"
	}
	for k := range c.roles {
		codecs[k.domain] = nz(codecs[k.domain]) + 1
	}
	slices.SortStableFunc(order, func(x, y pair) int {
		r := slices.CompareFunc(a(waiting[x]["place"]), a(waiting[y]["place"]), compare)
		if r != 0 {
			return r
		}
		return cmp.Compare(x.domain, y.domain)
	})
	queue := list{}
	for _, key := range order {
		var size int64
		for _, raw := range a(waiting[key]["sealed"]) {
			size += n(a(raw)[2])
		}
		queue = append(queue, list{key.id, key.domain, size})
	}
	for _, raw := range starts(c.sizes, codecs, running, queue, n(c.p["max_run_bytes"])) {
		k := pair{s(a(raw)[1]), s(a(raw)[0])}
		c.reset(k.domain, waiting[k], 1)
	}
}

func totals(line list) (uncovered, paid int64) {
	for _, v := range line {
		codec := o(v)
		spent := n(codec["spent_ppm"])
		uncovered = max(0, uncovered-n(codec["proven_ppm"])) + spent
		paid += spent
		for _, raw := range a(codec["gains"]) {
			paid += n(a(raw)[1])
		}
	}
	return
}

func (c *contest) pay(d string, e obj, win bool) {
	line := a(c.domain(d)["line"])
	ev := c.evidence[identity(d, e)]
	rival := line
	want := credit(n(ev["proven_ppm"]))
	cap := n(ev["start_ppm"])
	var got int64
	if !win {
		rival = line[:len(line)-1]
		for _, raw := range a(last(line)["gains"]) {
			got += n(a(raw)[1])
		}
	}
	if len(rival) == 1 {
		cap = want
	}
	uncovered, _ := totals(rival)
	_, paid := totals(line)
	amount := max(0, min(want-uncovered-got, cap-paid))
	kind := "gain"
	if win {
		if len(line) > 1 {
			c.finish(d, len(line)-1, "R_BEATEN")
		}
		kind = "record"
	} else if want <= n(last(line)["proven_ppm"]) && amount == 0 {
		return
	}
	c.emit(d, kind, e, nil, ev["proven_ppm"], amount, c.rulesFor(e)["decay_ppb"])
}

func (c *contest) decide(d string) {
	dom := c.domain(d)
	line := a(dom["line"])
	entries := a(dom["entries"])
	for _, raw := range entries {
		e := o(raw)
		if e["state"] == "record" && last(line)["entry"] == e["entry"] && len(line) > 1 && o(line[len(line)-2])["entry"] == c.evidence[identity(d, e)]["rival"] {
			e["grows"] = n(e["grows"]) - 1
			c.pay(d, e, false)
		}
	}
	uncovered, paid := totals(line)
	eligible := map[string]bool{}
	winner := -1
	for i, raw := range entries {
		e := o(raw)
		if e["state"] != "testing" {
			continue
		}
		id := identity(d, e)
		ev := c.evidence[id]
		if n(ev["proven_ppm"]) > 0 && (len(line) == 1 || uncovered > 0 || n(ev["start_ppm"]) > paid) {
			eligible[id.id] = true
			if winner < 0 {
				winner = i
			}
		}
	}
	if winner < 0 {
		dom["waited"] = nil
	} else {
		e := o(entries[winner])
		p := c.rulesFor(e)
		if dom["waited"] == nil {
			dom["waited"] = 0
		} else {
			dom["waited"] = n(dom["waited"]) + 1
		}
		delay := false
		for _, v := range entries[:winner] {
			prior := o(v)
			if prior["state"] == "testing" && c.opening(prior) < n(e["cutoff_round"]) && c.tests[identity(d, prior)].pair.rows[0].mean.Cmp(initial) >= 0 {
				delay = true
				break
			}
		}
		if !delay || n(dom["waited"]) >= n(p["wait_rounds"]) {
			c.pay(d, e, true)
			c.setState(d, e, "record", nil)
			e["grows"] = max(0, n(p["growth_rounds"])-n(e["waited"]))
			dom["waited"] = nil
			return
		}
	}
	for _, raw := range entries {
		e := o(raw)
		if e["state"] != "testing" {
			continue
		}
		id := identity(d, e)
		if eligible[id.id] {
			e["waited"] = n(e["waited"]) + 1
		} else if n(c.evidence[id]["rounds"]) >= n(c.rulesFor(e)["term_rounds"]) {
			c.setState(d, e, "expired", nil)
		}
	}
}

func (c *contest) closeRound() {
	for _, d := range c.order {
		for i, raw := range a(c.domain(d)["line"]) {
			codec := o(raw)
			if len(a(codec["gains"])) > 0 && !has(c.facts["registered"], codec["hotkey"]) {
				c.finish(d, i, "R_LEFT")
			}
		}
	}
	c.align()
	earliest := c.round + 1
	for _, raw := range a(c.facts["bundles"]) {
		b := o(raw)
		if b["state"] == "committed" || b["state"] == "readable" {
			earliest = min(earliest, n(b["cutoff_round"]))
		}
	}
	for _, d := range c.order {
		dom := c.domain(d)
		recent := a(dom["recent"])
		if nz(c.counts[d]) > 0 {
			recent = append(recent, c.triple(d))
		}
		dom["recent"] = slices.DeleteFunc(recent, func(v any) bool { return n(a(v)[0]) < earliest })
	}
	c.state["round"] = c.round
}

func (c *contest) triple(d string) list { return list{c.round, c.counts[d], c.sizes[d]} }
