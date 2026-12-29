# Experiments and failures

**Reader:** a researcher who wants to repeat or refute something. **Questions:** what was studied, on what data, can I repeat it, and what did not work? **Owner:** Nomon maintainers. **Source:** `research/studies.toml`. **Review:** 2027-01-17.

## Studies

A folder that is not public yet is named all the same.

<!-- begin studies -->
| Study | Question | Data and method | Result | Day | Can it be repeated? | Used in |
|---|---|---|---|---|---|---|
| `research/domain-study/` | How many domains, and how much for each? | 173 of 199 pairs of real versions measured, 13 kinds of data, 14 methods | Three domains. The shares are a choice that is hard to regret, not a measurement | 2026-12-23 | yes, with one command | [Domains and the question bank](../concepts/domains.md) |
| `research/record-rule/` | When is a new codec really better, and what do attacks bring? | Simulated seasons with the noise of real pairs | A betting test. At 3% shared noise none of 60,000 single codecs without a gain passed, and 1 of 2,000 seasons with 128 such entries had a false record in native software | 2026-12-26 | yes, a test repeats a part of it | [Noise and the record rule](../wiki/record-rule.md) |
| `research/reward-rules/` | When is a gain paid, who comes first, and what does a holder owe? | Simulated contests of miners who copy, wait and fail on purpose | Pay grows with the proof, the earlier entry goes first, the first failure ends a record | 2026-12-25 | yes, a test repeats a part of it | [Proposals and decisions](../proposals.md) |
| `research/weight-steps/` | Would other subnets save anything if they sent models as patches? | 17 pairs of public models of six subnets, one whole model checked against its hash on chain | A fine-tune shrinks to about 26% to 32%, a small training step to 1% to 4%, a large one not at all | 2026-12-24 | yes, with one command | [Other subnets](../subnets.md) |
| `research/weight-factors/` | How much would several mixed predictions and factors of low rank save? | Estimated bits for 38 tasks, with floating point and without a decoder | About 4% for mixing. Most of the rest came from three fine-tunes | 2026-12-24 | no: it was not finished | [AI weights](../wiki/weights.md) |
| `research/wasm-cost/` | What does a codec cost once it runs as a WebAssembly module? | The start lines as native programs and as modules, over the pairs of the domain study | The limits of fuel and memory in rules.toml | 2026-12-25 | only on such machines, or with that chain | [Sandbox](../spec/sandbox.md) |
| `research/runner/` | What may a stranger's module cost before it runs? | Modules built to burden the compiler, on two processors and two releases of the engine | A limit for the weight of a function. One such module had taken 104 seconds to compile | 2026-12-25 | only on such machines, or with that chain | [Sandbox](../spec/sandbox.md) |
| `research/jail/` | Which jail of the operating system fits around the runner? | bubblewrap and podman with real codecs and hostile modules on x86-64 and arm64 | bubblewrap in a scope of systemd, with a list of allowed system calls | 2026-12-26 | only on such machines, or with that chain | [Sandbox](../spec/sandbox.md) |
| `research/score/` | Does a miner at home get the score of a round? | Two real updates on three computers, and clean builds of the codecs | The same bytes and the same fuel everywhere | 2026-12-26 | only on such machines, or with that chain | [Test in the sandbox](../mine/test-locally.md) |
| `research/time-lock/` | Can an entry stay sealed for days and open on time? | Block times of 94 days, and seals on testnet | Open until its last seals have been read | 2026-12-25 | only on such machines, or with that chain | [Submission and commitment](../spec/submission.md) |
| `research/native-sources/` | Do two machines draw the same tasks from the same list? | Recorded lists of Debian, PyPI and GitHub with real blocks | The same tasks on macOS arm64 and Linux x86-64 | 2026-12-26 | only on such machines, or with that chain | [Question selection](../spec/question-selection.md) |
| `research/package-forms/` | Which odd forms of a package are safe to read? | Eight built archives and six readers, and a count over real packages | Readers disagree, so a form that they read differently is refused | 2026-12-25 | yes, a test repeats a part of it | [Domain: native software](../spec/domains/native.md) |
| `research/invented-projects/` | What do projects that somebody invents for the draw achieve? | 1,000 simulated terms for each number, age and source of such projects | Young projects won nothing. Five old publishers of models won almost always | 2026-12-25 | yes, a test repeats a part of it | [Attacks](../wiki/attacks.md) |
| `research/steering/` | How much could real holders of stake move? | Stake of the subnets of mainnet at one final block | In the median subnet one key holds more than half, so a cap is needed | 2026-12-23 | only on such machines, or with that chain | [Stake steering explained](../concepts/steering.md) |
| `research/money/` | Does our formula for the payout match the chain? | Ten epochs of a testnet subnet, replayed from recorded state | Every amount matched to the last unit | 2026-12-26 | yes, a test repeats a part of it | [Emission and rewards](../concepts/emission.md) |
| `research/mutants/` | Which rules of the package reader does no test hold? | Every statement removed once, and the tests run each time | Gaps found and closed for this one file. The rest of the code has not been done | 2026-12-26 | yes, with one command | [Domain: native software](../spec/domains/native.md) |
| `research/benchmarks/` | How do our start lines compare with public tools on known releases? | Two pairs of releases and 8 MiB of one model, each with five public tools | Ours is smallest for the model. HDiffPatch is smallest for snapd, and zstd for bootc, which is source code | 2026-12-27 | yes, with one command | [Other subnets](../subnets.md) |
| `research/nomon-patch/` | Does a whole model of 9 GB come back, and do several old versions help? | One model submitted to SN127 on two processors, and 20 submitted models with one or up to six old versions | The same patch on both processors, 24.76% of the model. Several old versions made the median patch 66% smaller | 2026-12-26 | yes, with one command | [Other subnets](../subnets.md) |
| `research/round/` | Do two validators judge a recorded day alike, and in time? | Three sealed entries and 24 updates of one recorded day on a disposable chain, then a replay on a second processor | The same files byte for byte, and results 306 blocks before the deadline. Two trials before it had failed on the clock | 2026-12-27 | only on such machines, or with that chain | [How a round works](../concepts/round.md) |
| `research/thin-line/` | Does one real update go the whole way, from the download to weights that the chain gives back? | One Debian package on testnet 772, with our own start codec and an empty book of records | Yes. Both vectors came back equal and burned everything. It proves no improvement, and only we have repeated it | 2026-12-27 | yes, with one command | [Recompute a result](../validate/recompute.md) |
| `research/weights-sources/` | Do two machines read the same tasks for AI weights? | Pieces of 8 MiB from public models of Hugging Face and SN127 | The same bytes on macOS arm64 and Linux x86-64 | 2026-12-25 | yes, with one command | [Question selection](../spec/question-selection.md) |
| `research/weights-supply/` | Has AI weights enough tasks for a round every day? | Every model of four recorded days fetched for three seeds, at up to four places | No. A day has 10 to 16 of the 24 tasks. Three days with four places have 30 to 32 | 2026-12-28 | yes, a test repeats a part of it | [AI weights](../wiki/weights.md) |
| `research/term-and-screening/` | How long may an entry run, and does screening after 6 tasks delay real gains? | 20,000 simulated histories in each cell with the noise of real pairs, and real tools as entries for the cost | Screening delays the median proof by at most one round and saves 42% to 70% of the tasks. Ten rounds prove a 5% gain but rarely a 3% one, so the term stays at 20 rounds | 2026-12-28 | yes, with one command | [Mining overview](../mine/index.md) |
| `research/two-jobs/` | How much slower is a job while a second one runs on the same server? | One job alone and the same job twice at once, three times in turn, with a pair of native software and an Android pair | 1.65 times. Two cores are not twice one core for a codec, so version 2 of the rules counts the load of a run in another way | 2026-12-28 | only on such machines, or with that chain | [Sandbox](../spec/sandbox.md) |
| `research/recursion/` | Does deep recursion end at the same depth on every processor? | Seven modules that call themselves, on arm64 and x86-64, with the runner of a round | No. One module ended after 21,836 calls on one processor and after 32,757 on the other. A count of the calls would make it equal, but costs one of our codecs about 10% of its time, so there is none | 2026-12-29 | only on such machines, or with that chain | [Sandbox](../spec/sandbox.md) |
| `research/size/` | Does a full round fit on small machines, and what do all public tools leave? | A round of 390 small jobs in parts, a file above 4 GiB, and nine public tools on five forms of an update | Two machines give the bytes of one. Two jobs at once on the two cores of our server take 1.60 times as long each, and more workers are not decided. On our own tree of files Zucchini, HDiffPatch and zstd beat our start line | 2026-12-29 | only on such machines, or with that chain | [Tools and reading](../wiki/tools.md) |
| `research/fuzzing/` | Can bytes from a stranger crash the programs that read them before the jail? | Coverage-guided fuzzing of four parsers, each tried first with a planted crash | Every planted crash is found, and no other is known. The 24 hours on the present fuzzer are still to run | 2026-12-28 | yes, a test repeats a part of it | [Sandbox](../spec/sandbox.md) |
<!-- end studies -->

## Ideas that failed

<!-- begin failures -->
| Idea | What happened | What we do instead | Study |
|---|---|---|---|
| Two percent better for three rounds in a row wins | A codec without any gain took the record in 10.8% of the simulated seasons for native software, and in 69.2% when tasks shared 30% of their noise | The betting test | `research/record-rule/` |
| Leave out a task that failed through no fault of the miner | A codec without a gain that fails on purpose whenever it would lose took the record every time | Run it again. If it still fails, it counts against the challenger | `research/record-rule/` |
| Open code from the first day | A follower who read the code and added 2% passed first in 83% of the runs, one round later | Three sealed rounds, and the earlier entry goes first | `research/record-rule/` |
| More and larger bets find small gains faster | At 30% shared noise they let three to five times as many codecs without a gain through in two domains | Two bets, 1 and 2 | `research/record-rule/` |
| When a record fails, start again from the codec before | An author who let a weaker codec of their own win in between was paid 2.1 to 2.2 times | What was paid once is credited to nobody again | `research/record-rule/` |
| Mix four predictions with a fixed distribution for AI weights | The estimate was larger than the start line: 112.4% of the bytes of all changed tasks | A distribution that is learned on the way | `research/weight-factors/` |
| Pay for tables, source code and packages of scripts as well | General tools already leave 0.4% to 3% of the download of most of them, and nothing special beats them | Three domains | `research/domain-study/` |
| Our engine for programs also serves Android apps | It lost to HDiffPatch there | A domain and a start line of their own | `research/domain-study/` |
<!-- end failures -->

## Data that we turned down

The domain study (`research/domain-study/README.md`, part "Turned down") lists the kinds of data that are not paid for, each with its reason.

## Planned

Some experiments need real rounds. Their questions are public before their results: [open and unproven](../open.md) has the dates.
