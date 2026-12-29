# Time lock: what is measured so far (X12)

State of 2026-12-28. All seals of X12 have ended, and the time lock is chosen (last table). The owner's entry for round 0 has opened too. All times are UTC.

## How far ahead a block can be guessed

A miner turns a block number into a moment: now plus 12 seconds for each block. `block_times.py` read the clock of every 300th block of testnet over 94 days, from block 8,053,500 on 2026-09-21 to block 8,730,300 on 12-24 (`block_times_testnet.csv`).

| Guess | Guesses | Half of them late by at most | 95% | 99% | The latest |
|---|---:|---:|---:|---:|---:|
| 1 day ahead | 2,233 | 0.0 minutes | 0.4 | 22.4 | 28.4 |
| 4 days ahead | 2,161 | 0.0 minutes | 3.2 | 31.0 | 31.2 |

No block came early. The largest slip one day ahead is 28.4 minutes; the reserve between cutoff and opening, `reveal_reserve_blocks`, is 600 blocks or 120 minutes.

## Seals

From `seals.jsonl`, the raw rows of the run of X12, and from `rehearse.py` in this folder, which seals a claim with the function behind `nomon submit` for about 20 minutes and opens it with the chain reader (`rehearsal.json` is its last run, rehearsal 4). A day is named where it is not 12-24.

| Seal | Sealed in block | Moment of its drand round | Opened |
|---|---:|---|---|
| X12, 1 hour | 8,730,716 | 12:46:24 | by the chain in block 8,731,015, 24 s after the moment |
| X12, 2 hours | 8,731,773 | 17:17:36 | by a relay of drand 1 s after the moment; by the chain in block 8,732,371, 24 s after |
| X12, 4 hours | 8,732,373 | 21:17:39 | by a relay of drand 15 s after the moment; by the chain in block 8,733,572, 33 s after |
| X12, 8 hours | 8,733,574 | 12-25 05:17:48 | by a relay of drand 13 s after the moment; by the chain in block 8,735,972, 24 s after |
| X12, 16 hours | 8,735,975 | 12-25 21:18:03 | by a relay of drand 0.3 s after the moment; by the chain in block 8,740,774, 33 s after |
| X12, 72 hours, overwritten in block 8,737,919 on 12-25 | 8,730,716 | 12-27 11:46:12 | by our reader 23 s after the moment, from the bytes that it had kept, with the signature from the chain. The chain does not open an overwritten seal |
| Rehearsal 1 | 8,732,168 | 16:56:00 | by a relay 2 s after the moment; by the chain in block 8,732,263, 24 s after |
| Rehearsal 2 | 8,732,375 | 17:37:24 | by a relay within 13 s; by the chain in block 8,732,470, 24 s after |
| Rehearsal 3 | 8,732,519 | 18:06:24 | read 14 s after the moment, when the chain had the signature too; by the chain in block 8,732,615, 24 s after |
| Rehearsal 4 | 8,734,895 | 12-25 02:01:36 | by a relay 10 s after the moment, when the chain did not have the signature yet; by the chain in block 8,734,991, 24 s after |
| The owner's entry for round 0 | 8,730,804 | 12-28 01:43:48 | by `round0.py` at 01:45:04, from the bytes stored at the cutoff: right |

- **The block that the miner guessed** came 0.0 seconds late for all six seals of X12.
- **The chain opens a seal itself**, two blocks after the block of the moment each time, and keeps the text under `RevealedCommitments`. It then removes the field from the commitment. A reader therefore takes the sealed bytes at the cutoff, as `Chain.entries` does, and not when the seal opens.
- **The signature does not depend on a relay of drand.** The chain keeps the signatures of 7.5 days (rounds 34,893,005 to 35,109,004 at block 8,732,180). In the first two rehearsals a relay had it before the chain, 2 seconds after the moment in the first one, where the chain opened the seal 24 seconds after. In the third the chain had it when the reader asked, 14 seconds after the moment. In the fourth a relay had it again before the chain. For the 4-hour seal of X12 the reading that began 15 seconds before the moment ended with a connection error 13 seconds after it, and the next one had the signature 2 seconds later.
- **The reader of X12 was away** from 11:48 to 15:18, so its own reading of the 1-hour seal came 9,103 seconds late. That is the length of the interruption and not a property of the lock.
- **Size.** The longest claim that the format allows, 422 bytes, is 666 bytes when sealed. The claim of the rehearsal, 150 bytes, is 394. A hotkey may write 3,100 bytes in 360 blocks.
- **Steps for the miner.** One command and one signature of the hotkey, without a fee. Nothing is left to do when the seal opens.

## Is a seal shut before its time?

The early readings of X12 ask a relay of drand and note a connection error. That line does not show why no signature came. Asked on 12-24 at 16:58 from the same computer, the library gave the signature of a round that was 10 seconds old within 1.2 seconds, and for a round 10 minutes ahead the same connection error after 27 seconds: it is its answer to every round of the future here.

A second check needs no relay. At the finalized block 8,732,180 (hash `debcd398418bcb9bdbfa7ae3a302000d71012b852d1d647f46d1935dbf866964`) four seals stood on our subnet: the 2-hour and the 72-hour seal of X12, rehearsal 1, and the owner's entry. The chain had no signature for the round of any of them, and none opened with the newest signature that the chain had, which was the right one for its own round. On 12-25 at 02:15 the chain had none either for the three seals in the list of round 0.

A third check covers all six seals of X12. `judge.py` asks for the signature of each at the blocks around its moment, from old states of the chain:

| Seal | Last block without the signature | First block with it | Clock of that block after the moment |
|---|---:|---:|---:|
| 1 hour | 8,731,013 | 8,731,014 | 12 s |
| 2 hours | 8,732,369 | 8,732,370 | 12 s |
| 4 hours | 8,733,570 | 8,733,571 | 21 s |
| 8 hours | 8,735,970 | 8,735,971 | 12 s |
| 16 hours | 8,740,772 | 8,740,773 | 21 s |
| 72 hours | 8,752,312 | 8,752,313 | 12 s |

The try that the rows call "just before" began before the moment and ended after it for four of the five seals that have one. For the 2-hour seal it opened the seal, 1.2 s after the moment. That is no early reading.

## Round 0

The cutoff of round 0 is block 8,734,300 (`first_cutoff` in `networks.toml`), with the time 12-24 23:43:48 in it. `round0.py store` read the list there as a validator reads it, and `round0.json` is what it wrote: the block with its hash `82b933632d3097a98b4a62ef2faff35b810a1038d5ea40e5194d215812146b2f`, and the four commitments that stood in the block before it.

| Hotkey | Block | Holds |
|---|---:|---|
| `5CmAmK1H…` | 8,730,716 | the 72-hour seal of X12 |
| `5FEcjV2a…` | 8,733,574 | the 8-hour seal of X12 |
| `5GpkdRLs…`, our validator | 8,732,637 | the three texts of rehearsal 3, which are no entry |
| `5HVzgSQb…`, the owner | 8,730,804 | the entry for round 0, sealed until 12-28 01:43:48 |

- **Stored twice, the same bytes.** On 12-25 at 01:45 and again at 02:14 the command wrote the same file.
- **`round0.py open` reads the list once more at the stored hash**, as a second validator would, and got the same list at 02:15. It then prints what each seal opens to. None was due then.
- **Opened on 12-28 at 01:45:04.** `round0.py open` read the list again at the stored hash and got the same four commitments. The owner's entry opened to a claim for AI weights, and its manifest hash `a62d9c92…` is that of the bundle of our start line, which was sealed on 12-24. `round0-opened.jsonl` is the output as it came. The two seals of X12 opened again as well.
- **It opened, but it could not have been tested.** The claim names an address of commit `dd24c5a7` in our repository, and that commit was never published: the address answered 404 on 12-28 at 02:05. A validator would refuse the entry with `F_UNREACHABLE`. No round 0 was run, so nothing followed from it.
- **Only the owner's commitment enters by the rule of `spec/entries.py`.** The two seals of X12 open before the three rounds are over, which is `C_EARLY` at the cutoff.

## Against the rule of the choice

| The time lock stays if | Result of `judge.py`, `x12.json` |
|---|---|
| none fails | holds: 6 of 6 opened with the right content, and 6 of 6 open from the bytes in the old state of the chain, the overwritten one too. The four rehearsals opened as well |
| none is readable before its time | holds: for 6 of 6 the chain had no signature before the moment. The early readings of X12 do not show it, see above |
| the 2-hour reserve covers the largest slip of a guess one day ahead | holds: 28.4 minutes in 94 days |

So the time lock is chosen. `rules.toml` has it already (`time_lock` = 1), and hash first stays built as the way back.

**Hash first, for comparison.** The run ended with it: the hash, 68 bytes, in block 8,740,776 and the claim, 422 bytes, in block 8,740,779. Both fit. The miner needs a second signature after the seal, and an entry can be withdrawn by staying silent.

## Still open

- A reader that was never away. The only reading of X12 that was late is that of the interrupted one.
- How often a seal fails. Eleven successes show that it works; failures are counted in every round from the first one on.
