# Reproducing the paper tables

Run `uv run --locked python research/paper_numbers.py all` at the repository root.
Replace `all` with a table name below. Add `--json` for sorted keys, decimal fractions
and an `open` list. A null means unavailable. A study, a simulation and a projection
do not count as a result of operating the subnet.

- **E1** gives every recorded size. Gain uses the geometric mean of the smaller of
  the special and general patch divided by the general patch. The ratio column uses
  total bytes. The table of fixed programs takes one program for all pairs of a row
  and still the best general tool of each pair, so losses count in full. Its start
  lines are the modules in `codecs/start/`, once with the part of the unpacker that
  a round adds. The weight search draws whole pairs with seed 1. The noise file
  here joins the earlier Debian and wheel measurements to HDiffPatch by new file
  hash. Each array holds project, round and three patch sizes (HDiffPatch, bsdiff,
  xdelta3). Correlation uses groups of at least two. Negative estimates stay visible.
- **E2** includes the plan's public tools and the record experiments X1 to X4 and
  X15. The plan's **E4** power grid is here too. The E4 command covers steering.
  The grid uses the current first-test goal, screening and seal on a fixed holder.
  The independent entries share noise across tasks within each round of an entry.
  A genuine entry must pass before every null. Under zero gain any pass counts.
  The interval is one-sided from zero to the exact 95% upper endpoint. The stress
  case uses 30% shared noise. The floating-point simulation cannot prove a bound
  when the conditional-mean assumption fails. The anchor panels compare attacks
  with honest pay. The selected gate is b-gate. Ratios above one remain visible.
- **E4** uses nearest ranks. Hotkeys include delegated stake. Coldkeys exclude
  the owner. The pivot moves a split preference to Android. A claim step and
  the resulting change in total allocation are different quantities.
- **E7** separates X5 calls, successful decodes, X7 jobs, vectors and X11 pairs.
  The machines are macOS arm64, Ubuntu 24.04 arm64 and Debian 13 x86-64 with
  AVX-512. X11 weights retained counts and costs but no individual output hashes.
- **E9** uses the scenarios and prices of [the cost calculation](../../docs/jury.md).
  X11 times for weights are minima. X7 uses wall time with the earlier codec.
  Input size is distinct from bytes downloaded. Paid rates estimate a cost.
- **X14** recomputes each payout from the recorded inputs and compares it with
  the observed state. A matching comparison on another subnet cannot prove ours.
- **bars** counts complete zstd frames, in decimal MB, without the old experiment's
  common transport allowance. Both transforms retain the header and split bytes
  per tensor. BitX here means XOR and a byte shuffle. Ordered differences also
  use ZigZag. Decoding must restore the entire file.

## Rerunning measurements

Use a fresh checkout for the following commands. Some replace result files.
The offline driver checks the SHA-256 of the canonical rows against
`figures.json`. Review changed rows and raw sources before replacing any digest.

```sh
uv run --locked --group study python research/domain-study/run.py --cache study-cache
uv run --locked --group study python research/domain-study/bars.py study-cache
for study in noise power bets first_test sealed anchor anchor_gate; do
    uv run --locked --group study python "research/record-rule/$study.py"
done
uv run --locked --group study python research/reward-rules/x2.py 20261231
for study in x1 x3 x4; do
    uv run --locked --group study python "research/reward-rules/$study.py"
done
uv run --locked pytest -q tests/test_steering_attacks.py tests/test_vectors.py
uv run --locked python deploy/costs.py --json
```

The seeded X2 command repeats the confirmation. Keep the earlier `x2.json`
as recorded. Its honest panel used 500 draws despite the file's general
count of 2,000. The current script uses 2,000 for that panel too.

The complete size study needs the reference compiler of `study.toml` and
network access. Use `--cross-platform` for a separate run elsewhere. The bars
measurement needs zstd 1.6.0. The earlier experiments record the rules hash
of their day. A changed hash alone says nothing about which parameters changed.

## Open observations

Put audited copies under `rounds/testnet/<round>/` as in [round files](../../docs/formats.md).
The driver checks the hashes of results and measurements against each supplied
round. It does not authenticate the publisher. The E3 input is a JSON object
by domain with the paired relative savings array `saving` and measured
within-round variance fraction `shared`. Use at least seven rounds per domain.
Keep the testnet rerun separate from the original power grid.

| Table | Missing observation and prerequisite | Command |
|---|---|---|
| E1 | Patch bytes by codec on newly published tasks | `uv run --locked python research/paper_numbers.py E1` |
| E2 | False passes, power and conditional delay for all grid cells on E3 testnet noise | `uv run --locked --group study python research/record-rule/power.py rounds/testnet/noise.json` |
| E4 | Two changes from stake to actual weights with the corresponding finalized blocks | `uv run --locked python -m nomon.season stakes.json season-input.json season-report` |
| E7 | Published validator result hashes by round for independent comparison | `uv run --locked python research/paper_numbers.py E7` |
| E7 | Matching hashes and fuel for 1,000 successful decodes per target on the same unpack jobs | `uv run --locked python research/runner/fuel.py same mac.csv arm.csv x86.csv` |
| E9 | Five entries per domain, measured time, memory and fuel | `uv run --locked python research/paper_numbers.py E9` |
| E9 | Twenty entries per domain, measured time, memory and fuel | `uv run --locked python research/paper_numbers.py E9` |
| E9 | 128 entries per domain, measured time, memory and fuel | `uv run --locked python research/paper_numbers.py E9` |
| E9 | Validator and miner CPU, network bytes, disk and actual USD at each size, from operators' per-round logs and invoices | `uv run --locked python research/paper_numbers.py E9` |
| X14 | Ten consecutive epochs of our subnet after the owner starts emission | `uv run --locked python -m research.money.read --netuid "$(uv run --locked python -c 'import tomllib; print(tomllib.load(open("networks.toml","rb"))["testnet"]["netuid"])')" --from 8734300 --epochs 10 --out epochs.json` |

For E7 run `uv run --locked python research/runner/fuel.py run unpack-jobs nomon-runner 1000 > mac.csv`
on each target with the same unpack job directory and its own file name.
For E9 put the operator records in `accounting.json` in each round folder,
a list with role, entries, domain, cpu_ms, download_bytes, disk_bytes and usd.
These are separate from validator consensus and must be verified against bills.

## Coverage of public tools

The study settings and version pins are in `measure.py` and `tools.py` under
`research/domain-study`. An empty cell means the historical panel did not run
that combination. Only the recorded engine timings survive beside the sizes.
The wider comparison with peak memory, time and matched settings still needs
the scale experiment. The study has no comparable full-panel cmx, wdelta,
debdelta, Zucchini, presage or BitX runs. The home-page pair alone cannot
fill those cells or establish that any omitted tool is inapplicable.
