# Wiki

**Reader:** somebody who wants to know why. **Questions:** why is it built this way, what was measured, and what did not work? **Owner:** Nomon maintainers. **Source:** `website/pages.json`, `research/studies.toml`. **Review:** 2027-01-17.

The documentation says what is true and what to do. The wiki says why, what we learned and what failed.

<!-- begin wiki-map -->
| Page | Answers |
|---|---|
| [Native binaries and packages](native.md) | why does a small change of the source move so many bytes, and what do the package formats add? |
| [Android bytecode](android.md) | why does one new string change a whole app, and how much does it help to undo that? |
| [AI weights](weights.md) | why is a fine-tune close to its parent, when is a patch large, and which tools were compared? |
| [Methods](methods.md) | which ideas make patches small, and how can I try each in a minute? |
| [Tools and reading](tools.md) | which tools make patches, what can I learn from each, and what should I read first? |
| [Attacks](attacks.md) | which attacks did we play, what did they bring, and what remains possible? |
| [Noise and the record rule](record-rule.md) | why is 'two percent better, three times' not enough, and how long does a real gain take? |
| [Compared with others](compared.md) | who else pays for compression or lets stake vote, and what is different here? |
| [Experiments and failures](studies.md) | what was studied, on what data, can I repeat it, and what did not work? |
| [Project history](history.md) | when was what built, and which results come from the prototype? |
<!-- end wiki-map -->

## Labels of evidence

A number on these pages carries one of these words, or stands in a table that does.

| Word | Means |
|---|---|
| measured | We ran it on real data. The study names the data and the command |
| simulated | A program played it. The result is as good as its assumptions |
| archived | Measured for the prototype before this repository, and not repeated |
| read | Somebody else published it. The page names who and when |
| assumed | Our own judgement |

## Keep it alive

Each page has a review date. A page that misses two reviews leaves the list. Errors and additions: [open an issue](https://github.com/beautifulrem/nomon/issues/new/choose) or read [how to contribute](../../CONTRIBUTING.md).
