#import "../style.typ": *

= Record rule <sec-record>

Each domain has one record holder. At first it is the start line, a codec of the team that is never paid. The question of this section is when a challenger has really beaten the holder.

== Capped saving

Holder and challenger run on the same tasks. For task $i$ with costs $C_i^"holder"$ and $C_i^"new"$ the saving is
$ s_i = max(-c, min(c, floor(1 - C_i^"new" / C_i^"holder"))) , $
where the floor is taken to one part in a million and the cap $c$ is #n("p.cap_ppm"). The cap keeps one lucky file from deciding a record. With #n("p.tasks_per_round") tasks in a round, one task adds or takes #n("cap.loss") at most.

*What a gain is.* A gain is the mean of these capped savings. It is not a saving of total bytes: a codec that is a little better on most tasks and very bad on a few can win. One that saves a tenth on nine tasks of ten and needs three times the bytes on the tenth takes the record, although it sends more bytes in all. This is the price of the cap on a loss. The test is `test_a_gain_is_a_mean_of_capped_savings_and_not_a_saving_of_bytes`.

== Betting test

We test by betting @shafer2021 @waudbysmith2020 @ramdas2022. A gambler starts with wealth one and bets on each task that the saving is above a margin $m$. If the challenger is not better than $m$, the game is fair or worse, and the wealth is unlikely to grow large. For a bet $b$ the wealth follows
$ W_i = W_(i-1) (1 + b (s_i - m)) . $
We use the mean of the wealth over the bets #n("p.bets"), and run the game once for each margin on a ladder from #n("p.margin_ppm") to #n("ladder.top") in steps of #n("p.ladder_step_ppm"). The gain that is *proven* is the largest margin on the ladder up to which every game has reached the goal.

*The goal.* A season admits $M$ entries (#n("p.max_entries")) and may see a false record with probability $a$ (#n("p.season_error_ppm")). An entry has one stake for all its tests. A new test starts whenever the holder changes, and the entry puts half of what is left into each. So its $k$-th test needs a wealth of
$ G_k = 2^k M / a , $
which is #n("goal.1") in the first test and #n("goal.2") in the second.

#algorithm([Evidence of one entry against one holder, `spec/records.py`.])[
  *State:* for each margin $m$ and bet $b$ a wealth $W_(m,b)$, at first one; for each $m$ a peak $Q_m$. \
  + For each new task in the published order, compute the capped saving $s$.
  + For each $m$ and $b$ set $W_(m,b)$ to $floor(W_(m,b) (1 + b (s - m)))$.
  + For each $m$ set $Q_m$ to the larger of $Q_m$ and the mean of $W_(m,b)$ over $b$.
  + The proven gain is the largest $m$ such that $Q_(m') >= G_k$ for every margin $m' <= m$, or none.
  + After #n("p.screen_tasks") tasks an entry with mean wealth below #n("p.screen_wealth_ppm") of its start runs no more tasks in this round.
] <alg-evidence>

The same rule as code, taken from `spec/records.py` by the program that builds this paper:

#raw(n("listing"), lang: "python", block: true)

== What the test guarantees

#statement("Theorem", "bounded false records")[
  Consider a season and a domain with at most $M$ entries. Suppose that for every entry without a real gain, in the sense of the mean above, the expected capped saving of the next task, given everything before it, is at most the lowest margin. Then the probability that any such entry is ever proven to have a gain is at most $a$. This holds for any dependence between entries, for any number of changes of the holder, and if the evidence is looked at after every task.
] <thm-false>

The idea of the proof is short; @sec-proofs has the details. The wealth of an entry without a gain is a nonnegative supermartingale. By Ville's inequality @howard2018 it ever reaches $G_k$ with probability at most $1 slash G_k$. The bounds of all tests of one entry sum to less than $a slash M$, and those of all entries to at most $a$. The bound of #n("p.season_error_ppm") is for any false record among all #n("p.max_entries") entries of a season. For one given entry it is $a slash M$, which is #n("entry.error"). Since the bound holds for the peak, looking often is free. This is the difference to a fixed test that is repeated until it passes. The control of errors over many entries follows the same line as work on many tests with such wealths @wang2020.

*Two limits.* The bound is for each domain and season on its own. And it speaks about records of programs without a gain. A program with a real gain can still be credited with too much; by the same argument, the probability that the proven gain ever exceeds the true one is at most $a slash M$ for each entry.

== False records in simulation

We drew the noise of the simulation from measured differences between tools on real pairs. The study gives a spread per task of #n("spread.native") in native software, #n("spread.android") in Android apps and #n("spread.weights") in AI weights. On #n("noise.pairs") earlier pairs, #n("noise.deb") of Debian packages and #n("noise.wheel") of Python wheels without native code, the estimated part of the noise that a round shares was #n("noise.round") at the highest, and the part that a project shares was #n("noise.project"). These are estimates without an interval, made with general tools. We have none for Android apps and AI weights, and those wheels belong to no domain of ours. The large part of a project is why a project may supply only one task of a round.

#grid-table(
  [Seasons with at least one false record among #n("seasons"), for entries that are exactly as good as the holder. The hardest case of the theorem, a gain of exactly the lowest margin, was not simulated. In brackets the upper end of a one-sided interval at ninety-five percent.],
  (1.4fr, 0.9fr, 1fr, 1fr, 1fr, 1fr),
  ([Domain], [Shared noise], ..("one entry", "ten", "a hundred", n("p.max_entries")).map(it => [#it])),
  data.tables.at("false"),
  numbers: (1, 2, 3, 4, 5),
) <tab-false>

At a shared part of up to #n("shared"), no cell comes near the budget of #n("p.season_error_ppm"). The largest upper bound is #n("false.normal"). *When a round shares #n("stress") of the noise, the rule fails.* With #n("p.max_entries") entries in native software, a false record appears in up to #n("false.stress") of the seasons, and even one entry gets one in #n("false.one"). Assumption A4 is therefore not a formality. The noise of real rounds has not been measured yet; the first estimate from thirty rounds can exist on #n("due.false-records"), and later for the two other domains: the source of Android apps does not publish every day, and AI weights had #n("supply.tasks") usable tasks on each of #n("supply.days") recorded days, where a round needs #n("p.tasks_per_round").

== What is missed

A strict test misses small gains. @fig-power and @tab-power give the price. The smallest gain that is proven in four of five terms is #n("least.native") in native software, #n("least.android") in Android apps and #n("least.weights") in AI weights. A gain of two percent in native software is missed in #n("miss.native") of the terms. An entry has #n("p.term_rounds") rounds for one test; after that its author may enter again in the next season.

#grid-table(
  [Share of terms in which a true gain takes the record, and the median round of the pass, if a round shares #n("shared") of the noise.],
  (1.4fr, 1fr, 1fr, 1fr, 1fr),
  ([Domain], [gain two percent], [three], [five], [ten]),
  data.tables.power,
  numbers: (1, 2, 3, 4),
) <tab-power>

#figure(
  power-plot(data.plots.power, (native: "Native software", android: "Android apps", weights: "AI weights")),
  caption: [Probability of a record within one term, by true gain. The same data as @tab-power.],
) <fig-power>

== Several entries at once

The record goes to the earliest commitment that has beaten the holder. If an earlier entry is still being tested, and the winner could have read its code, the change waits up to #n("p.wait_rounds") rounds for it. @tab-follower shows what this is worth. A follower copies a sealed idea on the day it opens, adds one or two percent and enters a round later.

#grid-table(
  [Share of the pay that goes to such a follower, by the gain of the leader. Simulation X2, chosen rule.],
  (1.4fr, 0.9fr, 1fr, 1fr, 1fr, 1fr, 1fr),
  ([Domain], [Added], [Shared noise], ..data.tables.at("follower.head").map(it => [#it])),
  data.tables.follower,
  numbers: (1, 2, 3, 4, 5, 6),
) <tab-follower>

Against a follower who adds one percent the rule protects gains that are large enough to prove. One who adds two percent, which is a real gain, still takes #n("follow.two.five") of the pay behind a leader with five percent, if a round shares #n("shared") of the noise. The rule does not protect a gain of three percent in native software: the leader often fails its own test and the follower passes. With two percent more it then takes #n("follow.two.three"). It also cannot protect an idea that was learned outside the chain. A follower with one percent more who commits in the same round takes #n("follow.same") of the pay.
