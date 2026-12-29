# Attacks

**Reader:** a validator or researcher who looks for a way to cheat. **Questions:** which attacks did we play, what did they bring, and what remains possible? **Owner:** Nomon maintainers. **Source:** `research/record-rule/defences.json`, `research/invented-projects/`. **Review:** 2027-01-17.

All numbers on this page are **simulated**: one season with invented miners and the noise of real pairs. A zero says that the attack failed here, not that it cannot work. No outsider has attacked a real round.

## Switch one defence off

One season with an honest author, a follower who copies and adds a little, and somebody who invents projects. What each earns, in percent of what the author gets while all defences are on:

<!-- begin defences -->
| Switched off | Honest author | Follower who copies | Inventor of projects |
|---|---|---|---|
| none | 100.0% | 0.0% | 0.0% |
| seal | 101.0% | 0.0% | 0.0% |
| order | 100.0% | 0.0% | 0.0% |
| margin | 99.0% | 1.0% | 0.0% |
| one project | 100.0% | 0.0% | 124.3% |
| burn | 436.7% | 0.0% | 0.0% |
| age | 100.0% | 0.0% | 0.0% |
<!-- end defences -->

*Seal*: entries stay closed for some rounds. *Order*: the earlier entry comes first. *Margin*: a gain has to be larger than a minimum. *One project*: a project gives one task at most. *Burn*: what nobody earned is not shared out. *Age*: a project has to have existed for a while.

How to read it: without the limit of one task for each project, the inventor earns more than the author. Without the burning, the author gets several times the pay for the same work. Order and age changed nothing in this season, and the seal and the margin little: the other defences caught the same cases. That is one path of chance, not a proof that they are superfluous.

## The list

| Attack | Costs the attacker | Brought | What remains |
|---|---|---|---|
| Copy an entry exactly | a registration | nothing: a copy has no gain | nothing known |
| Follow: read it after it opens, add 1% to 2% | work, a registration | part of the pay of both, in 2,000 simulated runs, one round after the code opens. Behind a leader with 5%: with 1% more 0% to 3%, with 2% more 27% to 36%. Behind a leader with 3%: 10% to 67%, and 58% to 86% | a follower who adds something real is paid for it, and behind a small gain it can take most |
| Learn a sealed entry early | access to the miner's machine | with 1% more, all of the pay | the seal does not protect a careless miner |
| Send many entries without a gain | a registration each | nothing at the measured noise. At 30% shared noise some of them took a record | noise of real rounds is not known |
| Publish invented projects | an account and patience | Five accounts on Hugging Face that are a year old won 999 of 1,000 terms. Twenty projects that are a year old won 74 on PyPI and 24 on Debian. Projects of 90 days won none | **open**: old accounts |
| Leave candidates out of the list | the role of the list maker | a lot | **open**: that role is ours today ([trust model](../concepts/trust-model.md)) |
| Hide the answers in the module | bytes that count as cost | nothing: tasks are younger than the entry | nothing known |
| Fail on purpose before a loss | nothing | nothing: a failure counts as a loss | nothing known |
| Hold a finished gain back | time | 3% more in one path | small, and accepted |
| Move stake to one's own domain | the price of the stake | more pay, after years of holding | accepted within the [caps](../concepts/steering.md) |
| Break out of the sandbox | a hole in the engine and in the jail | not tried by an outsider | no outside review yet |
| Steal a key | a mistake of its owner | everything of that key | keep the coldkey off servers |

## Found one?

A hole that is not repaired is not described here. [Report it in private](../../SECURITY.md).
