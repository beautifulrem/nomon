# Rules and terms

**Reader:** a miner before the first entry. **Questions:** what is allowed, what is refused, who hears an appeal, and what happens after a fault of yours? **Owner:** Nomon maintainers. **Source:** `rules.toml`, `spec/codes.py`, `tests/test_records.py`. **Review:** 2027-01-17.

Version 1 of the terms. The key `terms` of your manifest names the version that you accept.

## Allowed

- Any method, any language, any library with a licence that lets you pass it on.
- Tools that write code for you. You answer for the result.
- Building on the start line and on published entries. You are paid for what you add, not for what was there.
- More than one hotkey. Each pays its registration, and equal codecs earn nothing.

## Refused

| What | Code |
|---|---|
| The same modules as an earlier entry of somebody else | `B_KNOWN` |
| A licence outside the [list](../reference/parameters.md#lists), or without its text | `B_LICENCE` |
| Data for the tasks hidden in a module | it costs bytes, and it does not know new tasks |
| Leaving the sandbox, or trying to | `B_MODULE`, or the entry ends as `R_BROKEN_TERMS` |
| A source that does not give the two modules | `R_NOT_REBUILT` |

Nobody can be refused for a reason outside the [closed list of codes](../reference/errors.md). There is no code for "suspicious".

## Licence

Choose one of the open licences in the [list](../reference/parameters.md#lists), such as Apache-2.0, MIT or MPL-2.0. Your code stays yours. A validator copies the bundle to a public mirror once its seal has opened.

## When the fault is ours

What the rules do when the fault is ours. For the last row a validator has the command `nomon correct`. Tests show it.

| What went wrong | What happens to your entry | Test |
|---|---|---|
| Our network was down while your files were there | Before an entry ends as unreachable, we fetch a file from a task source. If that fails too, nothing ends, and your files are fetched later | `tests/test_fetch.py::test_fetch_queue_recovers_online_miner_after_outage_past_deadline` |
| We published no list, or too late | The round is void. It adds no evidence and does not count towards your term | `tests/test_records.py::test_a_void_round_changes_nothing` |
| We are out for several rounds in the middle of your test | The entry goes on where it stood, with the same evidence and the same term | `tests/test_records.py::test_an_outage_in_the_middle_of_an_entry_costs_it_nothing` |
| Our machine failed during a job | It runs again, at most twice, the last time with nothing beside it. **After a third failure your entry is out in all its domains, and a record ends, although the fault is ours.** If the task were left out, a codec could fail on purpose whenever it is about to lose | `tests/test_record_ends.py::test_a_challenger_that_fails_one_task_is_refused_in_all_domains` |
| We published a wrong result, or refused you wrongly | We work the rounds out again, and both versions stay public. Your entry then stands where it would have stood without our mistake, with the same block and hotkey and without a new registration. Its evidence, record and credit count from the next round that we name. What it missed until then is not paid back. If you have entered the same codec again, the first entry counts | `tests/test_corrections.py::test_a_corrected_line_is_the_one_without_our_mistake` |

**What we do not give back:** the registration, hosting and your time. The chain burns the registration, so we do not have it. The same holds for what an entry missed while a wrong result of ours stood: the weights of those rounds are paid, and no rule moves them. To give that back is a proposal for a later version of the rules.

## Appeal (proposal, not in force)

Proposed: write within 7 days, answer within 7 days, decided by the maintainer. This sentence waits for a yes or no of the owner, so nobody has promised it yet. The first days count from the publication of the round, the others from the appeal. The form exists already.

| | |
|---|---|
| What | A refusal, or the end of a record |
| Where | [The form *Appeal*](https://github.com/beautifulrem/nomon/issues/new?template=appeal.yml). It is public. If your proof is a hole, use the [private form](../../SECURITY.md) |
| The answer | In the same issue: what was run again, on which commit, what came out, and the decision |
| What it could change | A wrong result would get a correction. A right result stays, whoever asks |

A new run of the task from the published files would decide, not an opinion. [The rehearsal](../support.md#a-rehearsed-appeal) shows one from beginning to end.

## Not reviewed yet

No lawyer has read this page. The [terms of the site](../terms.md) say what else you accept.
