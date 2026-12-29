# Domains and the question bank

**Reader:** a miner who chooses where to start. **Questions:** which kinds of update are tested, why does each have its weight, and where do the tasks come from? **Owner:** Nomon maintainers. **Source:** `rules.toml`, `research/domain-study/`. **Review:** 2027-01-17.

A **domain** is a kind of data for which one method works well. Each domain has its own record, its own holder and its own part of the emission. The **question bank** is not a stored list: it is whatever upstream projects publish after the cutoff.

<!-- begin domains -->
| Domain | Base weight | Start line | Sources | What it holds |
|---|---|---|---|---|
| native | 35% | in the repository | debian, pypi, github | Executables and libraries, with the packages around them: browsers, command-line tools, Debian packages, Python wheels with native code, container layers |
| android | 40% | in the repository | fdroid | Android apps: bytecode, resources and native libraries |
| weights | 25% | in the repository | huggingface, sn127 | AI model weights: fine-tunes against their base, and consecutive training checkpoints |
| **Sum** | **100%** |  |  |  |
<!-- end domains -->

*Planned* means that there is no start-line codec on `main` yet, so nobody can score against one.

## Why three

Five questions decided on 2026-12-23, with 199 pairs of real updates (the study (`research/domain-study/`)):

1. Does the domain need a skill of its own? If one method is best for two kinds of data, they are one domain.
2. Is there room for a better method?
3. Do enough independent publishers release updates? A round needs one project for each task.
4. Do the licences allow it?
5. Can an ordinary computer check it?

## Why these weights

The weights are a choice, not a measurement. They are the split that loses least under every assumption that the study could not check. The study (`research/domain-study/`) shows the other splits. Stakers can move a bounded part of it ([steering](steering.md)), and the base weights change only through a [proposal](../governance.md).

## From a release to a task

1. Recorders note each new version, with the time at which its source published it and the time at which we first saw it.
2. Only what came after the cutoff counts. The entries were fixed before.
3. A project counts once in a round, however many versions it publishes. It must have existed for a while, and only a few young projects may take part.
4. The hash of a later block orders the projects. The first that fit become the tasks ([question selection](../spec/question-selection.md)).
5. If too few projects are left, the domain pauses for this round. Evidence stays as it was.

## What one source alone means

Android has one source, F-Droid, which publishes every few days. A round without a new index has no Android tasks, by plan. AI weights are cut into pieces of a fixed size, because whole models are too large for one round. The place of the cut follows from the block hash. This domain does not run in every round: on four recorded days each draw found 10 to 16 usable tasks of the 24 that a round needs ([numbers](../spec/domains/weights.md#many-days-have-too-few-tasks)).
