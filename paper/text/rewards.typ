#import "../style.typ": *

= Rewards <sec-rewards>

== Credit

A proven gain $g$ over the holder is worth the credit $L(g) = -ln(1 - g)$. The logarithm makes steps add up: two gains in a row have together the same credit as their product. The code computes it in integers and rounds down.

== When it is paid

A new record is credited at once with the gain that is proven then. The codec that it beat runs beside it for up to #n("p.growth_rounds") more rounds. If the proven gain rises in that time, the difference is credited too.

Two bounds stop repeated payment for the same gain. What was paid along the line of codecs is taken off every later credit until new gains cover it. And the credit of a whole domain may not exceed the gain over the start line that the newest codec has proven in a second betting test, which is capped at #n("log.cap") in units of the logarithm. Without these bounds, letting a record decay on purpose and proving it again paid up to #n("degrade.open") times the honest amount in our simulation. With them, the exact case pays #n("degrade.exact") times, and the noisy case #n("degrade.noisy") times. A ring of codecs that beat each other in a circle earns #n("cycle.exact") times in the exact case and #n("cycle.noisy") times in the noisy one.

== Fading

A credit halves every #n("p.season_rounds") rounds. Each round keeps #n("p.decay_ppb") of it. Let $A$ be the sum of the live credits of a domain and $F$ the full level, #n("log.full"), which a saving of #n("full.saving") reaches. The domain pays the part $min(1, A slash F)$ of its pool, and each author gets the part of the live credits that is theirs. The holder keeps a standing part of #n("p.standing_ppm") as long as it holds the record.

#statement("Proposition", "slicing")[
  Below the full level, and as long as the cut of @sec-empty applies to neither course, a gain that is split over hotkeys or released in steps is not credited more and not paid more than the whole, except for rounding.
] <prop-slicing>

There are four exceptions, and each has a size.

+ *Above the full level.* A large credit fills the pool for some rounds, and slices avoid that. A credit of twice the full level is paid up to #n("slice.twice") times as much in slices. At the top of the ladder, where the credit is #n("top.level") times the full level, the factor is #n("slice.top"), or #n("slice.top.standing") with the standing part.
+ *Above the cap.* One task counts for #n("p.cap_ppm") at most. A codec that saves two fifths on every task is credited #n("two.steps") times as much if it comes in two steps. This is the price of the cap.
+ *Rounding.* A proven gain is rounded down to a step of the ladder. Two steps can gain up to #n("rounding.ppm") parts in a million of credit from that; the bound over the start line takes it back in the case that we found.
+ *Dry domains.* A record ends the cut of @sec-empty for all older credits too, so slices that arrive just in time are never cut, while the whole is. For exact gains, without the cost of proving each slice, a gain just below the full level in the smallest slices that can be proven is paid #n("dry.full") times as much as the whole, and #n("dry.full.standing") times with the standing part over #n("dry.rounds") rounds. For a gain of a fifth the factor is #n("dry.fifth"). In our replay, where each slice had to be proven, a holder who kept a second gain back until just before the cut was paid #n("dry.held") times as much, and a gain of a fifth in two slices #n("dry.replay") times; at five and at ten percent the whole earned more. We accept this.

In a simulated year without the cut of @sec-empty, slices earned up to #n("slice.small") times the whole for gains up to the full level, and #n("slice.large") times for a gain of a fifth. Holding a finished gain back for one to three months earned #n("wait.pay") times what sending it at once earned.

== The empty share <sec-empty>

What nobody has earned is burned. The team does not get it. On chain this is a weight on the hotkey of the subnet's owner: the chain does not pay the miners' part to that key and burns it. The owner controls the setting that would make the chain recycle this part instead, so that it can be issued again, and a later version of the chain can change the rule. If a domain has no new credited record for #n("p.dry_rounds") rounds, #n("p.dry_share_ppm") of its pay is burned as well, until the next one. @fig-year and @tab-year show the burn before this cut, which comes on top: if codecs improve slowly, most of the pool burns. We prefer that to paying for nothing, but a reader should expect it.

#figure(
  burned-bars(data.plots.year),
  caption: [Part of a domain's pool that is burned in a simulated year with five miners, by total improvement in that year. Without the cut for a dry domain.],
) <fig-year>

#grid-table(
  [The simulated year in numbers: means over two hundred years for each row, without the cut for a dry domain.],
  (1fr, 1fr, 1fr, 1fr),
  ([Improvement in a year], [Miners], [Records], [Burned]),
  data.tables.year,
  numbers: (0, 1, 2, 3),
) <tab-year>

= Stake steering <sec-steering>

== Preference

A staker signs a message that divides their voice between domains. Stake that says nothing counts for the base weights. The stake of a key is the smallest of three readings, spread over the season before. Stake that was borrowed for one block therefore counts for nothing: in our replay it got no claim in #n("flash.none") of #n("flash.all") combinations of readings, and the last combination is stake held at all three.

== Allocation

#algorithm([Claims of the domains for the next season, `spec/steering.py`.])[
  *Input:* backing $x_d$, the part of all stake behind domain $d$; claims $y_d$ of this season. \
  + Let the wish of $d$ be $D x_d slash (h + x_d)$, with the cap $D$ of #n("p.domain_cap_ppm") and the half point $h$ of #n("p.half_support_ppm").
  + If the wishes add up to more than the pool $P$ of #n("p.steer_pool_ppm"), scale all of them down to $P$.
  + Move each claim from $y_d$ towards its wish, by the step $q$ of #n("p.season_step_ppm") at most.
  + If the claims now exceed $P$, take the excess from those that rose, in proportion.
  + What is not claimed follows the base weights, and so do the other #n("base.share") of the budget.
] <alg-steer>

#statement("Proposition", "wallet neutrality")[
  Splitting stake over wallets with the same preference changes no claim.
] <prop-wallets>

#statement("Proposition", "bounded influence and time")[
  In every season each claim is at most $D$ and all claims together at most $P$. A claim changes by at most $q$ in a season, so a claim of $x$ from nothing takes at least $x slash q$ seasons. The part of the whole budget that goes to domain $d$ changes by at most $(1 + w_d) q$ in a season, apart from rounding.
] <prop-steering>

The last sentence needs care. If the stake behind one domain leaves for another, one claim falls while the other rises, and the free part of the pool shifts as well. For the domain with the largest base weight this allows #n("shift.season") in a season and not only the step of #n("p.season_step_ppm"). A test over the holders of #n("stake.subnets") live subnets reaches that value.

== What stake can buy

Full control of the stake gives a domain a claim of #n("full.control"). We replayed the largest holder who is not the owner on each of #n("stake.subnets") subnets at block #n("stake.block"). At the median such a holder gets a claim of #n("stake.first") in the first season and #n("stake.held") if it never changes its mind. So a large staker can matter. If it also mines, it can favour its own domain, but its codec still has to win there. No preference has been counted on testnet yet. Two changes with block numbers can be shown on #n("due.steered") at the earliest.
