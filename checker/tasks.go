package main

import (
	"cmp"
	"fmt"
	"math/big"
	"regexp"
	"slices"
	"strings"
)

var repository = regexp.MustCompile("^(?:[a-z+]+://|git@)(?:www\\.)?([a-z0-9.-]+)(?:/|:)([^/\\s]+)/([^/\\s?#]+)")

func project(x obj) string {
	source, name := strings.ToLower(s(x["source"])), strings.ToLower(s(x["name"]))
	if has(params["subnets"], source) {
		return source
	}
	if has(sources["weights"], source) {
		publisher, _, _ := strings.Cut(name, "/")
		return source + ":" + publisher
	}
	for _, raw := range a(x["addresses"]) {
		m := repository.FindStringSubmatch(strings.ToLower(s(raw)))
		if m != nil && has(params["code_hosts"], m[1]) && !slices.Contains([]string{"apps", "marketplace", "orgs", "sponsors", "users"}, m[2]) {
			return m[1] + "/" + m[2] + "/" + strings.TrimSuffix(m[3], ".git")
		}
	}
	return source + ":" + name
}

func place(row obj, team list, hashes any) list {
	key := s(row["hotkey"])
	r := n(row["cutoff_round"])
	var hash any
	switch h := hashes.(type) {
	case list:
		hash = h[r]
	case obj:
		hash = h[dec(r)]
	case nil:
		hash = fmt.Sprintf("%064x", r)
	}
	return list{int64(1 + slices.Index(team, any(key))), row["block"], tagged("tie", s(hash), key)}
}

func starts(roundBytes, codecs obj, running, queue list, limit int64) list {
	left := big.NewInt(limit)
	for d, v := range roundBytes {
		left.Sub(left, new(big.Int).Mul(integer(v), big.NewInt(nz(codecs[d]))))
	}
	for _, p := range running {
		left.Sub(left, integer(roundBytes[s(a(p)[1])]))
	}
	closed := map[string]bool{}
	out := list{}
	var first list
	for _, raw := range queue {
		p := a(raw)
		d := s(p[1])
		size := nz(roundBytes[d])
		if closed[d] || size == 0 {
			continue
		}
		if first == nil {
			first = p[:2]
		}
		cost := integer(p[2])
		cost.Add(cost, big.NewInt(size))
		if cost.Cmp(left) > 0 {
			closed[d] = true
			continue
		}
		left.Sub(left, cost)
		out = append(out, p[:2])
	}
	if len(out) == 0 && len(running) == 0 && first != nil {
		return list{first}
	}
	return out
}

type draw struct {
	candidate     obj
	rank, subrank string
}

func drawTasks(candidates list, hash string) map[string][]draw {
	valid(match("hash", hash))
	chosen := map[[2]string]draw{}
	for _, value := range candidates {
		c := o(value)
		d, p, src := s(c["domain"]), s(c["project"]), s(c["source"])
		valid(base[d] != nil)
		key := [2]string{d, p}
		item := draw{candidate: c, rank: tagged("select", hash, d, src, p)}
		if has(params["subnets"], src) {
			item.subrank = tagged("select", hash, d, src, p, s(c["version_new"]))
		}
		if prev, ok := chosen[key]; ok {
			if item.subrank != "" {
				if item.subrank >= prev.subrank {
					continue
				}
			} else if byFields(c, prev.candidate, list{"published", "source", "version_new"}) >= 0 {
				continue
			}
		}
		chosen[key] = item
	}
	out := map[string][]draw{}
	for k, v := range chosen {
		out[k[0]] = append(out[k[0]], v)
	}
	for _, items := range out {
		slices.SortFunc(items, func(x, y draw) int { return cmp.Compare(x.rank, y.rank) })
	}
	return out
}

func emptyDomains() obj {
	m := obj{}
	for _, d := range domains {
		m[d] = list{}
	}
	return m
}

func fix(x obj, drawn map[string][]draw) obj {
	selected, passed := emptyDomains(), emptyDomains()
	out := obj{"tasks": selected, "passed": passed, "few": list{}, "needed": nil}
	observations := map[string]map[int64]list{}
	for _, raw := range a(x["outcomes"]) {
		p := a(raw)
		d := s(p[0])
		if observations[d] == nil {
			observations[d] = map[int64]list{}
		}
		observations[d][n(p[1])] = p
	}
	large := false
	for _, d := range domains {
		sourceCap := int64(len(a(sources[d]))) >= n(params["source_max_from"])
		used := map[string]int64{}
		young := int64(0)
		hadLarge := large
		for i, item := range drawn[d] {
			c := item.candidate
			src := s(c["source"])
			fresh := n(x["cutoff_time"])-n(c["project_since"]) < 86400*n(params["young_project_days"])
			code := "T_PROJECT"
			if !(sourceCap && used[src] >= n(params["source_max"]) || fresh && young >= n(params["young_projects_max"])) {
				obs := observations[d][int64(i)]
				if obs == nil {
					out["needed"] = list{d, i}
					return out
				}
				code = s(obs[2])
				if code == "ok" {
					size := n(obs[3])
					bigTask := size > n(params["large_task_bytes"])
					if size > n(params["max_task_bytes"]) || bigTask && large {
						code = "T_SIZE"
					} else {
						large = large || bigTask
						used[src]++
						young += flag(fresh)
						selected[d] = append(a(selected[d]), i)
						if int64(len(a(selected[d]))) == n(params["tasks_per_round"]) {
							break
						}
						continue
					}
				}
			}
			passed[d] = append(a(passed[d]), list{i, code})
		}
		if int64(len(a(selected[d]))) < n(params["tasks_per_round"]) {
			selected[d] = list{}
			large = hadLarge
			out["few"] = append(a(out["few"]), d)
		}
	}
	return out
}

func tasks(fn string, x obj) any {
	switch fn {
	case "project":
		return project(x)
	case "starts":
		return starts(o(x["round_bytes"]), o(x["codecs"]), a(x["running"]), a(x["queue"]), n(params["max_run_bytes"]))
	case "order_entries":
		rows := a(x["rows"])
		out := list{}
		for _, r := range rows {
			o(r)["place"] = place(o(r), a(x["team"]), x["cutoff_hashes"])
		}
		sortEntries(rows)
		for _, r := range rows {
			out = append(out, o(r)["hotkey"])
		}
		return out
	case "eligible":
		c := o(x["candidate"])
		cutoff := n(x["cutoff_time"])
		src := sources[s(c["domain"])]
		check(src != nil && has(src, c["source"]), "T_TERMS")
		check(n(c["published"]) > cutoff && n(c["first_seen"]) > cutoff, "T_EARLY")
		check(cutoff-n(c["project_since"]) >= 86400*n(params["project_min_days"]), "T_PROJECT")
		return nil
	case "sample_offset":
		valid(match("hash", x["block_hash"]))
		diff := integer(x["length"])
		diff.Sub(diff, integer(params["sample_bytes"]))
		check(diff.Sign() >= 0, "T_SIZE")
		h, _ := new(big.Int).SetString(tagged("sample", s(x["block_hash"]), s(x["project"]), s(x["revision"])), 16)
		h.Mod(h, diff.Add(diff, big.NewInt(1)))
		return h.SetBit(h, 0, 0).SetBit(h, 1, 0)
	}
	drawn := drawTasks(a(x["candidates"]), s(x["block_hash"]))
	if fn == "fix" {
		return fix(x, drawn)
	}
	out := emptyDomains()
	for d, items := range drawn {
		for _, item := range items {
			c := item.candidate
			out[d] = append(a(out[d]), list{c["project"], c["source"], c["version_new"]})
		}
	}
	return out
}

func sortEntries(entries list) {
	slices.SortStableFunc(entries, func(x, y any) int { return slices.CompareFunc(a(o(x)["place"]), a(o(y)["place"]), compare) })
}
