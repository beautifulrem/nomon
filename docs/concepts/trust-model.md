# Trust model and limits

**Reader:** a sceptic. **Questions:** what is protected, whom do I have to trust, and what can go wrong today? **Owner:** Nomon maintainers. **Source:** `deploy/jail/`, `spec/`, the tests named here. **Review:** 2027-01-17.

Nomon lets strangers run code on other people's machines and is built to pay for the result. This page says what protects against that, and where you still depend on somebody.

## Protected, with a test

| Danger | What stops it | Test |
|---|---|---|
| A codec knows the tasks beforehand | Entries are fixed on chain before the tasks exist, and a later block hash draws them | `tests/test_tasks.py` |
| A codec restores something almost right | The SHA-256 of the whole result must match | `tests/test_first_texts.py` |
| Somebody copies an entry | It is sealed until its first tasks are drawn, and it names its hotkey | `tests/test_entries.py` |
| A lucky codec takes the record | A betting test bounds false records for a whole season | `tests/test_spec.py` |
| A codec reads files, the network or the clock | It can call five functions and no more, inside a jail of the operating system on Linux | `tests/test_jail.py` |
| A codec runs forever or fills the memory | Fuel, memory, output and module size are limited | `tests/test_runner.py` |
| A download points into our own network | Every address is checked, also after a redirect | `tests/test_fetch.py` |
| A package is read in two ways | One strict reader, which refuses what is ambiguous | `tests/test_tree.py` |
| Somebody borrows stake to steer | Three snapshots, and the smallest counts | `tests/test_steering_attacks.py` |

A test shows that a defence works against the attack that somebody thought of. None of these has met a real attacker yet.

## Whom you have to trust today

| Who | Can do alone | How you would see it | Ends when |
|---|---|---|---|
| The maintainer | Merge code, publish a release, change settings of the subnet | Git history, chain events, [who holds which key](../governance.md) | A second person has to approve |
| The first validator | Make the daily list. An update that it leaves out cannot be seen from the list alone | The hashes of the lists are on chain before the draw. Compare with the sources | The list no longer comes from one party |
| Upstream projects | Choose when to publish, or delete a file later | Two times and two hashes for each task | Never. Many projects share the risk |
| The chain and its nodes | Change how weights become money | Two nodes must agree on every value. A runtime that nobody here has checked raises an alert | Never |
| The engine that runs the modules | A bug there could let code out of the sandbox | The jail around it | Never |

Nobody, the maintainer included, can change a finished round without a trace. Its hash is in the next one.

## Why honest validators look like copiers

Each honest validator computes the same numbers, so all of them set the same weights. A tool that looks for copies flags exactly that. The difference is in time: each validator puts the hash of its own results on chain before it sees those of the others.

## Not protected

- **One team runs everything.** Until others take part, the checks between validators are checks between our own machines.
- **An aged farm of invented projects** can win tasks. The age rule makes it slow, not impossible ([measured](../../research/invented-projects/README.md)).
- **Specialists in turn.** Each beats only the one before. The best codec on average is not guaranteed.
- **Very deep recursion** can end well for one validator and overflow for another. Where it overflows, the task fails. A count of the calls would make it equal, but costs one of our codecs about 10% of its time ([measured](../../research/recursion/README.md)).
- **Small gains.** A real gain of 2% often ends unproven ([scoring](scoring.md)).
- **Nobody outside has reviewed this page.**

[What is not proven](../open.md) has the full list with dates. Report a hole [in private](../../SECURITY.md).
