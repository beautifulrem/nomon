#import "../style.typ": *

= Validation and consensus <sec-validation>

The rules of this section exist as code in `spec/`. The service that applies them every day is not finished; @tab-progress has the dates.

== One round

#algorithm([One round of a validator.])[
  + At the cutoff, read the commitments of the finalized block before it.
  + Fetch the bundles that opened. Check each against its hash.
  + Check both lists against their hashes on chain. Without them in time the round is void.
  + Take the hash of the selection block and select the tasks (@alg-select).
  + Run holder, challengers and start line on every task in the sandbox. Compute costs.
  + Commit the hash of the own results before reading those of anybody else.
  + Compare with the other validators. Repeat every job that differs. A difference that stays ends the entry.
  + Update evidence (@alg-evidence), records, credits and the plan of weights.
  + Publish every file of the round, then send the weights and read them back from the chain.
] <alg-round>

== Three processes

#figure(
  boxes((
    ([Engine], [Reads the chain, fetches files, keeps the state. Has no key]),
    ([Runner], [Runs code of miners in WebAssembly inside a jail. No network, no secrets]),
    ([Publisher], [Holds the hotkey only. Computes the weights again from published files and signs them]),
  )),
  caption: [The three processes of a validator. The publisher signs nothing that it has not computed itself.],
) <fig-processes>

A codec of a stranger runs inside two walls: the WebAssembly runtime @wasmtime and a jail of the operating system @bubblewrap. The key that can set weights is in a process that never sees that code.

== From records to weights

A round ends in one table of shares for each of the chain's two mechanisms. One follows the base weights and the other the claims of the stakers. The shares become integers of sixteen bits by one fixed rounding. Weights are committed first and revealed later, which makes copying them harder @opentensor2024 @opentensor2024b. This protection is weak here: honest validators compute equal weights by design, and a record can stand for weeks. So each validator also commits the hash of its results before results are exchanged. Everybody can then see who computed and who repeated.

== Recomputing

Every step after the runs is a pure function of published files. A reader without a wallet can therefore check a round from the outside. The command `nomon verify` does that for a recorded round of a local network; for a round of testnet it is due on #n("due.verify"), and the first check by somebody outside the team for #n("due.outside-check"). The page `docs/validate/recompute.md` says what can be checked today.

== What a round costs

#grid-table(
  [Measured work of our start codecs for native software and for AI weights, on one processor core. The rows on Android apps are the codec for native software on pairs of apps; the start line for Android was written later. Memory is the peak of the module.],
  (1.4fr, 0.8fr, 0.7fr, 1fr, 1fr, 1fr),
  ([Codec], [Job], [Pairs], [Input, MiB], [Seconds], [Memory, MiB]),
  data.tables.cost,
  numbers: (2, 3, 4, 5),
) <tab-cost>

At list prices of a public cloud, the runs of one challenger and the start line on all domains cost #n("round.usd") for a round, and two machines that are always on cost #n("slots.usd"). These are projections from the table, so for Android apps they use the codec for native software. A round with #n("p.max_entries") entries in each domain has not been run; it is due on #n("due.size").
