# Checking the round, record book and publisher

Run `uv run --locked python -m model` from the checkout. The same check runs in
`uv run --locked pytest -q tests/test_model.py`. It uses Python, the executable
rules and the published test harness. It needs no wallet, node or solver.

| Count | Value |
| --- | ---: |
| Search bound (validator processes, entries, decisions) | 3, 3, 3 |
| Input histories and terminal states | 216 |
| Reachable states | 81,203,717,274 |
| Directed transitions, including crashes, recoveries and retries | 658,463,176,376 |
| Local states with two open outboxes, including completed rows | 512 |
| Internal edges of that local graph | 1,408 |
| Functions checked in the specification | 121 |

## What is finite

Each initial state includes one immutable three-letter input word. All six
letters are possible independently in every position. `good` supplies the
usual tasks, `few` supplies none, `void` misses the list deadline, `fail`
makes the holder unstable, `remove` disqualifies the oldest predecessor
(or the holder) and `leave` drops the holder from registration at planning.
With no paid line the target is A. The model checks all 216 words, including
successive voids. The counts include the word even before it has been read.
There is no synthetic edge for choosing it.

Three sealed commitments are in the pipeline at the first decision. A, B and
C were submitted one cutoff apart. The fixed setup runs the seal using
`tests/world.py`. Their fixture costs are 740000, 510000 and 340000 bytes
against 1000000. Native has the tasks, the other domains are vacant.
Mechanism 1 has one steering step towards native. These are test inputs.
A common verified list fixes tasks and results. A mismatch resolved as
unstable is represented by the resulting refusal. Validators 1 and 2 can
each miss a file and replay the archive of validator 0 after publication.

One step is one durable transaction or one external event. A validator can
crash between any two steps, even immediately after recovery. A crash inside
an atomic write has either adjacent state. The order is open, collect, check
lists, select tasks, start jobs, finish results, commit the hash, exchange,
score, publish, weigh. Exchange waits for every commitment or recorded miss.
Scoring appends evidence and records atomically. Each validator advances
independently after both confirmations or a void. A void preserves the
last book and creates no new obligation.

There is one due update per scored round, validator and mechanism. The outbox
writes the plan and then the sending state before submission. `sent` still
has sending on disk. Either state restarts in unknown. The chain can include,
expire or finalize a call while its sender is down. Only finalized absence
after expiry lets the sender retry. A confirmed row requires one landing and
a matching read of weights, directly or after a pending commit and reveal.
Each payload and receipt names the immutable plan by mechanism within its
validator and round. A later round has a fresh pair even for identical weights.

The bound covers every schedule in this finite protocol. It assumes atomic
storage, honest common inputs, a replay source and finality. It abstracts
individual jobs inside a batch, prefetch of future lists, block times and
refreshes between rounds. It cannot establish that a database, network,
codec or chain implements these assumptions.

## Why the search is complete

1. For each input prefix, `contest.py` runs `needed` and `step`. Two cold
   replays reorder results. All three must give identical journal rows,
   evidence, state and plans. By induction a validator's durable data are
   exactly the prefix at its last completed score. A crash preserves it.
   Validators at different heights agree on their common prefix. This
   proves agreement in each reachable phase, including after replay.
   Only the void bits affect control. Reusing a control graph for words
   with the same bits preserves every edge, with plan references renamed
   and checked against the corresponding prefix.
2. `protocol.py` explores the two outboxes together, including their shared
   crash bit. A regular phase has two local states and two internal edges.
   A finished validator has one state and no edges. In each phase every
   local state is reachable from its entry, and every state can reach its
   unique exit source. Reverse reachability checks the latter for publication.
3. The outer BFS keeps **all three names**. A block is a tuple of durable
   phases and round numbers. Peer guards read only these labels. Thus an
   internal move leaves every peer guard unchanged. Starting from a block
   entry, each coordinate can independently reach every local state. An
   enabled exit changes only its own coordinate and enters the next phase
   at its initial state. Induction gives the entire Cartesian product of
   each visited block. Conversely each concrete edge is internal or one of
   the enumerated exits. This is a weak bisimulation for phase changes
   after hiding internal moves. The internal safety checks run before hiding.
4. For block size W and local size N, each local internal edge and each
   enabled exit has exactly W/N contexts. Summing those contributions counts
   concrete edges once. Tests compare against direct enumeration for a
   single publisher and for all three processes in a void round.
5. Reverse reachability from the terminal covers every block. Removing crash
   and expiry edges leaves acyclic local graphs, and the phase graph is
   acyclic. Hence every maximal run terminates if crashes and expiries
   eventually stop. Without that assumption a sender can retry forever.

For each book row the checker verifies the hash link and replays the line.
Uncovered credit is the maximum over suffixes of spent credit less the
proven gains strictly above the first codec of the suffix, floored at zero.
This expands the recurrence in `already_paid`. A grant cannot overlap that
debt or an earlier grant to the same holder, or exceed remaining start-line
credit. Losing a holder releases only its unspent balance. Removing a beaten
predecessor releases nothing. Each positive grant and each end is checked
against the change in the total. Paid shares plus the owner's burn sum to
one million ppm separately for both plans before quantization.

## Integer certificates

`bounds.py` enumerates the source functions and division expressions, runs
the published vectors and requires a return event for every function,
including private methods and nested functions. Coverage checks for missed
code. The range arguments use the valid input contracts below.

- `params`, `codes` and the nonnumeric helpers select or transport values.
  `formats` checks the closed JSON interval from −(2^53−1) to 2^53−1,
  its neighbours, numeric text and decimal strings up to 1000 digits.
  All schema lists used for modular indexing have positive length.
- `entries`, `tasks` and the steering clock use nonnegative sizes, ordered
  times and rounds whose last required block fits. The check uses the first
  and last complete periods, positive clock divisors and the maximum batch.
  A sample divides only after rejecting a nonpositive number of positions.
- `cost` is monotone in each byte count. The check takes every corner up to
  the task limit for patch and framing and the module limit for the unpacker.
  Positive costs bound the saving numerator. Doubling the smaller operand
  stops below twice the larger and leaves a credit argument at most half.
- `records` checks every margin and bet at both extrema. With multiplier
  numerator at most F and denominator D, after t updates wealth is at most
  `ONE * (F/D)^t`. Cross multiplication checks even the seal, term, wait
  and growth together. A mean and a peak obey the same bound. Entry counts,
  retries, book length and debt transfers use the stated three-entry bound.
- `rewards` bounds every power and partial sum at the maximum saving.
  Multiplication by a decay below unity and flooring cannot increase mass.
  The denominator for shares is at least the full level and the sum of mass.
  A dry cut multiplies at most one million ppm by at most one million
  and divides by one million. Rounding down leaves the difference vacant.
- `steering` normalizes against positive stake and spread. A rise correction
  divides only for positive excess, which cannot exceed total rises. Rounding
  deductions up covers the excess. `weights` floors nonnegative contributions
  whose sum is at most the budget. The owner receives the exact remainder.
  Monotonicity in a component at fixed maximum reduces chain rounding to
  endpoints for every u16 maximum. The full normalized u16 row is also tested.

Python intentionally uses wide integers for wealth (one already equals
2^64), hash reduction, exact stake fractions, decay and products before
division. A port needs wide intermediates there. The checks cover fixed-width
boundaries and serialized results under these contracts. They make no claim
about arbitrary calls outside the protocol or unlimited history.

## Shortest witnesses

The command prints every action of each trace. Ordinary BFS on individual
states stops at the first violation. Each occurs in the first good round.
No later input is needed. A void cannot trigger a fault and adds steps.

- **Lost weight, 21 steps.** Both peers miss. Validator 0 publishes, plans
  mechanism 0, prepares and crashes. Broken recovery confirms an absent call.
- **Double payment, 18 steps.** Both peers miss. Validator 0 scores, crashes
  and replays its grant on recovery. The same 216913 ppm segment appears twice.
- **Early read, 12 steps.** Validator 0 commits. Validator 1 finishes its
  results and reads the peer before committing its own hash.
