# Test in the sandbox

**Reader:** a miner with a bundle. **Questions:** what would a validator say about my codec, and does my computer give the same answer? **Owner:** Nomon maintainers. **Source:** `nomon/score.py`, `research/score/`. **Review:** 2027-01-17.

`nomon score` runs a bundle with the runner, the limits and the cost formula of a round. It needs no wallet and no network.

## Score one update

Do steps 1 to 3 of the [quickstart](../quickstart.md) once: they build the runner, which every score needs. Then, with your own files:

<!-- test: tests/test_first_texts.py::test_s3_quickstart_commands_run -->
```sh
uv run --locked nomon score codecs/target/bundle/mine old.deb new.deb
```

Each side may be a `.deb`, a wheel, an app, a tar, or any single file. For AI weights name each file after its type, `old/bf16` and `new/bf16`: the numbers of a tensor as they stand in a safetensors file, low byte first. On macOS add `--without-jail`, and only for code that you have read.

## Read the answer

| Line | Meaning |
|---|---|
| `cost` | The bytes that count: patch plus the share of the unpacker |
| `trees` | Size of both sides once they are unpacked |
| `pack`, `unpack` | Time, memory and fuel. Only fuel and memory have limits that you can hit |
| `result` | Hash of the restored tree. If it is wrong you get `X_HASH` and no cost |
| `jail` | Whether the jail of the operating system was on |

A refusal has the same [code](../reference/errors.md) as in a round.

## Will a validator get the same?

Output, cost and fuel are the same on macOS arm64, Linux arm64 and Linux x86-64: two real updates on three computers (`research/score/`). Time is not, and it does not count.

## Before you enter

- Score at least 20 updates that you did not tune on. One lucky file says nothing.
- Compare with the start line on the same updates, not with a general tool. Make its bundle like yours, from `codecs/start/weights` or `codecs/start/native`, with `--dirty`.
- Look at the largest fuel and memory, not at the average.
- Try the odd cases: an empty file, two equal sides, a file that is new.
- Flip bytes of a patch. The unpacker has to end, whatever it reads.

The updates of a round are published after your entry is fixed. So old updates tell you how good you are, never what you will be asked.
