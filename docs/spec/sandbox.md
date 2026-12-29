# Sandbox

**Reader:** someone who runs a stranger's code, or writes it. **Questions:** what can a module not do, where are its limits, and is the count the same everywhere? **Owner:** Nomon maintainers. **Source:** `runner/`, `nomon/jail.py`, `deploy/jail/`. **Review:** 2027-01-17.

A codec runs inside two walls. The first is the engine, Wasmtime, which gives a module five functions and nothing else. The second is a jail of the operating system around the engine, on Linux. If a bug opens the first wall, the second one holds.

## The engine

- One pinned release with a fixed list of features. A runner of another build runs no job.
- **Fuel** counts instructions with a table of our own, whose hash is part of the rules. So a new release of the engine does not change a score.
- NaN values have one form, and SIMD whose result may differ between processors is off.
- One module, one job, one process. Nothing is kept between jobs.

## The jail

No network, no user of the host, no capabilities, a read-only root, no swap, and an allow list of system calls. Before every job, `nomon-runner probe` tries to break out in eleven ways inside the same jail. If one attempt is not refused, no job runs. Set it up with `deploy/jail/setup.sh`.

Outside of Linux there is no jail. `nomon score` says so in every answer, and runs a stranger's codec there only with `--without-jail`.

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `sandbox.1` | Every probe is refused inside the jail | `tests/test_jail.py::test_probe_refuses_every_attempt_in_jail` |
| `sandbox.2` | Taking away any single protection is noticed | `tests/test_jail.py::test_removing_each_protection_in_turn_is_noticed_alone` |
| `sandbox.3` | A host without a jail refuses to run | `tests/test_jail.py::test_refuses_without_jail_when_host_has_no_jail` |
| `sandbox.4` | The jail changes neither output nor fuel | `tests/test_jail.py::test_hash_and_fuel_match_inside_and_outside_jail` |
| `sandbox.5` | The counts of functions, locals, tables and items are limited | `runner/tests/suite/check.rs::counts_are_limited_to_the_number_in_the_rules` |
| `sandbox.6` | The work that a module asks of the compiler is limited before it is compiled | `runner/tests/suite/check.rs::the_weight_of_a_function_and_of_a_module_is_limited` |
| `sandbox.7` | A run that outlasts the clock of the host is stopped | `runner/tests/suite/hostile.rs::a_run_that_outlasts_the_wall_clock_is_stopped` |
| `sandbox.8` | Every limit ends a job with its own code | `tests/test_score.py::test_every_limit_ends_with_its_code` |

## Numbers

*M* is the size of the old and the new tree together in MiB, rounded up. A packer gets `fuel_pack_fixed + fuel_pack_per_mib × M`, and an unpacker the same with its own two numbers.

<!-- begin rules-sandbox -->
| Parameter | Value | Unit |
|---|---|---|
| `guest_memory_bytes` | 1,073,741,824 | bytes |
| `max_stack_bytes` | 1,048,576 | bytes |
| `fuel_pack_fixed` | 792,000,000,000 | fuel for one job that packs, whatever its size |
| `fuel_pack_per_mib` | 1,820,000,000 | fuel for each MiB of old plus new tree, rounded up, beside the fixed part |
| `fuel_unpack_fixed` | 19,200,000,000 | fuel for one job that unpacks, whatever its size |
| `fuel_unpack_per_mib` | 370,000,000 | fuel for each MiB of old plus new tree, rounded up, beside the fixed part |
| `min_fuel_per_second` | 2,200,000,000 | fuel per second of the slowest machine that a round allows for; after that a job ends with I_TIMEOUT |
| `max_compile_seconds` | 240 | seconds; I_TIMEOUT after that |
<!-- end rules-sandbox -->

<!-- begin rules-module -->
| Parameter | Value | Unit |
|---|---|---|
| `max_functions` | 20,000 | functions in one module |
| `max_locals` | 1,000 | locals in one function, parameters included |
| `max_table_entries` | 10,000 | entries of the one table that is allowed |
| `max_items` | 1,000 | entries in each other section of a module |
| `max_function_weight` | 400,000 | bytes + width * steps + dear operators + values that calls move, of one function (docs/engine.md, section 3) |
| `max_module_weight` | 10,000,000 | sum over all functions |
<!-- end rules-module -->

The weight of a function is a product: its values times the places where control flow meets. The study (`research/runner/`) has the measurements behind it.

## The same everywhere

The jail study (`research/jail/`) and the score study (`research/score/`) ran the same jobs on x86-64 and arm64 and got the same bytes and the same fuel.

## Not solved

Very deep recursion can overflow the stack on one processor and not on another. It ends with `I_STACK`, is run again, and counts against the entry if it repeats. We tried a count of the calls that would make it equal everywhere. It costs one of our own codecs about 10% of its time, so there is none ([study](../../research/recursion/README.md)).
