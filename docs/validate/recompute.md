# Recompute a result

**Reader:** checks our numbers and does not trust us. **Questions:** what can I compute again now, how do I check a whole round, and what happens to my answer? **Owner:** Nomon maintainers. **Source:** `vectors/`, `checker/`, `paper/build.py`, `research/thin-line/`. **Review:** 2027-01-10.

You need Git, [uv](https://docs.astral.sh/uv/) and [mise](https://mise.jdx.dev/). You need no wallet, no key and none of our servers.

<!-- not run: a clone of the repository inside itself. The next block runs in one -->
```sh
git clone https://github.com/beautifulrem/nomon && cd nomon
mise trust && mise install go typst
```

## What you can check now

<!-- run: network -->
```sh
# 1. The rules give the published answers.
uv run --locked vectors/make.py && git diff --exit-code vectors
# 2. A second program, written in Go, gives the same answers, also for a chain of example rounds.
mise exec -- uv run --locked pytest -q tests/test_checker.py
# 3. The numbers and the PDF of the whitepaper come from the files that it names.
mise exec -- uv run --locked python paper/build.py && git diff --exit-code paper
```

Each command ends with exit code 0 if everything is equal. The first and the third print the lines that differ and end with 1. The second names the case that differs. If you see a difference, open an issue with the output and your machine. To score one recorded update on your own machine, follow the [quickstart](../quickstart.md).

These commands show that our code and our numbers agree with each other. They do not show that the score of a miner was right. The last section of this page does.

## One real update, from the download to the chain

<!-- begin trial -->
Round 1 on testnet had one task: mp3diags from 1.5.01-2+b6 to 1.5.01-2+b7, a package of Debian. Our own codec needed 45,118 bytes for it. All weight was burned, as the chain says in blocks 8,752,886 and 8,752,917.
<!-- end trial -->

The files of this trial stand in `research/thin-line/round-1/`, with the signatures of the validator. These commands need a Rust toolchain ([rustup](https://rustup.rs)), a C compiler and `make`:

<!-- run: network -->
```sh
(cd runner && cargo build --release --locked)
uv run --locked research/thin-line/recompute.py "$TMPDIR/round-1"
uv run --locked research/thin-line/read_weights.py
```

The second command builds our codec from its source, takes the two packages from `snapshot.debian.org` by their hash, makes the patch again and applies it. It compares the patch, the fuel, the restored files, the cost and both weight vectors with the signed files. The third asks each public endpoint for the weights at two blocks. Exit code 0 means equal, 1 means that something differs, and 75 that no endpoint answered.

What the trial is not: it proves no improvement, and no miner took part. The draw and the licence check of the update that was passed over are not repeated, only held to signed hashes. Nobody outside the team has done these steps yet.

## Check a whole round

You run every codec of a round again on your own computer. We ask you for three things only: the output, your machine and the places where you got stuck.

You need Linux or macOS, Git, uv and [rustup](https://rustup.rs/). On Linux run `sudo deploy/jail/setup.sh` once after the clone; [the quickstart](../quickstart.md) says what it changes. From us you get the archive `rounds.tar`, its SHA-256, a commit, a network and the number of a round. Put these in the first line.

<!-- not run: it needs the archive that we send -->
```sh
COMMIT=<commit> NETWORK=<network> ROUND=<number>
git clone https://github.com/beautifulrem/nomon && cd nomon && git checkout "$COMMIT"
cargo build --release --locked --manifest-path runner/Cargo.toml
uv sync --locked
shasum -a 256 ~/Downloads/rounds.tar
mkdir rounds && tar -xf ~/Downloads/rounds.tar -C rounds
uv run --locked nomon verify "rounds/$NETWORK/$ROUND" --network "$NETWORK" --fetch updates > output.txt 2>&1; echo "exit code $?" >> output.txt
```

With `--fetch` the last line downloads the software updates of the round into `updates`, from the projects that publish them, because we may not hand them on. If the answer names a proxy on your computer, the [byte formats](../formats.md), section 5, say what to switch off. On macOS there is no jail for the codecs of strangers, so the last line refuses with `not checked`. Add `--without-jail` to it only if the runner alone is enough for you.

### What the answer means

| First line of `output.txt` | Exit code | Meaning |
|---|---:|---|
| `round <number> match <hash>` | 0 | Your computer got the same tasks, the same bytes, the same costs and the same planned weights. One line for each run follows |
| `mismatch`, then a reason | 1 | Something differs. This is the most useful answer that you can send |
| `not checked`, then a reason | 1 | A file, the runner, the jail or the chain could not be had. Nothing is shown to be right or wrong |
| `nomon verify itself failed` | 3 | A fault of our program. It says nothing about the round |

**See it fail.** Run `printf ' ' >> "rounds/$NETWORK/$ROUND/results.json"` and the last command again. The answer has to be `mismatch`, with the name of that file. Unpack the archive again afterwards.

**How long.** On 2026-12-27 we checked a recorded round of a local chain on an arm64 Mac: 24 updates and 42 runs. The build took 105 seconds and the check 42, with the software updates already on the disk. They are 52 files of 16 MB. The check starts at the first round, so a later round takes longer.

**What it does not show.** For a local chain the blocks come from the archive, and the first line says `commitments from archive`. Time and memory are those that the validator measured. If the word of a validator is all there is for some point, the answer is `not checked` and names it.

### Send us this

1. `output.txt`, unchanged, whatever it says.
2. The output of `uname -sm` and `git rev-parse HEAD`, and how many minutes you spent.
3. Each place where you stopped, guessed or needed help, also if you solved it yourself.

Answer the person who asked you, or [open an issue](https://github.com/beautifulrem/nomon/issues/new/choose).

### What we publish

Every answer goes into this table, also a mismatch, with the output word for word. Each stop becomes a row with what we changed. We never write your name. An issue shows the account that opened it.

| Check | Date | Round and commit | Machine | Answer | Minutes | Stops, and what we changed |
|---|---|---|---|---|---|---|
| 1 | pending | | | | | |
| 2 | pending | | | | | |
| 3 | pending | | | | | |

**Result:** 0 of 3 checks by somebody outside the team.
