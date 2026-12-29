# How a round works

**Reader:** miner or validator. **Questions:** when must I commit, what happens after the cutoff, and when does credit count? **Owner:** Nomon maintainers. **Source:** `rules.toml`, `spec/entries.py`, `spec/tasks.py`. **Review:** 2027-01-17.

A round tests programs committed before its tasks exist. Time is measured in blocks, and every offset below is generated from [`rules.toml`](../../rules.toml) and [`networks.toml`](../../networks.toml).

## Three parts

1. **What you submit:** a bundle of four plain files (`manifest.json`, `LICENSE`, `pack.wasm`, `unpack.wasm`) served over HTTPS after its sealed claim opens. Your hotkey commits a time-locked claim on chain before a cutoff block.
2. **Where it runs:** validators download the bundle with strict size, address, and hash checks (`nomon/fetch.py`) and execute both Wasm modules inside `nomon-runner` with a fixed fuel table and OS jail on Linux (`docs/engine.md`, section 3).
3. **What is scored:** each task is a pair of versions drawn from a later finalized block hash. The unpacker must restore the new tree byte for byte. Cost equals patch bytes plus a fixed share of the compressed unpacker size.

## Timeline

<!-- begin timeline -->
| Offset (blocks) | Time | Event |
|---|---|---|
| 0 | 0 h | Cutoff: commitments in blocks before this one belong to this round |
| 0 to 1,800 | 0 to 6 h | Entries committed three rounds earlier open; bundles are fetched privately |
| 0 to 6,900 | 0 to 23 h | Collection: upstream releases arrive and recorders note first-seen times |
| 6,900 | 23 h | Candidate and bundle lists close |
| 7,100 | 23.7 h | Latest block for list hashes on chain; later voids the round |
| 7,200 | 24 h | Finalized block hash orders the candidate list |
| 7,500 | 25 h | Task selection is fixed and scoring runs start |
| 10,800 | 36 h | Registered hotkeys read for the weight plan; target for publication |
| 13,500 | 45 h | Latest block to exchange results, update evidence and publish the round |

Duration parameters from `rules.toml` (at 12 s/block): `sealed_rounds` = 3, `season_rounds` = 3 on testnet (30 default), `term_rounds` = 20, `growth_rounds` = 20, `wait_rounds` = 3, `reveal_reserve_blocks` = 600.
<!-- end timeline -->

Collection for round `n + 1` overlaps with scoring of round `n`. Under the 7,200-block schedule, results arrive 24 to 36 hours after cutoff (or longer if the run approaches the 20-hour budget).

## From commitment to payment

1. Before cutoff `n`, your hotkey places a sealed commitment on chain (`spec/entries.py`). Nobody, including the maintainers, can read the bundle address before the seal opens.
2. After `sealed_rounds` intervals, those tasks are already drawn. The entry opens between offset `0` and `open_blocks` of round `n + sealed_rounds`, and validators fetch the four files.
3. The entry is scored on the tasks from its sealed rounds plus each subsequent round while it stays in the contest.
4. Once its betting evidence crosses the threshold in `spec/records.py`, the entry takes the record and starts earning decaying credit (`spec/rewards.py`).
5. On-chain weight publication converts domain shares into mechanism vectors (`docs/formats.md`, section 6).

No real entry has completed this full path end to end yet; see [the open list](../open.md) for status.

## Void rounds and insufficient domains

- **Void round:** if the candidate and bundle list hashes are not on chain by `list_deadline_block`, or if no validator counts in that round yet (`from_round` in `networks.toml`), the round is void (`I_LIST`). Nobody earns a record from a void round.
- **Insufficient domain:** if a domain cannot gather enough eligible projects after passing over missing, oversized, or broken packages, that domain is marked insufficient (`T_FEW`) and waits for the next round.

## Why each span exists

- `sealed_rounds`: keeps a newly committed program private until its first tasks are already fixed, limiting copying and task peeking.
- `open_blocks`: gives a bounded window to open claims and serve bundles without letting miners selectively withhold bad entries.
- `list_block` to `list_deadline_block`: freezes inputs before the draw block hash exists so validators evaluate identical candidates.
- `term_rounds` and `wait_rounds`: bound how long an unproven entry runs and how long a new winner waits for an earlier rival that was already open.
- `growth_rounds`: lets a new record keep growing its proven gain against the previous holder after taking the record.
