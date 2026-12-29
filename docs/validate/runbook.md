# Failure runbook

**Reader:** an operator whose validator has a problem at night. **Questions:** what do I do first, what must I never do, and has anybody tried this? **Owner:** Nomon maintainers. **Source:** `nomon/outbox.py`, `docs/engine.md`, `spec/codes.py`. **Review:** 2027-01-17.

Doing nothing is safe for some hours: the chain keeps the last good weights. A hasty repair is what does harm.

| What you see | First step | Never | Tried |
|---|---|---|---|
| Weights are old | Read the chain back. Did it take the last call? | Send by hand before you have read | by test, `tests/test_outbox.py` |
| Another validator differs | Keep both job folders and run the job again. If it is the start line that differs, stop all code of miners | Take the majority's word | not yet |
| The round is late | See which job runs. Publish late, or let the round be void | Leave out a single entry | not yet |
| A probe of the jail failed | Stop the runner. Take the machine off the network. Change the hotkey from another machine | Run "just this one" without a jail | by test, `tests/test_jail.py` |
| A source changed its format | The domain pauses by itself (`T_FEW`) | Edit a list by hand | not yet |
| A drawn file is gone | Before the tasks are fixed, the next one takes its place (`T_GONE`). Afterwards nothing changes | Choose a replacement | by test, `tests/test_tasks.py` |
| The chain stands still, or has a new runtime | Wait. `deploy/check_subtensor_runtime.py` says whether we have checked the version | Send anything with an unknown runtime | not yet |
| The machine is lost | Start elsewhere from the public round files. Compare the hash of the record book before you send | Start two machines with one hotkey | not yet |
| A key was seen by somebody | Swap the hotkey. List what the old key has signed since | Wait and see | not yet |
| A wrong result is public | Publish a [notice](../incidents.md). Then [correct it](#when-a-correction-fits), as a new folder | Change the old folder | by test, `tests/test_corrections.py` |

*By test* means that a test plays the case. *Not yet* means that nobody has rehearsed it on a real validator.

## When a correction fits

A correction works out the rounds before some round *k* again, and *k* builds on it. It can start once every round before *k* is over and the newest weights among them are read back. That is the round before *k*, unless that one is void or missed. It has to be signed before the lists of *k* are due, 7,100 blocks after the cutoff of *k*.

- **On a normal day** the weights are read back about 4,300 blocks after that cutoff. This leaves about nine hours.
- **If the results of another validator are late**, the round before *k* is scored between block 6,325 and block 6,900. Then almost no time is left.
- **If the correction comes too late**, round *k* is void for everybody, because no list may build on the wrong line.

So try the correction the day before. If a validator is out, name a later round as *k*.

A pause that held then ([`pauses.toml`](../../pauses.toml)) holds in the corrected round as well: an entry in a paused domain waits there, and is judged in the first round after the pause.

1. Every validator installs the release whose `networks.toml` names the correction ([`formats.md`](../formats.md), section 9).
2. The day before, run `nomon correct --dry-run` as the user of the engine, with the options of `nomon engine`. It works in a copy and shows each row of the lists, results, evidence, records and weights that differs, for the rounds that are over by then. The engine may go on beside it, but not while it runs the jobs of a round: both would share the processor.
3. Once those weights are read back, stop the engine and run the same command without `--dry-run`. It shows the rows again and then writes all of them at once, or nothing if it is refused.
4. Start the engine. It publishes the new folders, the oldest first, as the publisher signs them. That takes two passes for each round. The new weights of a corrected round are never sent. Until round *k* pays, the publisher repeats the last weights that it sent, and those are still the wrong ones.
5. Check the new folder with `nomon verify`. Within the hour `nomon.public` puts it beside the wrong one, so that everybody can do the same.

## Look up a code

Every refusal has one [reason code](../reference/errors.md) with the next step. Those of the host begin with `I_`, those of the weights with `W_`.

## Tell somebody

[Open an issue](https://github.com/beautifulrem/nomon/issues/new?template=validator.yml). If somebody could use the problem, [report it in private](../../SECURITY.md) instead.
