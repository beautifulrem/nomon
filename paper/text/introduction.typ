#import "../style.typ": *

= Introduction

== The repeated part of an update

When a program, an app or a model gets a new version, most of its bytes are old bytes in a new place. A device that holds the old version needs only the difference. Tools that compute differences are old and good @percival2003 @rfc3284 @hdiffpatch, and some kinds of files are close to solved. On #n("study.ties") of the #n("study.kinds") kinds of data that we measured, no method of ours beat the best public tool. On the others there is room: our start line for native software, one fixed program, needed #n("start.patch") less than the best public tool of each pair, or #n("start.cost") less with its unpacker counted, on pairs that we had seen before we improved it (@sec-evaluation).

== Why a yearly prize does not solve it

A prize with a fixed test set rewards whoever fits that set. The scores then drift away from the use that they stand for @blum2015 @dwork2015. A prize also ends. New compilers, formats and model types keep changing what an update looks like, so the work does not end. A contest that runs every day on updates that did not exist when the program was written has neither problem. It has two others: noise crowns lucky programs, and money attracts tricks. Most of this paper is about those two.

== Contributions

#grid-table(
  [What this paper adds, and where the evidence is.],
  (1.5fr, 1.2fr, 1.5fr),
  ([Contribution], [Where], [Evidence today]),
  (
    ([A record rule that bounds false records for a whole season, for any dependence between entries, if a round shares little noise], [@sec-record, @sec-proofs], [Proof; exact check of the code; #n("cells") simulated cells of #n("seasons") seasons, which also break the bound at #n("stress") shared noise]),
    ([A reward that pays a gain once and does not reward slicing below a stated level, as long as the domain does not run dry], [@sec-rewards], [Proof with four exceptions, each with its size; random splits in `tests/test_pay.py`]),
    ([Bounded steering by stake, which a loan of one block or a split over many wallets does not move], [@sec-steering], [Proof; holders of #n("stake.subnets") live subnets replayed]),
    ([Tasks from software updates that were published after the commitment], [@sec-tasks], [Rules as code with test vectors; one trial task on testnet]),
    ([Base weights from a study of real updates], [@sec-domains], [#n("study.pairs") pairs of #n("study.kinds") kinds]),
    ([Scoring that gave the same result on every machine that we tried], [@sec-validation], [#n("x5.runs") runs on #n("x5.targets") targets, #n("x5.differences") differences]),
  ),
) <tab-contributions>

We took the form of this paper from others. From Bitcoin @nakamoto2008 we took the named attacker, the formula for its success and the printed table. From Alpenglow @kniep2025 we took numbered assumptions and what happens when each fails. Sui Lutris @blackshear2023 and Mysticeti @babel2023 map each claim to an experiment. The Tendermint paper @buchman2018 keeps model, algorithm and proof apart. The Yellow Paper @wood2014 puts all constants in an appendix. The paper on weight copying @opentensor2024 closes with open problems. The Teutonic report @steeves2026, which we read in a cached copy of the day named there because its address no longer holds it, publishes what its contest cost and where its test is weak, and the Reliquary report @fanucci2026 says what it does not claim. No text was copied from any of them.

== What we do not claim

- We do not claim a running market. Only a trial with one task has run in public, and no daily round yet. No outside miner has been scored, and nobody outside the team has recomputed a result.
- We do not claim that a record was ever won. Every power figure here comes from a simulation. Its spread of a task is measured, and its shared part of the noise is assumed.
- We do not claim new compression theory. The programs that miners must beat at the start are our versions of known methods.
- We do not claim that users pay. The only income that the rules know is emission.
- We do not claim freedom from trust. One party writes the list of candidate tasks. @sec-limits says what it could do with that.

== Earlier work and award

#n("award")

#n("award.more")

#grid-table(
  [What existed when the prototype won its prize, and what is new.],
  (1.1fr, 1.2fr, 1.4fr),
  data.tables.at("award.head"),
  data.tables.award,
) <tab-award>
