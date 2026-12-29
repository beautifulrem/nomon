# Codec interface

**Reader:** someone who writes a codec without our library. **Questions:** what must a module export, what may it import, and what does each call cost? **Owner:** Nomon maintainers. **Source:** `runner/src/host.rs`, `runner/fuel.json`. **Review:** 2027-01-17.

An entry has two WebAssembly modules with the same small interface.

| | `pack.wasm` | `unpack.wasm` |
|---|---|---|
| Input 0 | old tree | old tree |
| Input 1 | new tree | patch |
| Output | patch | new tree |

A module exports `memory` and `nomon_run() -> i32`. It returns 0 when it is done. Any other number is its own error, and the task counts as failed.

## The five imports

All are in the module `nomon`. There are no others: no files, clock, randomness, environment or network.

| Function | Does |
|---|---|
| `input_len(input: i32) -> i64` | Size of an input in bytes |
| `read(input: i32, offset: i64, ptr: i32, len: i32) -> i32` | Copies bytes in, returns how many |
| `write(ptr: i32, len: i32)` | Appends to the output |
| `output_len() -> i64` | Bytes written so far |
| `read_output(offset: i64, ptr: i32, len: i32) -> i32` | Reads back its own output |

## Order inside a call

1. An input other than 0 or 1, a negative offset or length, or a range outside of `memory` ends the run with `X_BAD_CALL`.
2. A read behind the end returns 0. A read across the end returns what is there.
3. The call is charged: 100 fuel, plus 1 for each byte that it moves. If that is more than what is left, the run ends with `X_FUEL` before anything is copied.
4. `write` compares with the output limit before it copies. Above it, the run ends with `X_OUTPUT`.

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `codec.1` | Only these five functions can be imported | `runner/tests/suite/check.rs::only_our_five_functions_can_be_imported` |
| `codec.2` | Both exports are there with their types | `runner/tests/suite/check.rs::both_exports_are_needed_with_their_types` |
| `codec.3` | A feature outside of the list is refused: threads, 64-bit memory, several memories, garbage collection, exceptions, relaxed SIMD | `runner/tests/suite/check.rs::features_outside_the_list_are_refused` |
| `codec.4` | The fuel limit is exact to one unit | `runner/tests/suite/run.rs::the_fuel_limit_is_exact` |
| `codec.5` | A packer can leave nothing for the unpacker but the patch | `runner/tests/suite/hostile.rs::a_packer_cannot_leave_data_for_the_unpacker` |
| `codec.6` | Reads past the input and the bits of a NaN are the same on every machine | `runner/tests/suite/hostile.rs::reads_past_the_input_and_nan_bits_are_the_same_everywhere` |
| `codec.7` | Each forbidden act ends with its own code | `runner/tests/suite/hostile.rs::every_hostile_run_ends_with_its_code` |

## Test your module

The [hostile modules](../../codecs/hostile) and the [sample](../../codecs/template) are the conformance suite: the runner accepts the sample and ends each hostile module with its code. `nomon score` runs the same checks on your bundle ([test in the sandbox](../mine/test-locally.md)).
