#import "../style.typ": *

= Security analysis <sec-security>

@tab-threats lists attacks by who makes them. The longer list with a test for each defence is in the repository of the project. The numbers come from simulations and from runs of our own; no outsider has attacked anything yet. The last column says what remains.

#grid-table(
  [Threats, defences, the number that we have, and what remains.],
  (1.1fr, 1.3fr, 1.4fr, 1.2fr),
  ([Attack], [Defence], [Number], [What remains]),
  (
    ([*Miner.* Many hotkeys, one gets lucky], [Betting test with a budget for the season], [At most #n("false.normal") of seasons if a round shares up to #n("shared") of the noise, #n("false.stress") at #n("stress")], [Shared noise of real rounds is unknown]),
    ([Copy a published codec], [Order of commitment; margin; only added gain is paid], [A copy proves no gain by construction], [An idea can be copied]),
    ([Follow a leader with one or two percent more], [Seal of #n("p.sealed_rounds") rounds; the earlier commitment goes first], [@tab-follower], [Small gains; two percent more behind a leader with five: #n("follow.two.five")\; ideas learned outside the chain: #n("follow.same")]),
    ([Make a losing task disappear], [A failed task ends the entry; one that is nobody's fault is repeated], [No run is dropped from evidence], [Failures of the host need care]),
    ([Prove the same gain again], [Paid credit is taken off; bound over the start line], [#n("degrade.exact") times honest pay, #n("degrade.noisy") with noise], [Noise still pays a little]),
    ([Codecs that beat each other in a circle], [Bound over the start line], [#n("cycle.exact") times honest pay], [None known]),
    ([Slice or hold back a gain], [Logarithmic credit; standing part of the holder], [#n("slice.small") times below the full level, #n("slice.large") for a gain of a fifth, waiting #n("wait.pay")\; all without the cut for a dry domain. With it #n("dry.held") for a gain held back and #n("dry.replay") for a fifth in two slices; for exact gains up to #n("dry.full.standing") below the full level and #n("dry.fifth") for a fifth], [Very large gains; slices timed to a dry domain]),
    ([Hide data in the unpacker or in names], [Unpacker, framing and names are counted], [#n("p.unpacker_share_ppm") of the unpacker for each task], [Channels that we did not think of]),
    ([Escape from the sandbox], [WebAssembly, jail, no key in reach], [A probe of forbidden acts was refused at all #n("jail.probes") starts of one replay on Linux], [The codecs of that replay were known to us; no outsider has attacked it]),
    ([*Upstream.* Invent projects], [Age of a project; places for young ones; one task each], [@tab-invented], [Old projects kept in stock]),
    ([Publish an update that suits one's codec], [One task for each project], [One task adds or takes #n("cap.loss") at most], [A few allied projects]),
    ([*Staker.* Borrow stake for one block], [Three readings; the smallest counts], [No claim in #n("flash.none") of #n("flash.all") cases], [Stake that is really held]),
    ([Steer towards the own miner], [Cap, pool and step], [At most #n("full.control") of the budget, after #n("seasons.to.cap") seasons], [Allowed within the bounds]),
    ([*Validator.* Copy weights], [Commit and reveal; own hash first], [None: no second validator has run on testnet], [Weak while records are stable]),
    ([Report a wrong result], [Everybody can repeat a run], [#n("x5.differences") differences in #n("x5.runs") runs], [Nobody outside has checked]),
    ([*Owner.* Leave tasks out of the list], [Hash of the list before the draw], [None], [Omission cannot be proven from the hash]),
    ([Pay the team], [Team codecs are the unpaid start line; the rest burns], [Flow to the team: none, as only a trial without a miner has run], [The table by address is due on #n("due.ours")]),
    ([Theft of a key], [Separate devices and limited rights], [None: how long a replacement takes is not measured], [The owner key can change settings]),
  ),
  size: 8pt,
) <tab-threats>

== Projects that an attacker invents

An attacker may publish its own packages and enter a codec that is good on them only. We put such projects into the recorded candidates of #n("x13.day") and played #n("x13.terms") terms for each case.

#grid-table(
  [Terms in #n("x13.terms") in which a codec without a real gain takes the record with the help of invented projects.],
  (1.2fr, 1.2fr, 1fr, 1fr, 1fr),
  ([Source], [Age in days], [one project], [five], [twenty]),
  data.tables.invented,
  numbers: (1, 2, 3, 4),
) <tab-invented>

Young projects won none of these terms, and a rate of about #n("x13.upper") would still fit that result. Five accounts on the model hub that are a year old won almost always, because that domain has few candidates each day. Age costs time and little money. Two floors on use that we tried left AI weights without enough tasks even on that day, and such a floor can shut out small honest projects while an attacker who meets it stays. We have not solved this. The sample has one complete day.

== One defence off at a time

If a defence does nothing, it should go. For the seal, the order of commitment, the bounds on repeated credit and the readings of stake the simulations above show the loss without them: a follower, a circle or a loan of one block gets paid. A full table, with everybody who would be paid when one defence is off, needs the attacks to run against the finished service. It is due on #n("due.attacks").

= Implementation status <sec-status>

@tab-progress is made from the claims list of the repository. "Proven" means that a command or a public page proves the sentence today and that the command runs in the checks. "This page" in a claim is the judging guide, `docs/judges.md`. The third column is the limit of that proof in the words of the list. All other rows are not proven, and the date is the first day on which we expect to know.

#grid-table(
  [What holds today and what does not.],
  (2.3fr, 0.8fr, 2.3fr, 0.8fr),
  ([Claim], [State], [What the proof does not show], [Identifier]),
  data.tables.progress,
  size: 7.5pt,
) <tab-progress>
