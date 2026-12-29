# Changelog

What people who mine, validate, stake or check have to know, newest first, in the form of [Keep a Changelog](https://keepachangelog.com/en/2.0.0/). Each version begins with who must act.

## Unreleased

**Who must act:** nobody. There is no release yet, and the README says what the subnet holds on chain.

### Added

- `python -m nomon.audit rounds/<network> ROUND` checks who was paid with code that shares nothing with the publisher: every recipient, both mechanisms and every unit on chain. It never passes amounts that the chain did not pay.
- The page *Records and weights* counts our own hostile miners by kind of attack: how often each tried, with which code it ended and what weight its keys got. `networks.toml` names the kind beside the key.
- Every published round gets a [page of its own](docs/rounds.md) with tasks, results, payments, hashes and the command that checks it. The page *Records and weights* names the round behind each number and says when it is stale.
- Guides for [miners](docs/mine/index.md), [stakers](docs/steer/index.md) and [validators](docs/validate/index.md), the [specification](docs/spec/index.md), a reference generated from the code, and a [wiki](docs/wiki/index.md). [Two pages](website/README.md) run the Go checker in the browser: one checks a round, the other calculates a reward.
- A page says what happens to an entry [when the fault is ours](docs/mine/rules.md#when-the-fault-is-ours); two cases are open. The way to appeal is a proposal.
- A draft of the [whitepaper](paper/nomon.pdf): the rules, proofs with a test for each, the measured numbers, and what is not proven. `python paper/build.py` makes it again from the files that it names. [Recompute a result](docs/validate/recompute.md) has the commands for people who check.
- Validators: a release stops after its last season, which `nomon status` announces two seasons before. An older database is upgraded when the engine opens it, and a copy stays beside it. [Versions](docs/versions.md) lists every number, the supported releases and the formats that can be read.
- Miners: an entry keeps the rules of its cutoff until it ends, also when the rules change. The [terms](docs/terms.md) have a version, and a manifest that names an unknown one is refused with `B_MANIFEST`.
- A change of the rules needs a [proposal](nmip/README.md). `uv run --locked python -m nmip.replay ROUNDS RULES.toml` shows who would have been paid differently on the stored rounds.
- Releases are signed files that one command installs, takes back and removes on Linux and macOS ([`docs/releases.md`](docs/releases.md)). No release is signed yet (`REL-02`, `REL-11`).
- The second validator upgrades only after a round with equal results on both. A release is watched for 48 hours, and a nightly job looks for a new program of the chain (`REL-05`, `REL-07`, `REL-09`).
- Validators and checkers: the adapters that record the sources and draw the tasks of a round are public (`nomon/sources/`), with the terms of each source (`sources/`), the publisher of weights and the replies that their tests use.
- Validators: metrics, alert rules, a dashboard and an example set-up, with the first action for each alert: [Monitor a validator](docs/monitoring.md).
- New code of one domain can be paused without a key, for 72 hours at most: `pauses.toml` and `nomon/pause.py`.
- A monitor that sees only public data judges the validator by blocks: `uv run --locked python -m nomon.monitor testnet`.
- Whole-model delta codec `nomon-patch` (`nomon/patch.py`, console entry point in `pyproject.toml`): packs and unpacks single files and sharded `.safetensors` folders in `NOMONPT1` format ([docs/formats.md](docs/formats.md), section 10) through `nomon-runner batch`, matches tensors across shard boundaries and `model.` prefixes, supports up to five extra `--old` versions, checks hostile headers, parent hashes and disk space before execution, and renames outputs atomically only after SHA-256 verification.
- Validators: `nomon engine` runs the rounds without a key. It writes what a person has to look at to `engine.json`, saves its last job when it is asked to stop, and runs only bundles from the list `reviewed.txt`. docs/engine.md, section 5.
- Validators: each engine writes the files that others need into one folder for a web server, and reads theirs from the `results` address in `networks.toml`. docs/formats.md, section 9.
- Validators: `nomon publisher` is the only process with the hotkey. It reads the engine's database, recomputes both weight vectors, sends them once per tempo and reads them back. `--dry-run` prints the plan without a key. docs/engine.md, section 7, has its states and files.
- Validators: `nomon correct` works out rounds again that we published wrongly and that `networks.toml` names. It shows what differs before it writes, and sends nothing. [When a correction fits](docs/validate/runbook.md#when-a-correction-fits).
- The public [quickstart](docs/quickstart.md) includes the runner, the weights codec and a sample. The [site build](website/README.md) produces an offline demo with a working decoder and a one-byte damage check.
- Run `uv run --locked python -m model` to check crash recovery, agreement and payment bounds. The [checked model](model/README.md) gives the scope and the shortest failing schedules for three planted faults.
- Published draft [terms of use, privacy notice, content-removal policy, and risk disclosures](docs/terms.md), marked as not yet reviewed by a lawyer.
- Owner settings files now include `deploy/settings/mainnet.toml`; `deploy/settings.py` validates schemas, falls back across endpoints with genesis checks, prints SCALE call hashes without a wallet, refuses `--apply` in CI, and verifies chain read-back. A read-only nightly workflow (`.github/workflows/settings-check.yml`) compares the committed file with testnet.
- Validators and checkers can compare a season's stake, domain inputs and proposed payouts with `uv run --locked python -m nomon.season`. The [study baseline](research/steering/season0-report.md) uses study measurements only. The report cannot change the rules.
- Miners keep earning on days with too few projects. After 60 calendar rounds without a new credited record, half of normal domain pay burns until the next credited record. The research replay compares a year of payouts and a season with individual defences turned off.

- `checker/build.sh` builds the independent Go implementation. Compare it with the exported examples, new histories and stored rounds using `uv run -m vectors.compare DIR ROUNDS checker/checker`.
- `uv run -m vectors.export DIR` writes the rules, formats, checker guide and test cases to a new folder.
- What the chain says about the subnet, in one file that a command reads again: `state.toml` and `deploy/state.py`. The pages take the NetUID, the state and the counts from it.
- Every claim with its proof, or "not yet" and a day: `claims.toml`. From it come the [judging guide](docs/judges.md) and the [list of what is not done or not proven](docs/open.md).
- `deploy/check.sh links` opens every address that the pages name.
- Where the subnet lives, with chain, number, owner and our keys: `networks.toml`.
- The exact bytes of everything that miners, stakers, validators and checkers exchange: [docs/formats.md](docs/formats.md) and `spec/formats.py`.
- How a commitment becomes an entry, and which entry starts: `spec/entries.py`.
- How updates become tasks, drawn by the hash of a block: `spec/tasks.py`.
- How a `.deb`, a tar, a wheel or an app becomes the tree that a task compares: `nomon/tree.py`, with every rule in [docs/formats.md](docs/formats.md), section 4.
- A closed list of reason codes, each with the one who carries it: `spec/codes.py`.
- Miners: a bundle needs a licence from `list.licences` in `rules.toml` and a `LICENSE` file with its text, or it is refused as `B_LICENCE`: `spec/entries.py`.
- How a bundle is fetched from the miner's host, and what makes a host or a file refused: `nomon/fetch.py`.
- Public bundle mirroring (`mirror`, `mirror_url`), persistent hourly concurrent fetch retries (`FetchQueue`) and task-source network self-checks (`network_ok`) in `nomon/fetch.py`, plus the `mirror` key in [docs/formats.md](docs/formats.md), section 9.
- What these rules answer to fixed inputs, for a second implementation: `vectors/`.
- Clock, limits and sources in `rules.toml`.
- One command for every check, `deploy/check.sh`. CI runs it for each change.
- `nomon submit <folder> <address> --network testnet --wallet <name>`: checks a bundle as a validator would, seals the claim for it until the tasks of its first rounds are known, and puts it on chain with the hotkey. It ends with 0, with 1 and a reason code when it is refused, or with 2 when it could not start. Until there is a release it runs from a checkout of this repository, as `uv run nomon submit`.
- Stakers can check how to sign a preference and which stake counts in [docs/formats.md](docs/formats.md), section 6. The validator saves finalized stake snapshots and applies preferences at the next season boundary.
- `nomon prefer <domain>=<ppm> ... --network testnet --wallet <name>`: shows the preference that a staker would sign. With `--out <file>` it signs with the coldkey of that wallet and writes the signed file. It sends nothing, and it ends like `nomon submit`.
- Cutoff 0 on testnet is block 8,734,300: `first_cutoff` in `networks.toml`. Every later cutoff follows 7,200 blocks after the one before.
- `nomon bench <old> <new>`: our start line for the domain, a record holder that you name with `--holder`, and zstd, xdelta3, bsdiff and HDiffPatch on two files of your own, with size, memory and time. It opens `.snap`, `.deb`, `.whl`, `.apk` and tars, and takes any other file as it is. It measures the content; the container is not rebuilt. It ends with 1 when a result is not exact, and with 2 when nothing ran.
- `nomon score <bundle> <old> <new>`: runs a codec on one update on your computer, with the runner, the limits and the cost of a round, and shows fuel, time and memory beside the size. `--json` prints one object (`score` in [docs/formats.md](docs/formats.md), section 8). On Linux it runs inside the OS jail of `nomon/jail.py` by default; outside Linux, or with `--without-jail`, it runs unjailed (and refuses code other than our start lines unless `--without-jail` is given). It ends with 0, with 1 and a reason code, or with 2 when it could not start.
- The clock of a job: a third of the speed at which our slower machine burns fuel, `min_fuel_per_second` in `rules.toml`, and the time for the compiler: `spec/limits.py`.
- The fuel of a job: a packer gets 792 billion and 1.82 billion for each MiB of old plus new tree, an unpacker 19.2 billion and 0.37 billion (`fuel_pack_fixed` and the three rows after it in `rules.toml`), unified as the larger of the native and AI weights start-line bounds.
- Linux OS jail around the runner: `nomon/jail.py` and `deploy/jail/` run each job in `bubblewrap` under a transient systemd scope (`1,408 MiB` whole-process memory, no swap, 1 process and up to 8 threads, dedicated subordinate user, no capabilities, `no-new-privileges`, read-only root and job, one writable output folder on disk, no `tmpfs`, no network, and a 40-call x86-64 / 39-call arm64 seccomp allowlist), run `nomon-runner probe` across 11 checks in the same jail before every start, and refuse when no jail is available unless `--without-jail` is given.
- Native software tasks from Debian, PyPI and GitHub releases: open task licences (`list.task_licences`, `list.task_exceptions` and `list.task_closed_words` in `rules.toml`), non-empty file lists and one task per project in `spec/formats.py`, package verification, fail-closed licence reading and earlier-content rules in `docs/engine.md` and `docs/decisions.md` (D170), and a two-machine reproduction on Darwin arm64 and Linux x86-64 in `research/native-sources/README.md`.
- Coverage-guided fuzzing of the hostile-input parsers: `tests/fuzz/`, `runner/examples/fuzz_wasm.rs` and `.github/workflows/fuzz.yml` fuzz commitments and claims, bundle manifests, bundle folders and package archives, and WebAssembly modules with committed seed corpora, cached nightly corpora and opt-in planted-crash checks (`docs/decisions.md`, D200; `research/fuzzing/README.md`).
- Validators can resume a round from the last committed step, keep fetched bundles private until review and list confirmation, and verify the signed round files. Use `nomon status --db FILE` for current status and `nomon status --db FILE --round N --json` for its timeline.
- [`kits/`](kits/README.md): the same small codec in Rust, C and Zig, to start your own from. `kits/score.sh rust` goes from a checkout to a local score (`CLI-06`).
- The daily check of subnet 127 and its single-model replay use `nomon-patch` with the pinned parent. They verify each file's SHA-256, the committed body hash and rejection of a damaged patch. P11 names the writer for each run because the original daily writer could produce a different size. These are independent checks of public submissions. Nobody at subnet 127 took part or was contacted.
- `nomon verify <round folder> --network <name>`: draws the tasks of a signed round again, runs every job again and compares scores, records and both weight plans, from the first round on. It prints time and memory beside every size, and `--json` prints one object. It ends with 0 only for `match`. A missing file, commitment or receipt ends with 1. With `--fetch <folder>` it downloads the source files that the archive lacks into your folder, as long as their hosts still have them. A Debian package that the archive has dropped comes from snapshot.debian.org. [docs/formats.md](docs/formats.md), section 5, lists what it reads.
- AI weights task adapters (`huggingface`, `sn127`) with `list`, `fetch`, `verify` and `normalise`, deterministic 8 MiB safetensors range sampling into `bf16`/`f16`/`f32` tree streams, whole-file `lfs.oid` SHA-256 marked `stated`, primary rate-limit and terms pages re-read on 2026-12-26, fail-closed subnet accepted-list verification, and a two-machine sample reproduction across Darwin arm64 and Linux x86-64 in `research/weights-sources/README.md` (`docs/engine.md`, `docs/decisions.md`, D110).
- Five-gate domain check (`research/domain-study/gates.py`) printing pass/fail and numbers from study data and recorded days, plus the reproducible start-line cost tables for native software (`research/wasm-cost/native/start_line.py`) and AI weights (`research/wasm-cost/weights/start_line.py`).
- Start-line builds for native software and weights now check both modules against their `MODULES.sha256` files. Their build receipts leave the version 1 rules and specification unchanged. The native memory study compares the 64 MiB LZMA dictionary with a stricter selection limit (D111 and D112).
- Android app tasks from F-Droid and the unpaid start-line codec for Android: the index and its difference files, read over HTTPS, suggested version with matching processor sets, curated SPDX licence checks and exact DEX 035 to 041 parsing, index mapping and Wasm fallback in `docs/engine.md` and `docs/decisions.md` (D130 to D132), and two-machine Wasm and DEX exactness measurements on Darwin arm64 and Linux x86-64 in `research/wasm-cost/android/README.md`.

### Changed

- The record book begins at `from_round` of the first validator in `networks.toml`. No validator counts before it, so every earlier round is void, also where the texts of a trial stand on chain.
- Credit for a gain fades with each round instead of each day. At one round a day this is the same.

### Removed

- The split by largest remainder. What rounding leaves over now belongs to the vacant share.
