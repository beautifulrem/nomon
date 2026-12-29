package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"maps"
	"math/big"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
)

type obj = map[string]any
type list = []any

const (
	M       int64 = 1000000
	U       int64 = 1000000000
	account       = "5FEcjV2ajPK2aeBy6xmQAWqViMX3sD7xixqS46yP8c7L8pHZ"
	owner         = "5DFwbqZ2Z8dXSCHVDdXoAF5z3WV52khR4KBqPGfzcLSVxpN9"
)

var schema, params, base, sources obj
var domains []string
var patterns = map[string]*regexp.Regexp{}
var version int64

type refusal string

func check(ok bool, code string) {
	if !ok {
		panic(refusal(code))
	}
}

func valid(ok bool)  { check(ok, "invalid") }
func o(x any) obj    { return x.(obj) }
func a(x any) list   { return x.(list) }
func s(x any) string { return x.(string) }
func n(x any) int64 {
	switch v := x.(type) {
	case int64:
		return v
	case int:
		return int64(v)
	case json.Number:
		i, e := v.Int64()
		valid(e == nil)
		return i
	}
	panic(refusal("invalid"))
}

func nz(x any) int64 {
	if x == nil {
		return 0
	}
	return n(x)
}

func dec(x int64) string  { return strconv.FormatInt(x, 10) }
func keys(x obj) []string { return slices.Sorted(maps.Keys(x)) }
func subset(x obj, fields ...string) obj {
	y := obj{}
	for _, k := range fields {
		y[k] = x[k]
	}
	return y
}

func has(xs any, x any) bool { return slices.Contains(a(xs), x) }
func flag(b bool) int64 {
	if b {
		return 1
	}
	return 0
}

func floor(v, d int64) int64 { valid(d > 0); return v/d - flag(v%d < 0) }
func integer(v any) *big.Int {
	switch x := v.(type) {
	case json.Number:
		r, ok := new(big.Int).SetString(x.String(), 10)
		valid(ok)
		return r
	case *big.Int:
		return new(big.Int).Set(x)
	default:
		return big.NewInt(n(v))
	}
}

func mulDiv(x, y, d int64) int64 {
	z := big.NewInt(x)
	z.Mul(z, big.NewInt(y)).Div(z, big.NewInt(d))
	valid(z.IsInt64())
	return z.Int64()
}

func plain(b []byte) string { return fmt.Sprintf("%x", sha256.Sum256(b)) }
func tagged(kind string, parts ...string) string {
	return plain([]byte(strings.Join(append([]string{"nomon:" + kind + ":" + dec(version)}, parts...), "\n")))
}

func digest(kind string, x any) string { return tagged(kind, string(wire(x))) }
func unhex(x any) []byte               { b, e := hex.DecodeString(s(x)); valid(e == nil); return b }
func parse(b []byte) any {
	d := json.NewDecoder(bytes.NewReader(b))
	d.UseNumber()
	var v any
	valid(d.Decode(&v) == nil && d.Decode(new(any)) == io.EOF)
	return v
}

func wire(v any) []byte {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	valid(enc.Encode(v) == nil)
	b := bytes.TrimSuffix(buf.Bytes(), []byte("\n"))
	// JSON permits literal line separators. Restore only unescaped sequences.
	if !bytes.Contains(b, []byte("\\u202")) {
		return b
	}
	out := make([]byte, 0, len(b))
	for i := 0; i < len(b); i++ {
		if b[i] == '\\' {
			if i+6 <= len(b) && string(b[i:i+5]) == "\\u202" && (b[i+5] == '8' || b[i+5] == '9') {
				out = append(out, 0xe2, 0x80, 0xa8+b[i+5]-'8')
				i += 5
				continue
			}
			out = append(out, b[i])
			i++
		}
		out = append(out, b[i])
	}
	return out
}

func loadRules(path string) {
	raw, e := os.ReadFile(filepath.Join(filepath.Dir(path), "schema.json"))
	valid(e == nil)
	schema = o(parse(raw))
	domains = nil
	for _, d := range a(schema["domains"]) {
		domains = append(domains, s(d))
	}
	for k, v := range o(schema["patterns"]) {
		// The regexp engine limits counted repeats to 1,000. Check link length separately.
		patterns[k] = full(strings.ReplaceAll(s(v), "[!-~]{1,2000}", "[!-~]+"))
	}
	patterns["address"] = full(s(schema["address"]))
	raw, e = os.ReadFile(path)
	valid(e == nil)
	params, base, sources = obj{}, obj{}, obj{}
	// Only the numeric parameters and relevant string arrays in this edition are needed.
	section := ""
	for _, line := range strings.Split(string(raw), "\n") {
		line = strings.TrimSpace(line)
		if strings.HasPrefix(line, "[") {
			section = strings.Trim(line, "[]")
			continue
		}
		k, v, ok := strings.Cut(line, " = ")
		if !ok {
			continue
		}
		v, _, _ = strings.Cut(v, " #")
		group, name, _ := strings.Cut(section, ".")
		switch group {
		case "meta":
			if k == "version" {
				version = n(parse([]byte(v)))
			}
		case "param":
			if k == "testnet" || k == "value" && params[name] == nil {
				params[name] = parse([]byte(strings.ReplaceAll(v, "_", "")))
			}
		case "domain":
			if k == "weight_ppm" {
				base[name] = parse([]byte(strings.ReplaceAll(v, "_", "")))
			}
			if k == "sources" {
				sources[name] = parse([]byte(v))
			}
		case "list":
			if k == "value" && (name == "licences" || name == "code_hosts" || name == "subnets") {
				params[name] = parse([]byte(v))
			}
		}
	}
	valid(version == 1)
}

func full(p string) *regexp.Regexp { return regexp.MustCompile("^(?:" + p + ")$") }
func match(k string, x any) bool {
	t, ok := x.(string)
	return ok && (k != "link" || len(t) <= len("https://")+2000) && patterns[k].MatchString(t)
}

func run(fn string, x obj, line []byte) any {
	switch fn {
	case "digest":
		return tagged(s(x["name"]), string(unhex(x["hex"])))
	case "tagged":
		parts := []string{}
		for _, v := range a(x["parts"]) {
			parts = append(parts, s(v))
		}
		return tagged(s(x["kind"]), parts...)
	case "decode":
		return canonical(unhex(x["hex"]), 1000)
	case "tree":
		return tree(a(x["files"]))
	case "file", "manifest", "admit":
		return file(fn, x)
	case "read_text":
		return readText(s(x["text"]))
	case "read_preference":
		return readPreference(s(x["text"]))
	case "preference":
		return preference(x)
	case "is_entry", "reveal", "enter", "open_claim", "clock", "season_at", "snapshot_blocks", "licensed", "delivery", "module":
		return entryOp(fn, x)
	case "starts", "order_entries", "project", "eligible", "order", "fix", "sample_offset":
		return tasks(fn, x)
	case "credit":
		return credit(n(x["saving_ppm"]))
	case "cost", "result_row", "saving", "bet", "job_limits":
		return score(fn, x)
	case "shares":
		return shares(a(x["line"]), n(x["round"]), params)
	case "domain_shares":
		return domainShares(x, params)
	case "steer":
		return steer(x, params)
	case "weights":
		return weights(x, params)
	case "split_mechanisms":
		amount, split := integer(x["amount"]), a(x["split"])
		valid(amount.Sign() >= 0 && len(split) == 2)
		left, right := n(split[0]), n(split[1])
		valid(left >= 0 && left <= 65535 && right == 65535-left)
		second := new(big.Int).Mul(amount, big.NewInt(right))
		second.Div(second, big.NewInt(65535))
		return list{amount.Sub(amount, second), second}
	case "to_u16", "readback":
		return quantize(fn, x)
	case "round", "step", "history":
		return replay(fn, x, line)
	}
	panic(refusal("invalid"))
}

func response(line []byte) (res obj) {
	res = obj{"id": nil}
	defer func() {
		if err := recover(); err != nil {
			code, ok := err.(refusal)
			if !ok {
				code = "invalid"
			}
			res["error"] = string(code)
		}
	}()
	req := o(parse(line))
	res["id"] = req["id"]
	valid(n(req["v"]) == version)
	res["out"] = run(s(req["fn"]), o(req["in"]), line)
	return
}

func main() {
	if len(os.Args) != 2 || !filepath.IsAbs(os.Args[1]) {
		os.Exit(2)
	}
	loadRules(os.Args[1])
	input := bufio.NewReader(os.Stdin)
	for {
		line, e := input.ReadBytes('\n')
		if len(line) > 0 {
			_, err := os.Stdout.Write(append(wire(response(line)), '\n'))
			if err != nil {
				os.Exit(1)
			}
		}
		if e == io.EOF {
			return
		}
		if e != nil {
			os.Exit(1)
		}
	}
}

// A stored domain map can reflect insertions from different rounds.
func storedOrder(line []byte) []string {
	var req struct {
		In struct {
			Before struct{ Domains json.RawMessage }
		}
	}
	valid(json.Unmarshal(line, &req) == nil)
	dec := json.NewDecoder(bytes.NewReader(req.In.Before.Domains))
	_, err := dec.Token()
	valid(err == nil)
	var order []string
	var skip json.RawMessage
	for dec.More() {
		key, err := dec.Token()
		valid(err == nil && dec.Decode(&skip) == nil)
		order = append(order, s(key))
	}
	return order
}
