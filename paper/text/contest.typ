#import "../style.typ": *

= Commit first, tasks later <sec-tasks>

== Commitment

A miner puts the hash of a claim on the chain. The code itself stays sealed for #n("p.sealed_rounds") rounds by a time lock @gailly2023. The time lock passed its test on testnet, which does not show how often a seal fails. If it proves unreliable, only the hash goes on chain, and the miner opens the claim with a second transaction. The commitment counts for the first cutoff after its block. When it opens, the bundle must match the hash. An entry that does not arrive still counts as an entry of its season, so nobody can commit many and deliver the lucky one.

#figure(
  timeline((
    ([block #n("p.open_blocks")], [Entries sealed #n("p.sealed_rounds") rounds ago have opened and their bundles are fetched]),
    ([block #n("p.list_block")], [Lists of entries and candidate tasks are fixed; their hashes are due by block #n("p.list_deadline_block")]),
    ([block #n("p.round_blocks")], [The hash of this block orders the candidates]),
    ([block #n("p.start_block")], [Tasks are fixed and scoring starts]),
    ([block #n("p.publish_block")], [Latest block for results, evidence and publication]),
  )),
  caption: [One round, counted in blocks from its cutoff.],
) <fig-timeline>

== What counts as new

A task is an update whose new file was published after the cutoff. Each source has its own rule for the time of publication, because a file can be public before its announcement. A candidate is dropped if any part of the archive of an earlier day already names it. The project must be at least #n("p.project_min_days") days old. At most #n("p.young_projects_max") places of a draw go to projects younger than #n("p.young_project_days") days.

== Selection

#algorithm([Selection of the tasks of one domain, `spec/tasks.py`.])[
  *Input:* candidate list $R$ whose hash was on chain in time; hash $X$ of the selection block. \
  + Drop from $R$ every candidate that is not eligible.
  + Order $R$ by SHA-256 of a fixed prefix, $X$ and the name of the candidate.
  + Walk through $R$ in this order. Take a candidate if its project has no task yet, its source has a free place, and it fits the places for young projects.
  + Fetch both files. If one is missing, too large or wrongly licensed, publish the reason and go on with the next.
  + Stop at #n("p.tasks_per_round") tasks. With fewer, the domain gets no evidence in this round.
] <alg-select>

The list is fixed before the hash exists, and the hash exists before anybody knows the tasks. One task for each project keeps one author from filling an exam, and one source fills at most #n("p.source_max") places when at least #n("p.source_max_from") sources are at work. The hash of the list binds its maker to a choice. It does not prove that the list is complete (@sec-limits).

= Domains and base weights <sec-domains>

== One domain or two

*Definition (domain).* Two kinds of updates belong to one domain when a codec chosen for the one loses little on the other. In the study we compared three families of special methods. The family for programs gained most on Debian packages, compiled programs, Python wheels with native code and container layers, so these form one domain. The family for Android apps gained most on apps, and the one for numbers on weights of AI models.

== Weights

Let $v_d$ be the traffic that the domain could save in a year: users, times updates, times shipped bytes, times the part that a better codec removes. The base weight is
$ w_d = v_d / (sum_e v_e) , $
rounded by hand to #n("w.native") for native software, #n("w.android") for Android apps and #n("w.weights") for AI weights. The inputs are public estimates with wide ranges, so we drew them at random. @tab-weights shows how wide the answer is. The study covers #n("study.pairs") pairs; kinds of data for which a public tool already wins got no domain.

#grid-table(
  [Base weights, the share that the market model gives at three quantiles, and the noise of one task.],
  (1.4fr, 1fr, 1fr, 1fr, 1fr, 1fr),
  ([Domain], [Base weight], [Low tenth], [Median], [High tenth], [Spread of a task]),
  data.tables.weights,
  numbers: (1, 2, 3, 4, 5),
) <tab-weights>

== Uncertainty

The ranges overlap. The data do not say whether native software or Android apps deserve more. This is one reason why stakers may correct the weights (@sec-steering). The model leaves out who would pay, because we have no data on that.
