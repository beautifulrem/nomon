package main

import (
	"bufio"
	"bytes"
	"crypto/sha3"
	"encoding/hex"
	"fmt"
	"maps"
	"math/big"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"slices"
	"strings"
	"testing"
)

var packageDir = os.Getenv("NOMON_PACKAGE")

func TestMain(m *testing.M) {
	if packageDir == "" {
		temp, err := os.MkdirTemp("", "nomon-vectors-")
		if err != nil {
			panic(err)
		}
		defer os.RemoveAll(temp)
		packageDir = filepath.Join(temp, "package")
		cmd := exec.Command("uv", "run", "--locked", "-m", "vectors.export", packageDir)
		cmd.Dir = ".."
		if output, err := cmd.CombinedOutput(); err != nil {
			panic(fmt.Sprintf("%v: %s", err, output))
		}
	}
	loadRules(filepath.Join(packageDir, "rules.toml"))
	m.Run()
}

func differences(t *strings.Builder, path string, want, got any) {
	if reflect.DeepEqual(want, got) {
		return
	}
	switch w := want.(type) {
	case obj:
		if g, ok := got.(obj); ok && slices.Equal(keys(w), keys(g)) {
			for _, k := range keys(w) {
				differences(t, path+"/"+k, w[k], g[k])
			}
			return
		}
	case list:
		if g, ok := got.(list); ok && len(g) == len(w) {
			for i, x := range w {
				differences(t, fmt.Sprintf("%s/%d", path, i), x, g[i])
			}
			return
		}
	}
	fmt.Fprintf(t, "- %s expected %s, actual %s\n", path, wire(want), wire(got))
}

func checkParameters(table string) error {
	remaining := maps.Clone(params)
	for _, line := range strings.Split(table, "\n") {
		if line == "" {
			break
		}
		name, value, ok := strings.Cut(strings.TrimPrefix(line, "| `"), "` | ")
		if !ok {
			continue
		}
		got := string(wire(remaining[name]))
		want := strings.TrimSuffix(value, " |")
		if !strings.HasPrefix(want, "[") {
			want = strings.ReplaceAll(want, ",", "")
		}
		if got != want {
			return fmt.Errorf("%s: rules %s, table %s", name, got, want)
		}
		delete(remaining, name)
	}
	for _, name := range []string{"licences", "code_hosts", "subnets"} {
		delete(remaining, name)
	}
	if len(remaining) != 0 {
		return fmt.Errorf("missing parameters: %v", keys(remaining))
	}
	return nil
}

func TestParameters(t *testing.T) {
	data, err := os.ReadFile(filepath.Join(packageDir, "engine.md"))
	if err != nil {
		t.Fatal(err)
	}
	_, table, _ := strings.Cut(string(data), "|---|---:|\n")
	if err := checkParameters(table); err != nil {
		t.Fatal(err)
	}
	if err := checkParameters(strings.Replace(table, "7,200", "7,201", 1)); err == nil {
		t.Fatal("missed one block drift")
	}
	t.Logf("%d effective parameters match", len(params)-3)
}

func TestVectors(t *testing.T) {
	f, err := os.Open(filepath.Join(packageDir, "vectors.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	scan := bufio.NewScanner(f)
	scan.Buffer(nil, 16<<20)
	var input bytes.Buffer
	var cases []obj
	for scan.Scan() {
		v := o(parse(scan.Bytes()))
		cases = append(cases, v)
		input.Write(wire(subset(v, "id", "fn", "in", "v")))
		input.WriteByte('\n')
	}
	manifest, err := os.ReadFile(filepath.Join(packageDir, "manifest.json"))
	if err != nil || scan.Err() != nil || len(cases) < 1261 || int64(len(cases)) != n(o(parse(manifest))["vectors"]) {
		t.Fatalf("Read %d vectors, err=%v", len(cases), scan.Err())
	}
	cmd := exec.Command("./checker", filepath.Join(packageDir, "rules.toml"))
	cmd.Stdin = &input
	cmd.Stderr = os.Stderr
	output, err := cmd.Output()
	if err != nil {
		t.Fatal(err)
	}
	lines := bytes.Split(bytes.TrimSuffix(output, []byte("\n")), []byte("\n"))
	if len(lines) != len(cases) {
		t.Fatalf("got %d responses", len(lines))
	}
	mismatches := 0
	var log strings.Builder
	functions := map[string]bool{}
	for i, v := range cases {
		want := maps.Clone(v)
		delete(want, "fn")
		delete(want, "in")
		delete(want, "v")
		got := parse(lines[i])
		functions[s(v["fn"])] = true
		if reflect.DeepEqual(want, got) {
			continue
		}
		fmt.Fprintf(&log, "\n### %s (%s)\n\n", v["id"], v["fn"])
		differences(&log, "", want, got)
		mismatches++
		t.Errorf("Mismatch on %s (%s)", v["id"], v["fn"])
	}
	if mismatches > 0 {
		t.Log(log.String())
	}
	t.Logf("%d operations, %d/%d passed, %d mismatches", len(functions), len(cases)-mismatches, len(cases), mismatches)
}

func TestBoundaryArithmetic(t *testing.T) {
	if floor(-1, 3) != -1 || credit(0) != 0 {
		t.Fatal("floor or zero credit")
	}
	r, g := saving(int64(2000001), int64(2000000), params)
	if n(r) != -1 || n(g) != -2 {
		t.Fatal(r, g)
	}
	x := parse([]byte("99999999999999999999999999999"))
	if cost(x, 1, 0).String() != "100000000000000000000000000000" {
		t.Fatal("wide total")
	}
	if string(wire(canonical([]byte("\"\\t<\u2028>\""), 1000))) != "\"\\t<\u2028>\"" {
		t.Fatal("canonical bytes")
	}
}

func TestBatchIsolation(t *testing.T) {
	for _, input := range []string{"-0", "{\"x\":1,\"x\":1}", "true", "1.0"} {
		req := obj{"id": input, "fn": "decode", "in": obj{"hex": fmt.Sprintf("%x", input)}, "v": 1}
		if response(wire(req))["error"] != "invalid" {
			t.Fatal(input)
		}
	}
}

func TestStoredOrder(t *testing.T) {
	data := []byte(`{"in":{"before":{"domains":{"native":{},"android":{}}}}}`)
	if !slices.Equal(storedOrder(data), []string{"native", "android"}) {
		t.Fatal("domain insertion order")
	}
}

func TestSignaturePrimitives(t *testing.T) {
	var padded [200]byte
	padded[0], padded[135] = 6, 128
	keccak(&padded)
	want := sha3.Sum256(nil)
	if !bytes.Equal(padded[:32], want[:]) {
		t.Fatal("permutation")
	}
	pub := unhex("e2f2ae0a6abc4e71a884a961c500515f58e30b6aa582dd8db6a65945e08d2d76")
	doubled := unhex("6a493210f7499cd17fecb510ae0cea23a110e8d5b901f8acadd3095c73a3b919")
	g, ok := decodePoint(pub)
	two, ok2 := decodePoint(doubled)
	if !ok || !ok2 || !g.plus(g).equal(two) || !g.times(orderL).equal(g.times(new(big.Int))) {
		t.Fatal("group arithmetic")
	}
	// Synthetic public key and point to check both message encodings.
	address := new(big.Int).SetBytes(append(append([]byte{42}, pub...), 0, 0))
	key := ""
	for address.Sign() > 0 {
		rem := new(big.Int)
		address.QuoRem(address, big.NewInt(58), rem)
		key = string("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"[rem.Int64()]) + key
	}
	for _, message := range []string{"hello", "<Bytes>hello</Bytes>"} {
		z := challenge(pub, doubled, []byte(message))
		z.Add(z, big.NewInt(2)).Mod(z, orderL)
		scalar := z.FillBytes(make([]byte, 32))
		slices.Reverse(scalar)
		scalar[31] |= 128
		signature := hex.EncodeToString(append(doubled, scalar...))
		if !verifySignature(key, "hello", signature) || verifySignature(key, "other", signature) {
			t.Fatal("signature verification")
		}
	}
}

func TestStoredReplay(t *testing.T) {
	hash := strings.Repeat("ab", 32)
	c := contest{compact: true, state: obj{"v": 1, "domains": obj{}, "previous": nil, "sequence": 0, "round": nil}, rules: obj{hash: params}, tests: map[pair]*evidenceTest{}, evidence: map[pair]obj{}}
	key := account + ":1"
	bundle := obj{"entry": key, "hotkey": account, "block": 1, "cutoff_round": 0, "rules": hash, "manifest": hash, "domains": "n", "state": "committed"}
	for round := int64(0); round < 7; round++ {
		before := maps.Clone(c.state)
		ev := list{}
		for _, v := range c.evidence {
			ev = append(ev, v)
		}
		before["evidence"] = ev
		saved := wire(before)
		if round == 3 {
			bundle["state"] = "admitted"
		}
		step := obj{"team": list{}, "registered": list{owner, account}, "start": obj{"native": hash}, "round": round, "rules": hash, "tasks": 6, "bundles": list{bundle}, "outcomes": obj{key: 70000}}
		c.transition(step)
		results, tasks := list{}, list{}
		for k, v := range c.jobs {
			row := maps.Clone(v)
			row["domain"] = k.domain
			row["entry"] = k.id
			row["round"] = k.round
			row["index"] = k.index
			if row["role"] == "challenger" {
				row["saving_ppm"] = 250000
			}
			results = append(results, row)
		}
		for range 6 {
			tasks = append(tasks, obj{"domain": "native", "old_tree_bytes": 500, "new_tree_bytes": 500})
		}
		step["results"] = results
		step["tasks"] = tasks
		step["cutoff_hashes"] = obj{"0": strings.Repeat("0", 64)}
		request := obj{"fn": "round", "v": 1, "id": "check", "in": obj{"facts": step, "before": parse(saved), "owner": owner, "version_key": 1, "block": 100, "rules": c.rules, "claims": obj{}}}
		got := response(wire(request))
		if !bytes.Equal(wire(got["out"]), wire(c.report(obj{}, owner, 100, 1))) {
			t.Fatalf("round %d failed stored replay", round)
		}
		if round == 3 {
			step["results"] = append(results, results[0])
			if response(wire(request))["error"] != "invalid" {
				t.Fatal("duplicate result")
			}
			step["results"] = results[:len(results)-1]
			if response(wire(request))["error"] != "invalid" {
				t.Fatal("missing result")
			}
		}
	}
}
