package main

import (
	"bytes"
	"cmp"
	"encoding/hex"
	"encoding/json"
	"fmt"

	"strings"
	"unicode/utf8"
)

func canonical(b []byte, limit int64) any {
	valid(int64(len(b)) <= limit && utf8.Valid(b))
	v := parse(b)
	checkValue(v)
	valid(bytes.Equal(wire(v), b))
	return v
}

func checkValue(v any) {
	switch x := v.(type) {
	case nil, string:
	case json.Number:
		valid(n(x) >= -9007199254740991 && n(x) <= 9007199254740991 && x.String() != "-0")
	case obj:
		for k, y := range x {
			for _, r := range k {
				valid(r < 128)
			}
			checkValue(y)
		}
	case list:
		for _, y := range x {
			checkValue(y)
		}
	default:
		valid(false)
	}
}

func tree(files list) string {
	items := obj{}
	for _, v := range files {
		f := a(v)
		path := s(f[0])
		check(len(path) <= 1024 && !strings.ContainsRune(path, 0), "T_FORMAT")
		for _, part := range strings.Split(path, "/") {
			check(part != "" && part != "." && part != "..", "T_FORMAT")
		}
		items[path] = f[1]
	}
	var buf bytes.Buffer
	for _, p := range keys(items) {
		data := unhex(items[p])
		fmt.Fprintf(&buf, "%s\x00%d\n", p, len(data))
		buf.Write(data)
	}
	return hex.EncodeToString(buf.Bytes())
}

func validate(v, shape any) {
	switch t := shape.(type) {
	case string:
		if strings.HasSuffix(t, "?") {
			if v == nil {
				return
			}
			t = strings.TrimSuffix(t, "?")
		}
		if r := o(schema["ranges"])[t]; r != nil {
			valid(n(v) >= n(a(r)[0]) && n(v) <= n(a(r)[1]))
		} else {
			valid(match(t, v))
		}
	case list:
		values := a(v)
		valid(len(t) == 1 || len(values) == len(t))
		for i, x := range values {
			validate(x, t[i%len(t)])
		}
	case obj:
		if len(t) == 1 {
			for key, y := range t {
				if key == "?" {
					if v != nil {
						validate(v, y)
					}
					return
				}
				if strings.HasPrefix(key, "<") {
					for k, x := range o(v) {
						validate(k, strings.Trim(key, "<>"))
						validate(x, y)
					}
					return
				}
			}
		}
		valid(len(o(v)) == len(t))
		for k, y := range t {
			x, ok := o(v)[k]
			valid(ok)
			validate(x, y)
		}
	}
}

func compare(x, y any) int {
	if str, ok := x.(string); ok {
		return cmp.Compare(str, s(y))
	}
	return cmp.Compare(n(x), n(y))
}

func byFields(x, y any, fields list) int {
	for _, k := range fields {
		var c int
		if key, ok := k.(string); ok {
			c = compare(o(x)[key], o(y)[key])
		} else {
			c = compare(a(x)[n(k)], a(y)[n(k)])
		}
		if c != 0 {
			return c
		}
	}
	return 0
}

func ordered(name string, v any) {
	if f := o(schema["order"])[name]; f != nil {
		xs := a(v)
		for i := 1; i < len(xs); i++ {
			valid(byFields(xs[i-1], xs[i], a(f)) < 0)
		}
	}
	switch x := v.(type) {
	case obj:
		orderedChildren(name, x)
	case list:
		for _, row := range x {
			if _, ok := row.(obj); ok {
				orderedChildren(name, o(row))
			}
		}
	}
}

func orderedChildren(name string, row obj) {
	for k, y := range row {
		if _, ok := o(schema["order"])[name+"."+k]; ok {
			ordered(name+"."+k, y)
		}
	}
}

func taskFiles(x obj) { valid(len(a(x["old_files"])) > 0 && len(a(x["new_files"])) > 0) }
func resultFields(row obj) {
	for _, k := range []string{"cost", "fuel_pack", "fuel_unpack", "output_sha256", "patch_bytes", "patch_sha256"} {
		valid((row[k] != nil) == (row["code"] == "ok"))
	}
}

func structure(name string, b []byte, limit int64) (v any) {
	defer func() {
		if recover() != nil {
			if code := o(schema["handed_in"])[name]; code != nil {
				panic(refusal(s(code)))
			}
			panic(refusal("invalid"))
		}
	}()
	v = canonical(b, limit)
	shape, ok := o(schema["files"])[name]
	valid(ok)
	validate(v, shape)
	ordered(name, v)
	switch name {
	case "job":
		r := o(v)
		size := 2
		if r["kind"] == "check" {
			size = 0
		}
		valid(len(a(r["inputs"])) == size && (r["expect"] != nil) == (r["kind"] == "unpack"))
	case "result":
		r := o(v)
		if r["code"] != "ok" {
			valid(r["compressed"] == nil && r["fuel"] == nil && r["output"] == nil)
		}
	case "results":
		for _, row := range a(v) {
			resultFields(o(row))
		}
	case "receipt":
		resultFields(o(o(v)["result"]))
		taskFiles(o(o(v)["task"]))
	case "score":
		resultFields(o(v))
	case "preferences":
		for _, row := range a(v) {
			valid((o(row)["origin"] == "remark") == (o(row)["signature"] == nil))
		}
	case "candidates":
		for _, row := range a(v) {
			taskFiles(o(row))
		}
	case "tasks":
		seen := map[[2]string]bool{}
		for _, row := range a(o(v)["tasks"]) {
			r := o(row)
			taskFiles(r)
			k := [2]string{s(r["domain"]), s(r["project"])}
			valid(!seen[k])
			seen[k] = true
		}
		for _, row := range a(o(v)["passed"]) {
			taskFiles(o(row))
		}
	}
	return
}

func licensed(licence, size any) {
	check(has(params["licences"], licence) && nz(size) > 0, "B_LICENCE")
}

func file(fn string, x obj) string {
	name, limit := "manifest", n(params["max_manifest_bytes"])
	var b []byte
	if fn == "file" {
		name, limit = s(x["name"]), n(x["limit"])
	}
	if fn == "admit" {
		b = wire(x["manifest"])
	} else {
		b = []byte(s(x["text"]))
	}
	v := structure(name, b, limit)
	if fn == "admit" {
		m := o(v)
		check(m["hotkey"] == account, "B_MANIFEST")
		files := o(m["files"])
		size := o(files["LICENSE"])["size"]
		licensed(m["licence"], size)
		check(n(size) <= limit, "F_SIZE")
		for _, k := range []string{"pack", "unpack"} {
			check(n(o(files[k+".wasm"])["size"]) <= n(params["max_"+k+"er_bytes"]), "B_SIZE")
		}
		for _, prior := range a(x["earlier"]) {
			old := o(prior)
			f := o(old["files"])
			same := func(k string) bool { return o(f[k])["sha256"] == o(files[k])["sha256"] }
			check(old["hotkey"] == account || !same("pack.wasm") || !same("unpack.wasm"), "B_KNOWN")
		}
	}
	return tagged(name, string(b))
}
