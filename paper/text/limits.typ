#import "../style.typ": *

= Limitations and open problems <sec-limits>

== Not proven yet

#grid-table(
  [What this version does not show, and the first day on which it can be known.],
  (2.2fr, 2.4fr, 0.9fr),
  ([Open], [Why], [Day]),
  (
    ([One update from download to a receipt, for anybody to repeat], [It went the whole way once on testnet; parts of the engine are not public yet], [#n("due.engine")]),
    ([Daily rounds without a gap], [The daily service is not finished], [#n("due.rounds")]),
    ([Seven days in a row on testnet], [They can only start with the first daily round], [a week after #n("due.rounds")]),
    ([An outside miner is scored], [Entries from outside open with the rounds], [#n("due.outside-miner")]),
    ([A record is proven and paid], [It needs rounds, an entry with a real gain, and emission], [#n("due.record")]),
    ([A real improvement on recorded updates], [Power figures are simulated; no challenger has been published], [#n("due.record")]),
    ([Record holders keep their gain on fresh tasks and on other sources], [There is no record holder], [after #n("due.record")]),
    ([An outside validator checks us], [Nobody has offered to run one], [no day known]),
    ([Two changes of preference move the weights], [Seasons on testnet have to pass], [#n("due.steered")]),
    ([Somebody outside recomputes a round], [Only the trial with one task is public, no daily round yet, and it needs a person], [#n("due.outside-check")]),
    ([The false-record rate on real noise], [Thirty rounds for each domain; Android apps and AI weights take longer], [#n("due.false-records")]),
    ([A round with #n("p.max_entries") entries in each domain], [Not run], [#n("due.size")]),
    ([Somebody pays], [Nobody has been asked for money], [#n("due.payer")]),
  ),
) <tab-open>

The days are plans and may slip. They come from the list of claims that the checks of the repository compare with the code, and a day that passes without proof makes those checks fail. Two pictures that belong in this paper are missing for the same reason: rounds and weights over time, and a change of stake followed to the weights.

== Noise shared by a round

The bound on false records rests on assumption A4. We estimated the shared part on old pairs of Debian packages and Python wheels and with general tools, not on codecs that compete with each other in real rounds. For Android apps and AI weights we have no estimate. In our own simulation a shared part of #n("stress") breaks the bound (@tab-false). If it is much larger, the test must bet once on the mean of a round and not on each task. That would need more rounds for the same gain. We do not know yet whether this step is necessary.

== Too few tasks in AI weights

A round needs #n("p.tasks_per_round") usable tasks in a domain. On #n("supply.days") recorded days around Christmas AI weights had #n("supply.tasks"): many models have too few bytes that match their base, or did not change at the place of the sample, and many publishers are younger than a year. With fewer tasks than needed the domain gets no evidence in that round. Under the rules of today it would not have run on any of these days. A remedy needs a change of the rules.

== One party makes the list

One party writes the list of candidates, at first our own validator. It cannot choose the hash, but it can leave a candidate out, and nobody can prove that from the hash of the list. An independent recorder that publishes its own list would show such a gap. There is none yet. Lists that several validators sign are prepared for version two of the rules. That version is not in force, and with one validator it changes nothing. The same party judges licences and whether a file can be fetched.

== The exam can be influenced from outside

An author of popular packages can mine and also release updates. One task for each project limits this: a project adds or takes #n("cap.loss") of the mean of a round at most. An attacker who keeps old projects in stock can do much more (@tab-invented). In the domain of AI weights few new models appear each day, so a handful of accounts matters.

== Validators have little to add

Honest validators compute equal results. A validator that copies them is hard to tell from one that works, and weights change slowly. The hash of the own result, sent first, shows who was late. It does not punish. As long as we run the first validator, consensus does not protect anybody from us; only recomputing does.

== The start line and the baselines

The start line is ours, and the credit of a domain is measured against it. A weak start line would make the first gains cheap. A public tool that beats it is no proof against us alone, but it is a reason to raise the line. The special tools named in @sec-evaluation still have to run on our tasks.

== Constants

Most constants are proposals (@tab-constants). They were set by simulation or by judgement, and no testnet round has confirmed one. Rules will change. A change gets a new version, and an entry keeps the rules under which it was committed.

== What the pay is worth

The rules know no income but emission. On the main chain a subnet with a small pool gets almost no new TAO. At block #n("pool.block") a new subnet with #n("pool.TAO") TAO in its pool, at the price of the subnet of rank forty-eight, would have got #n("pool.with") TAO a day after two months, and #n("pool.without") without the discount for small pools that the chain has since December. Testnet has this discount switched off, so no round there shows it.

== What users get

A small patch is worth something only if a device can apply it. Our unpackers run in WebAssembly and need memory for both versions. For some devices that is too much. Update systems also need signatures, rollback and support, and Nomon has none of these.

== Checks by others

The proofs in @sec-proofs were written and tested by the team. Nobody else has checked them. The same holds for the sandbox. We ask for both.

= Related work <sec-related>

== Contests on Bittensor

#grid-table(
  [Neighbours. The first column of differences is what separates them from us.],
  (0.9fr, 1.5fr, 1.7fr),
  ([Project], [What it scores], [Difference]),
  (
    ([Apex @apex], [Open problems, among them lossless compression of text], [No old version; the best submission takes all]),
    ([Glyph @glyph], [Lossless compression of fresh text by neural codecs], [Also commits the codec first, tests on fresh text, asks for a margin and pays by the improvement. No old version of the file, no error budget for a season, no steering by stake]),
    ([Gradients @gradients], [Smaller AI models at a bounded loss], [Lossy; the output is a new model and not the exact file]),
    ([SOMA @soma], [Shorter prompts for agents], [Lossy by intent]),
    ([RADiant @radiant], [Medical models on scans taken after the commitment], [Same idea of later tasks, in another field]),
    ([Data Universe @datauniverse], [Collected data], [Stake also steers what is wanted; there it changes scores, here it moves a bounded part of the pay]),
    ([Teutonic @steeves2026], [A challenger model must beat the king by a tested margin], [Test of a fixed size for each duel, no budget for a season]),
    ([Affine @affine2026], [Updates of one open model], [Holder and challenger as well; results are repeated on fresh data]),
    ([Reliquary @fanucci2026], [Useful samples for training], [A market and no record]),
  ),
  size: 8pt,
) <tab-neighbours>

Work on the chain itself describes the consensus @bittensordocs, the market for subnets @rao2025, copying of weights @opentensor2024 and an outside view of concentration @lui2025.

== Differences of files

The search for a small difference between two programs goes back to bsdiff @percival2003 and to the VCDIFF format @rfc3284. Zucchini @zucchini and presage @presage model the structure of a program and predict moved addresses. They rest on the idea that knowledge of a format is worth more than general search, and a contest should pay for exactly that.

== Weights of models

ZipNN @hershcovitch2024 compresses the bytes of numbers by their place. ZipLLM @wang2025 and FM-Delta @ning2024 store a fine-tuned model as a difference to its base. The tools cmx @subramanian2026 and wdelta @wdelta do the same with newer models. Miahi and Belilovsky @miahi2026 send only the weights that changed in a training step. Our start line for weights belongs to this family.

== Tests that may be looked at any time

Testing by betting @shafer2021 @ramdas2022 gives evidence that stays valid at any stopping time. We use the bets on bounded means of Waudby-Smith and Ramdas @waudbysmith2020 with two fixed bets, since a rule on a chain should be short. The Ladder @blum2015 and the reusable holdout @dwork2015 protect a fixed test set from repeated use. We avoid the reuse, because the tasks are new in every round.

== Checking by repetition

Reproducible builds @lamb2021 let anybody check that a program came from its source. We ask the same of a score: same inputs, same bytes, on any machine.
