# Evidence bundle

**Reader:** someone who wants to check a round without asking us. **Questions:** what is published, how do the files hang together, and what can I check from them? **Owner:** Nomon maintainers. **Source:** `spec/formats.py`, `docs/formats.md`. **Review:** 2027-01-17.

A round is a folder of static files. [Formats, section 5](../formats.md#5-round-files) has every key, and [schemas](../reference/schemas.md) has the types.

## How the files hang together

- `round.json` names the hash of every other file, of the rules and of `spec/`. The validator signs its hash.
- `round.json` names the hash of the folder before it. So a change in an old round breaks every later one.
- `records.json` is a chain of its own: each row names the hash of the row before.
- `measured.json` has times and memory. They differ between machines and are never compared.
- `chain.json` comes later, when the weights have been read back. The next round fixes its hash.

## What you can check from it

| From | You can recompute | Trust that is left |
|---|---|---|
| `candidates.json` and the block hash | which tasks were drawn | that the list was complete |
| `results.json` | evidence, records, credit, weights | that the results are true |
| the bundles and the original files | the results themselves | the engine that runs the modules |
| `stakes.json` and `preferences.json` | the claims of the stakers | the state of the chain at three blocks |
| `weights.json` and the chain | that the chain shows the planned vector | none beyond the chain |

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `evidence.1` | Each file has exactly the keys of the documentation | `tests/test_formats.py::test_every_file_of_a_round_has_the_keys_of_the_documentation` |
| `evidence.2` | A value has one form only: sorted keys, no spaces, whole numbers | `tests/test_formats.py::test_canonical_json_has_exactly_one_form` |
| `evidence.3` | A hash of one kind of file is not accepted for another | `tests/test_formats.py::test_a_hash_belongs_to_one_type_of_object` |
| `evidence.4` | Round, record and receipt name the hashes of rules and `spec/` | `tests/test_formats.py::test_round_record_and_receipt_carry_hashes_of_rules_and_spec` |
| `evidence.5` | The record book is a chain | `tests/test_records.py::test_the_book_is_a_chain_and_says_who_is_to_beat_and_paid` |
| `evidence.6` | Lists are sorted and have no line twice | `tests/test_formats.py::test_lists_are_sorted_and_have_no_line_twice` |
| `evidence.7` | Size is checked before anything is parsed | `tests/test_formats.py::test_size_is_checked_before_parsing` |

## Corrections

A published folder never changes. A correction is a new folder whose `corrects` names the old one. Both stay.
