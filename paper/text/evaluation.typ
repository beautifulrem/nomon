#import "../style.typ": *

= Evaluation <sec-evaluation>

Each part names the experiment. @sec-reproduce has the command and the hash of the data for every table.

== Compression on recorded updates

Experiment E1 ran our archived engines and public tools on #n("study.pairs") pairs of real versions. The shipped size is what users download today. The best patch of a pair is the smallest one of the general tools and of our three families of special methods: for programs, for Android apps and for numbers. The gain counts one family, the one that gains most on that kind. Methods that pack the new file alone are left out, and so is one older engine of ours.

#grid-table(
  [Total bytes over all pairs of a kind. The gain is one minus the geometric mean of the best patch over the best patch of a general tool. A pair on which our methods lose counts as no gain, so the gain is never negative. The last column counts the pairs on which a method of ours made the smallest patch.],
  (1.7fr, 1.2fr, 1.1fr, 0.9fr, 0.6fr, 0.9fr),
  ([Kind], [Shipped], [Best patch], [Part of shipped], [Gain], [Our method won]),
  data.tables.study,
  numbers: (1, 2, 3, 4, 5),
) <tab-study>

*One program for all pairs.* A miner enters one program, while @tab-study takes the better of several for each pair. Our start line for native software alone needed #n("start.patch") less than the best general tool of each pair, as a geometric mean over all #n("start.pairs") pairs, or #n("start.cost") less with its unpacker counted. For the Debian packages among them it is #n("start.deb") and #n("start.deb.cost"). The start line for AI weights needed #n("start.finetune") less on fine-tuned models and #n("start.step") less on steps of a training run. The start line for Android apps needed #n("start.android") less on the #n("start.android.pairs") pairs of apps, or #n("start.android.cost") less with its unpacker counted. Here a lost pair counts in full. All pairs of native software are for arm64. We improved these programs after we had seen the pairs. Only the one for Android has run on updates that were not used before: on #n("fresh.android.pairs") of them it needed #n("fresh.android") less than the best of Zstandard, bsdiff and HDiffPatch, or #n("fresh.android.cost") less with its unpacker, and it lost #n("fresh.android.lost"). xdelta has not run on these. For the other two such a test is still missing. An engine of the study itself needed #n("fixed.native") less on #n("fixed.ran") of the #n("start.pairs") pairs and ran out of time on the last; for Debian packages it needed #n("fixed.deb") more.

*The better method for each pair.* In @tab-study both sides are chosen for each pair after the fact. The gain is #n("study.native") for the four kinds of native software, an estimated #n("study.android") for Android apps, #n("study.finetune") for fine-tuned models and #n("study.step") for steps of a training run. These are means and not typical pairs: for Debian packages a method of ours won only half of the pairs, and its gain comes from those. On #n("study.ties") kinds the gain is zero: a public tool wins, and we made no domain of them.

*What this does not show.* The programs of @tab-study are archived engines and methods, not codecs under the limits of @tab-limits. The method for Android apps had no decoder in the study, so its figure in the table is an estimate of size and not that of the start line above. General tools here are Zstandard, xdelta @rfc3284, bsdiff @percival2003 and HDiffPatch @hdiffpatch. The special tools cmx @subramanian2026, wdelta @wdelta, presage @presage, and Zucchini @zucchini have not run on the whole set. Presage and Zucchini are made for programs and may win there. The gap to them is unknown, and it may be smaller than the table suggests.

== One whole model

The fine-tuned version of a small public language model has #n("bar.new"). Zstandard alone makes #n("bar.zstd") of it. With the old version at hand, the method of BitX @wang2025 needs #n("bar.bitx"), and ordered differences with entropy coding need #n("bar.ordered"). Both ideas are published, the second one by ULPack @ashok2026; the programs that we measured are our own.

We also packed one whole model that somebody submitted to another subnet. It has #n("model.bytes") bytes, the patch has #n("model.patch"), which is #n("model.share"). Packing took #n("model.pack") and unpacking #n("model.unpack"), and the restored file had the right hash. This is one case, done by hand. A daily line of such cases is due on #n("due.first-users"). That subnet took no part in it.

== Machines agree <sec-determinism>

Experiment X5 ran #n("x5.jobs") jobs on #n("x5.targets") targets: macOS on arm64, and Linux on arm64 and x86-64. In #n("x5.runs") runs with several builds of the runtime there were #n("x5.differences") differences in output or fuel. In experiment X7, #n("x7.runs") runs with and without a jail gave #n("x7.differences") differences. Our start codec for native software gave the same bytes on #n("x11.pairs") pairs on two targets. The rules answer #n("rule.cases") fixed cases, and a second program in another language gives the same answers.

The bar that we set is a thousand decodes of the same jobs on every target. The smallest target has #n("x5.decodes") so far, so *this bar is not met*.

== Chain and payment

Our copy of the payment rule of the chain gave the same amounts as the chain in #n("epochs") epochs of another testnet subnet under runtime #n("epochs.runtime"), with #n("epochs.differences") differences. The chain has a newer runtime since then. We found no change in the lines that this copy follows, but we have compared no epoch under it. Our own subnet had no emission at the reading, so the same check on it is open.

One update has gone the whole way on testnet, in a trial with this one task and outside the daily rounds. Our start codec needed #n("trial.cost") bytes for a Debian package, and the two weight vectors that follow from the signed files were read back from the chain. They burn everything, because one task proves no gain. No miner took part.

A second trial, with two validators and three miners of ours, ran four rounds on a local chain, across a change of season. Only the last round had tasks. It was replayed in the jail of a Linux host with the same results: #n("jail.scores") scores with codecs that the team had reviewed. This trial sent no weights.

#grid-table(
  [Subnet #n("netuid") on the public testnet at block #n("read.block"), #n("read.date").],
  (1.4fr, 1fr),
  ([Item], [Value]),
  (
    ([Registered at block], [#n("read.registered")]),
    ([Emission], [#n("read.emission")]),
    ([Registered keys], [#n("read.uids")]),
    ([Weights], [#n("read.weights")]),
    ([Daily rounds], [#n("read.rounds")]),
    ([Records], [#n("read.records")]),
  ),
  numbers: (1,),
) <tab-chain>

== Failures

We list what went wrong, because the rules came from it.

- The first record rule paid a gain again after a record had been lost on purpose, up to #n("degrade.open") times. The bound over the start line replaced it.
- No option of experiment X2 passed the criterion that we had written before the run. The rule in use fails it where a round shares three tenths of the noise. The sentence that selected it was written after the first result was known.
- The slowest exact case of repeated credit still earns more than honest work, at the upper end of #n("degrade.exact") times.
- The market model cannot order the first two domains (@tab-weights).
- Invented projects of old accounts beat the rule in AI weights (@tab-invented).
