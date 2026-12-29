package main

import (
	"net/netip"
	"net/url"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"
)

const quicknet int64 = 1692803367

var head = full("n([0-9]{1,9})([a-z])")
var digits = full("0|[1-9][0-9]{0,15}")
var revision = full("[0-9a-f]{40}")
var word = full("[a-z]+")

func decimal(t, code string) int64 {
	x, e := strconv.ParseInt(t, 10, 64)
	check(e == nil && digits.MatchString(t) && x <= 9007199254740991, code)
	return x
}

func address(t string) bool {
	m := patterns["address"].FindStringSubmatch(t)
	if m == nil || len(t) > 300 {
		return false
	}
	pinned := false
	for _, part := range strings.Split(m[3], "/") {
		if part == "." || part == ".." {
			return false
		}
		pinned = pinned || revision.MatchString(part)
	}
	for _, h := range a(schema["moving"]) {
		if m[1] == h || strings.HasSuffix(m[1], "."+s(h)) {
			return pinned
		}
	}
	return true
}

func readText(t string) list {
	fields := strings.Split(t, "|")
	m := head.FindStringSubmatch(fields[0])
	check(len(fields) > 1 && m != nil && utf8.ValidString(t), "C_FORMAT")
	kinds, ok := o(schema["texts"])[m[2]]
	check(ok && m[1] == dec(version), "C_VERSION")
	check(len(fields) == len(a(kinds))+1, "C_FORMAT")
	out := list{m[2]}
	for i, k := range a(kinds) {
		v := fields[i+1]
		if k == "integer" {
			out = append(out, decimal(v, "C_FORMAT"))
			continue
		}
		if k == "address" {
			check(address(v), "C_FORMAT")
		} else {
			check(match(s(k), v), "C_FORMAT")
		}
		out = append(out, v)
	}
	return out
}

func classifier(x obj, reveal bool) (ans int64) {
	defer func() {
		if recover() != nil {
			ans = flag(!reveal)
		}
	}()
	fields := a(x["fields"])
	if reveal && len(fields) != 1 {
		return 0
	}
	for _, f := range fields {
		check(a(f)[0] == "raw", "C_FORMAT")
		b := unhex(a(f)[1])
		kind := readText(string(b))[0]
		if reveal {
			return flag(kind == "r" && plain(b) == x["hash"])
		}
		if kind != "l" && kind != "s" && kind != "t" {
			return 1
		}
	}
	return flag(len(fields) == 0)
}

func season(first, block int64) int64 {
	return floor(block-first, n(params["round_blocks"])*n(params["season_rounds"]))
}

func published(r any) int64 { return quicknet + 3*(n(r)-1) }

// Shared, protocol, documentation, benchmarking and reserved networks.
var reserved = []netip.Prefix{
	netip.PrefixFrom(netip.AddrFrom4([4]byte{100, 64}), 10),
	netip.PrefixFrom(netip.AddrFrom4([4]byte{192}), 24),
	netip.PrefixFrom(netip.AddrFrom4([4]byte{192, 0, 2}), 24),
	netip.PrefixFrom(netip.AddrFrom4([4]byte{198, 18}), 15),
	netip.PrefixFrom(netip.AddrFrom4([4]byte{198, 51, 100}), 24),
	netip.PrefixFrom(netip.AddrFrom4([4]byte{203, 0, 113}), 24),
	netip.PrefixFrom(netip.AddrFrom4([4]byte{240}), 4),
	netip.MustParsePrefix("2001:db8::/32"),
}

func delivery(t string) bool {
	u, e := url.Parse(t)
	if e != nil || u.Scheme != "https" || u.User != nil || u.Hostname() == "" {
		return false
	}
	if u.Port() != "" {
		port, err := strconv.Atoi(u.Port())
		if err != nil || port <= 0 || port > 65535 {
			return false
		}
	}
	h := strings.ToLower(u.Hostname())
	if ip, err := netip.ParseAddr(h); err == nil {
		if ip.Zone() != "" {
			return false
		}
		ip = ip.Unmap()
		if !ip.IsGlobalUnicast() || ip.IsPrivate() {
			return false
		}
		for _, r := range reserved {
			if r.Contains(ip) {
				return false
			}
		}
		return true
	}
	return h != "localhost" && !strings.HasSuffix(h, ".localhost") && !full("(?:0x[0-9a-f]+|[0-9]+)(?:\\.(?:0x[0-9a-f]+|[0-9]+))*\\.?").MatchString(h)
}

func entryOp(fn string, x obj) any {
	rb := n(params["round_blocks"])
	lock := x["time_lock"] == nil || n(x["time_lock"]) == 1
	switch fn {
	case "clock":
		return list{max(0, floor(n(x["block"])-n(x["first"]), rb)+1), floor(n(x["time"])-quicknet+2, 3) + 1}
	case "season_at":
		return season(n(x["first"]), n(x["block"]))
	case "snapshot_blocks":
		rounds := n(params["season_rounds"])
		end := n(x["first"]) + n(x["season"])*rounds*rb - 1
		gap := rounds / 3 * rb
		return list{end - 2*gap, end - gap, end}
	case "is_entry", "reveal":
		return classifier(x, fn == "reveal")
	case "enter":
		check(n(x["registered"]) == 1, "C_UNREGISTERED")
		check(n(x["entered"]) == 0, "C_SECOND")
		fields := a(x["fields"])
		check(len(fields) == 1, "C_FORMAT")
		f := a(fields[0])
		check(len(f) == 3, "C_FORMAT")
		if lock {
			check(f[0] == "sealed" && f[2] != nil, "C_FORMAT")
			check(published(f[2]) >= n(x["cutoff_time"])+n(params["sealed_rounds"])*rb*n(x["block_seconds"]), "C_EARLY")
		} else {
			check(f[0] == "raw", "C_FORMAT")
			k := readText(string(unhex(f[1])))[0]
			check(k != "r", "C_EARLY")
			check(k == "c", "C_FORMAT")
		}
	case "open_claim":
		if lock {
			check(published(x["drand_round"]) <= n(x["last_moment"]), "C_LATE")
		} else {
			check(x["reveal_block"] != nil, "C_LATE")
			delta := n(x["reveal_block"]) - n(x["opening_cutoff"])
			check(delta >= 0, "C_EARLY")
			check(delta <= n(params["open_blocks"]), "C_LATE")
		}
		check(x["content"] != nil, "C_FORMAT")
		b := unhex(x["content"])
		r := readText(string(b))
		check(r[0] == "r", "C_FORMAT")
		check(r[3] == x["hotkey"] && (lock || plain(b) == x["claim_hash"]), "C_MISMATCH")
		return r
	case "licensed":
		licensed(x["licence"], x["text_bytes"])
	case "delivery":
		check(delivery(s(x["url"])), "F_ADDRESS")
		check(n(x["status"]) == 200, "F_UNREACHABLE")
		check(n(x["bytes"]) <= n(x["size"]), "F_SIZE")
		check(x["found"] == x["sha256"], "F_HASH")
	case "module":
		k := s(x["measure"])
		valid(slices.Contains([]string{"max_functions", "max_locals", "max_table_entries", "max_items", "max_function_weight", "max_module_weight"}, k) && n(x["value"]) >= 0)
		if n(x["value"]) > n(params[k]) {
			check(!strings.HasSuffix(k, "weight"), "B_COMPILE")
			panic(refusal("B_MODULE"))
		}
	}
	return nil
}

func readPreference(text string) obj {
	lines := strings.Split(text, "\n")
	check(len(lines) >= 5 && lines[0] == "nomon preference "+dec(version), "P_FORMAT")
	out, shares := obj{}, obj{}
	for i, key := range []string{"network", "netuid", "nonce", "until"} {
		k, v, _ := strings.Cut(lines[i+1], " ")
		check(k == key, "P_FORMAT")
		if k == "network" {
			check(match("hash", v), "P_FORMAT")
			out[k] = v
		} else {
			out[k] = decimal(v, "P_FORMAT")
		}
	}
	names := []string{}
	var sum int64
	for _, line := range lines[5:] {
		k, v, _ := strings.Cut(line, " ")
		check(word.MatchString(k) && digits.MatchString(v), "P_FORMAT")
		val, _ := strconv.ParseInt(v, 10, 64)
		names = append(names, k)
		shares[k] = val
		sum += val
	}
	for _, k := range names {
		check(base[k] != nil, "P_DOMAIN")
	}
	check(slices.Equal(names, domains), "P_FORMAT")
	check(sum <= M, "P_SHARES")
	out["domains"] = shares
	return out
}

func preference(x obj) obj {
	network := o(x["network"])
	first := n(network["first_cutoff"])
	var previous any
	lastBlock := int64(-1)
	nonces := map[string]int64{}
	known := x["known"] == nil
	appendRow := func(i int, row obj) obj {
		block := n(row["block"])
		key := s(row["coldkey"])
		p := readPreference(s(row["text"]))
		check(p["network"] == strings.TrimPrefix(s(network["genesis"]), "0x") && n(p["netuid"]) == n(network["netuid"]), "P_FOREIGN")
		until := n(p["until"])
		check(block <= until, "P_EXPIRED")
		check(season(first, block) == season(first, until), "P_SEASON")
		if last, ok := nonces[key]; ok {
			check(n(p["nonce"]) > last, "P_REPLAY")
		}
		origin := "remark"
		if row["signature"] != nil {
			origin = "log"
			check(match("signature", row["signature"]) && verifySignature(key, s(row["text"]), s(row["signature"])), "P_SIGNATURE")
		}
		check(block >= lastBlock, "P_LOG")
		r := obj{"block": block, "coldkey": key, "origin": origin, "previous": previous, "sequence": i, "signature": row["signature"], "text": row["text"], "v": version}
		previous = digest("preference", r)
		lastBlock = block
		nonces[key] = n(p["nonce"])
		known = known || previous == x["known"]
		return r
	}
	prior := a(x["prior"])
	func() {
		defer func() {
			if recover() != nil {
				panic(refusal("P_LOG"))
			}
		}()
		for i, y := range prior {
			row := o(y)
			check(match("account", row["coldkey"]) && string(wire(appendRow(i, row))) == string(wire(row)), "P_LOG")
		}
	}()
	check(known, "P_LOG")
	row := subset(x, "text", "block", "signature")
	key := account
	if x["coldkey"] != nil {
		key = s(x["coldkey"])
	}
	row["coldkey"] = key
	r := appendRow(len(prior), row)
	check(x["owner"] == key || n(x["stake"]) > 0, "P_HOTKEY")
	return r
}
