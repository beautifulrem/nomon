#import "../style.typ": *

#counter(heading).update(0)
#set heading(numbering: "A.1", supplement: [Appendix])

= Symbols and constants <sec-constants>

#grid-table(
  [Symbols. Each has one meaning in the whole paper.],
  (0.5fr, 2fr, 1.5fr),
  ([Symbol], [Meaning], [Value]),
  (
    ([$M$], [Most entries of a season and domain], [#n("p.max_entries")]),
    ([$a$], [Allowed probability of a false record in a season and domain], [#n("p.season_error_ppm")]),
    ([$c$], [Cap of one saving], [#n("p.cap_ppm")]),
    ([$m$], [A margin on the ladder], [#n("p.margin_ppm") to #n("ladder.top")]),
    ([$b$], [A bet], [#n("p.bets")]),
    ([$N$, $S$, $U$], [Hotkeys, stake and projects of an attacker], []),
    ([$C_i$], [Cost of task $i$], []),
    ([$gamma$], [Part of the unpacker that each task pays for], [#n("p.unpacker_share_ppm")]),
    ([$s_i$], [Capped saving on task $i$], []),
    ([$W_i$, $Q_m$], [Wealth after task $i$; its peak for margin $m$], [starts at one]),
    ([$G_k$], [Goal of the $k$-th test of an entry], [#n("goal.1") for the first]),
    ([$g$, $L(g)$], [Proven gain; its credit], []),
    ([$A$, $F$], [Live credits of a domain; the full level], [$F$ is #n("log.full")]),
    ([$x_d$, $y_d$], [Backing and claim of domain $d$], []),
    ([$D$, $P$, $q$, $h$], [Cap, pool, step and half point of steering], [#n("p.domain_cap_ppm"), #n("p.steer_pool_ppm"), #n("p.season_step_ppm"), #n("p.half_support_ppm")]),
    ([$w_d$], [Base weight of domain $d$], [@tab-weights]),
  ),
) <tab-symbols>

#grid-table(
  [Every constant of `rules.toml`, version #n("rules.version"), as it stands in the file. The ending "ppm" means parts in a million and "ppb" parts in a billion.],
  (2.2fr, 1.4fr, 1.2fr, 0.9fr),
  ([Name], [Value], [Testnet], [Status]),
  data.tables.constants.map(((name, ..rest)) => (raw(name), ..rest)),
  size: 7.5pt,
  numbers: (1, 2),
) <tab-constants>

"Simulated" means set by a simulation with a measured spread of the noise, "measured" set by data, and "proposed" set by reasoning.

= Wire formats and test vectors <sec-formats>

`docs/formats.md` fixes every file that miners, stakers, validators and checkers exchange to the byte: manifest, claim, commitment, preference, candidate list, tasks, results, evidence, records and round. A structured file is canonical JSON, and its hash is the SHA-256 of a prefix with its name and version, followed by the bytes. The code is in `spec/formats.py`. The folder `vectors/` holds #n("rule.cases") cases with inputs and answers. A program in Go in `checker/` answers them too, without sharing any code, and `vectors/compare.py` does the comparison.

= Proofs <sec-proofs>

Each statement has a test that compares what the argument uses with the code. They are in `tests/test_proofs.py` unless another file is named. *The proofs have not been checked by anybody outside the team.*

== Bounded false records (P one)

Fix an entry without a gain, its $k$-th test and the lowest margin $m$. Let $H_i$ be everything known before task $i$. By assumption $E[s_i | H_i] <= m$.

*Factors are positive.* A saving is $-c$ at the least and a margin is #n("ladder.top") at the most. With the largest bet, $b (s_i - m)$ is then $-$#n("worst.factor") at the least, so every factor $1 + b (s_i - m)$ is above zero.

*The wealth is a supermartingale.* $E[W_i | H_i] = W_(i-1) (1 + b (E[s_i | H_i] - m)) <= W_(i-1)$. The same holds for the mean over the bets, which starts at one. Rounding down keeps the inequality. Running fewer tasks after a weak start depends only on the past, so it keeps it as well.

*One test.* By Ville's inequality the mean wealth ever reaches $G_k$ with probability at most $1 slash G_k$. This is also true given all that happened before the test began, because the test starts with fresh wealth. To prove any margin, the lowest one has to pass first.

*One entry.* It passes any of its tests with probability at most
$ sum_(k >= 1) 1 / G_k = a / M sum_(k >= 1) 2^(-k) <= a / M . $

*One season.* There are at most $M$ entries. The union bound gives $M dot a slash M = a$. It needs no independence, neither between entries nor between tests. $square$

*Corollary.* Let the true mean saving be at most $m^*$, where $m^*$ is a step of the ladder. To prove more than $m^*$ the entry must also pass the game at $m^*$, which is fair or worse. So this happens with probability at most $a slash M$.

*Where it can fail.* If a round favours an entry, then after the first tasks of the round $E[s_i | H_i] > m$, although the mean over all rounds is not above $m$. The bound is then false, and @tab-false shows by how much. The test is `test_p1_budget_of_a_season`.

== Free inspection (P two)

Ville's inequality bounds the probability that the wealth *ever* reaches the goal. The rule compares the peak with the goal. So any schedule of looks, also one that depends on the data, is covered. $square$ The test `test_p2_looking_after_every_task_is_free` adds up all courses of a dozen tasks exactly.

== Slicing (P three)

Let $g_1, ..., g_j$ be gains in a row and $g$ the gain of the whole, so $1 - g = product_i (1 - g_i)$. Then $L(g) = -ln(1 - g) = sum_i L(g_i)$, and the credits add up. Below the full level, and outside the cut of @sec-empty, the pay of a round is $A slash F$ of the pool, which is linear in the credits, and each credit fades by the same factor whoever owns it. So neither the split over hotkeys nor the order changes the sum. A later release fades later, and is paid later, by the same amount. $square$

The first exception follows from the bound $min(1, A slash F)$. A credit of $z$ times the full level is paid as one full pool until it has faded to $F$, and slices avoid this loss. In continuous time the factor is $z slash (1 + ln z)$; the numbers in @sec-rewards are computed round by round. The fourth exception follows from the cut: it halves the pay of the whole after #n("p.dry_rounds") rounds without a record, and slices that far apart never meet it. The tests are `test_p3_credits_of_steps_add_up` and those of `tests/test_pay.py`.

== Wallet neutrality (P four)

The backing of a domain is a sum of stake times preference over keys, divided by all stake. A sum does not change when one term is split into parts with the same preference. The code computes it in exact fractions. The smallest of three readings is taken for each key; splitting a key can only lower the sum of these minima. $square$ The test is `test_splitting_a_wallet_changes_nothing` in `tests/test_spec.py`.

== Bounded influence and time (P five)

*Bounds.* A wish is $D x_d slash (h + x_d) < D$, and scaling only lowers it. A claim moves from its last value towards the wish, so it never passes $D$. If the claims exceed $P$, the excess is taken from those that rose. The falling and constant ones fit into $P$, because they fitted in the season before.

*Time.* A claim moves by at most $q$, so $x$ needs at least $x slash q$ seasons.

*Allocation.* The domain $d$ gets $w_d (1 - P) + y_d + w_d (P - sum_e y_e)$, which is $w_d + y_d - w_d sum_e y_e$. In a season $y_d$ changes by at most $q$. With three domains, if $y_d$ rises by $q$ the sum changes least favourably when both others fall by $q$: it then falls by $q$. The share rises by $q + w_d q = (1 + w_d) q$. $square$ The test is `test_p5_what_one_season_can_move`.

== Integer safety (P six)

All wealths are integers in units of one part in two to the power of #n("one.bits"). Let $V_i$ be the exact wealth with exact factors and $W_i$ the stored one. If $W_(i-1) <= V_(i-1)$, then $W_i = floor(W_(i-1) f_i) <= V_(i-1) f_i = V_i$, as the factor $f_i$ is positive. The capped saving is rounded down too, so it is never above the exact one. By induction rounding never adds evidence.

The credit is a sum of a series of positive terms that is cut off and rounded down, so it is never above the true logarithm. For losses the second test uses the credit plus one as an upper bound. This is not always enough: for four very large savings in the allowed range the true value is higher, by less than a hundred-thousandth of a part in a million. All four lie beyond the cap on a loss, where the value is replaced by the cap. In the range that counts, the bound holds for every value; the test goes through all of them. $square$ The tests are `test_p6_rounding_only_loses_evidence` and `test_p6_the_whole_number_logarithm_stays_below_the_true_one`.

= Reproduction <sec-reproduce>

Install the locked environment with `uv sync --locked`. Each command starts with `uv run --locked`, reads files of the repository only, and needs no wallet; the last two ask the main chain and testnet. The command for the dry domain also needs `--group study` after `--locked`, and writes its tables to the screen. The hash is the start of the SHA-256 of the data file.

#grid-table(
  [One command for each group of tables, with its data.],
  (1.1fr, 1.9fr, 2fr, 0.9fr),
  ([Part], [Command], [Data], [Hash]),
  data.tables.artifacts.map(((name, command, file, hash)) => (name, raw(command), raw(file), raw(hash))),
  size: 7.5pt,
) <tab-artifacts>

The program `paper/build.py` collects all numbers from these files and builds this document. The test `tests/test_whitepaper.py` fails if a number changes, if somebody types one by hand, or if a file named here does not exist.

= Acceptance criteria <sec-criteria>

We set these criteria before the paper was written. The list is `paper/criteria.toml`.

#grid-table(
  [Where each criterion stands in version #n("version").],
  (0.3fr, 2fr, 1.4fr, 1.8fr),
  ([], [Criterion], [State], [Proof, or what is missing]),
  data.tables.criteria,
  size: 8pt,
) <tab-criteria>
