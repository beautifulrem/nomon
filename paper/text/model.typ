#import "../style.typ": *

= Model and assumptions <sec-model>

== Roles

A *miner* writes a codec: a packer and an unpacker. A *validator* runs every codec on the tasks of a round and sets weights. A *staker* holds stake on the subnet and may say which kinds of updates it should favour. *Upstream* is anybody who publishes software or models that become tasks. The *owner* registered the subnet and controls its settings. In the first months the team is owner, first validator and author of the start line at once. @tab-threats lists what follows from that.

== The chain

Nomon runs on Bittensor @bittensordocs @rao2025. We use four services of the chain: ordered and finalized blocks, block hashes, a place for commitments, and weights that Yuma consensus combines into payments. A block takes about twelve seconds. A round lasts #n("p.round_blocks") blocks, which is #n("round.hours") hours. A season has #n("p.season_rounds") rounds, on testnet #n("season.test").

== The attacker

The attacker controls $N$ hotkeys, stake $S$ and $U$ upstream projects. It reads everything that is public, sees every codec as soon as it opens, and can run any amount of computation before it commits. It wants more pay than its real gains are worth, or it wants to move pay towards a domain in which it mines. The number of hotkeys is bounded only by the entries that a season admits, so many identities @douceur2002 are the normal case and no exception.

== Assumptions

#grid-table(
  [The six assumptions, and what breaks without each.],
  (0.3fr, 1.5fr, 1.3fr, 1.6fr),
  ([], [Assumption], [Threshold], [Without it]),
  (
    ([A1], [The chain finalizes, and nobody chooses the hash that orders the tasks], [No party can pick among block hashes], [A block author could try hashes until the draw suits its codec]),
    ([A2], [Honest validators hold the majority of the stake that sets weights], [More than half of that stake], [Weights no longer follow the published results; the results still show it]),
    ([A3], [Most selected projects are independent of the miners], [@tab-invented: no record from five projects younger than #n("p.young_project_days") days], [The attacker writes the exam]),
    ([A4], [Two codecs of equal strength share little noise within a round], [Estimated at #n("noise.round") of the variance at the highest, on Debian packages and Python wheels; no estimate for Android apps and AI weights; at #n("false.one") false records for one entry the stress case already breaks the bound], [Luck of one round looks like skill (@tab-false)]),
    ([A5], [SHA-256 is collision resistant @fips180], [No known collision], [A wrong file could pass as the right one]),
    ([A6], [The sandbox holds], [No escape], [A codec could read the answer, or take over the validator]),
  ),
) <tab-assumptions>

A4 is the weakest. The proof in @sec-record needs only that the expected saving of the next task, given all that was seen before, is at most the margin. A program that is truly no better satisfies that when tasks are independent. If a whole round favours one style of program, its tasks arrive together and the condition fails for all but the first of them.

= Codec interface and correctness <sec-codec>

== Tree stream

The unit of work is a tree: the files of a package with names, modes and links, written as one stream in one fixed order. The format is in `docs/formats.md` and the code in `spec/formats.py`. Archives are unpacked first, so a codec sees the content instead of the compressed container.

== Interface

*Definition (codec).* A codec is a pair of WebAssembly modules @haas2017 `pack` and `unpack` such that for a task with trees $o$ and $n$
$ "unpack"(o, "pack"(o, n)) = n . $
The equality is checked by the SHA-256 of the output. A codec that fails one task ends its entry, and a holder that fails one loses the record.

A module gets #n("p.guest_memory_bytes") bytes of memory at most and a budget of fuel that grows with the task. Fuel counts instructions, so the limit does not depend on the speed of the machine. The modules have no clock, no network, no files and no random numbers.

== Cost

*Definition (cost of a task).* The cost is the length of the patch, plus its framing, plus #n("p.unpacker_share_ppm") of the compressed unpacker, rounded up:
$ C = |"patch"| + |"framing"| + ceil(gamma dot |"zstd"("unpacker")|) . $
Without the last term a miner could hide data in the unpacker. The compressed unpacker may hold #n("unpacker.MiB") MiB at most. We use Zstandard @rfc8878 for it.

#grid-table(
  [Limits of one job.],
  (1.4fr, 1fr),
  ([Limit], [Value]),
  (
    ([Task, old plus new tree], [#n("p.max_task_bytes") bytes]),
    ([Memory of a module], [#n("p.guest_memory_bytes") bytes]),
    ([Fuel of the packer, fixed part], [#n("p.fuel_pack_fixed")]),
    ([Fuel of the packer, for each MiB], [#n("p.fuel_pack_per_mib")]),
    ([Fuel of the unpacker, fixed part], [#n("p.fuel_unpack_fixed")]),
    ([Fuel of the unpacker, for each MiB], [#n("p.fuel_unpack_per_mib")]),
    ([Packer module], [#n("p.max_packer_bytes") bytes]),
    ([Unpacker, compressed], [#n("p.max_unpacker_bytes") bytes]),
  ),
  numbers: (1,),
) <tab-limits>

== Determinism

Two honest validators must get the same bytes, or they would set different weights. The runner therefore fixes the engine version, refuses features whose result depends on the machine, and counts fuel. The rules use integers and exact fractions only. @sec-determinism has the measurements.
