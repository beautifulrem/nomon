# Download results and data

**Reader:** someone who works with our data. **Questions:** which data can I get, in which form, and what may I do with it? **Owner:** Nomon maintainers. **Source:** `spec/formats.py`, `research/`. **Review:** 2027-01-17.

There is no server to ask and no key to get. Everything is a file with a hash.

| What | Where | Form |
|---|---|---|
| Rules and numbers | [`rules.toml`](../../rules.toml) | TOML |
| Reason codes, types | [`spec/`](../../spec) | Python |
| Answers of the rules | [`vectors/`](../../vectors) | JSON lines |
| Rounds | [round folders](../rounds.md) | JSON, [keys](../reference/schemas.md) |
| A trial with one update, with its signatures | `research/thin-line/round-1/` | JSON, the same keys |
| 199 real updates with sizes for each method | `research/domain-study/results/` | CSV and JSON lines |
| Payout of ten recorded epochs | `research/money/` | JSON |
| State of the chain, last reading | [`state.toml`](../../state.toml) | TOML |

## An example

How many published answers does each rule have? This reads the vectors from a checkout:

<!-- run -->
```sh
uv run --locked python - <<'EOF'
import json, pathlib
for file in sorted(pathlib.Path("vectors").glob("steer*.jsonl")):
    cases = [json.loads(line) for line in file.read_text().splitlines()]
    print(file.stem, len(cases), "cases, first:", cases[0]["id"])
EOF
```

What did a codec need? This reads the trial, which had one task:

<!-- run -->
```sh
uv run --locked python - <<'EOF'
import json, pathlib
folder = pathlib.Path("research/thin-line/round-1")
tasks = json.loads((folder / "tasks.json").read_text())["tasks"]
for row in json.loads((folder / "results.json").read_text()):
    print(row["entry"], tasks[row["index"]]["project"], row["code"], row["cost"], "bytes")
EOF
```

```text
start:native debian:mp3diags ok 45118 bytes
```

## Limits

One round is one page of the data: nobody can ask for all rounds at once, because nothing of ours answers requests. Each folder names the hash of the round before it, so a reader goes back as far as needed and no further.

| Reader | Largest file | What happens to a larger one |
|---|---|---|
| `spec/formats.py`, for every file of a round | `max_round_file_bytes` in the [parameters](../reference/parameters.md) | refused before it is parsed |
| `nomon/fetch.py`, over the network | the limit that its caller gives | the connection ends at the limit |
| [Check a round](../../website/src/check-round.html) in the browser | `max_round_file_bytes` | refused, and the page names the file |

If a server with a query interface comes later, these limits hold for it too. It has none today.

## Licence

Our data are under the [Apache License 2.0](../../LICENSE), like the code. The updates themselves belong to their projects. We publish their address and hash, not the files, unless their licence allows it. If you want a project of yours left out, [tell us](../support.md).
