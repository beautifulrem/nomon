# Question selection

**Reader:** someone who doubts that the questions were fresh. **Questions:** which updates may become tasks, how are they drawn, and how do I repeat a draw? **Owner:** Nomon maintainers. **Source:** `spec/tasks.py`, `rules.toml`. **Review:** 2027-01-17.

Tasks are drawn after the entries are fixed. Two people with the same list and the same block hash get the same tasks.

## The order of events

1. **Cutoff.** Entries are fixed.
2. **Collection.** Upstream projects publish. Our recorders note both times: that of the source, and that at which we saw it.
3. **The list closes.** Its hash goes on chain.
4. **The draw.** The hash of a later block orders the list. Nobody knew it when the list closed.
5. **Fetching** in that order. What cannot be used is passed over with a code, and the next one takes its place.

## The draw

```text
sha256("nomon:select:1\n" + block hash + "\n" + domain + "\n" + source + "\n" + project)
```

The block hash is written as 64 lower-case hex digits without `0x`. The smallest value comes first.

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `selection.1` | Both times and every earlier trace of the content lie after the cutoff, else `T_EARLY` | `tests/test_tasks.py::test_only_content_from_after_the_cutoff_counts` |
| `selection.2` | Of each project only the first candidate counts | `tests/test_tasks.py::test_one_project_one_candidate_the_first_one` |
| `selection.3` | The order follows the hash, not the order of the list | `tests/test_tasks.py::test_the_order_follows_the_hash_and_not_the_list` |
| `selection.4` | Without a block hash nothing is drawn | `tests/test_tasks.py::test_without_a_block_hash_nothing_is_drawn` |
| `selection.5` | A project has a least age, and young ones have few places | `tests/test_tasks.py::test_at_most_two_young_projects` |
| `selection.6` | Too few projects give no task at all: the domain is `insufficient` | `tests/test_tasks.py::test_few_projects_give_no_tasks_at_all` |
| `selection.7` | What is passed over uses up no limit | `tests/test_tasks.py::test_a_task_that_is_passed_over_uses_up_no_limit` |
| `selection.8` | One large task at most in all domains together | `tests/test_tasks.py::test_one_large_task_in_all_domains_together` |
| `selection.9` | The place of a piece of AI weights depends on the block | `tests/test_tasks.py::test_the_place_of_a_sample_depends_on_the_block` |
| `selection.10` | All models that a listed subnet accepted count as one project | `tests/test_tasks.py::test_a_listed_subnet_is_one_project_and_its_model_is_drawn` |

## Numbers

<!-- begin rules-selection -->
| Parameter | Value | Unit |
|---|---|---|
| `tasks_per_round` | 24 | tasks per domain, each from a different project |
| `project_min_days` | 90 | days |
| `young_project_days` | 365 | days |
| `young_projects_max` | 2 | tasks per domain and round from young projects |
| `source_max` | 12 | tasks per domain and round from one source, in a domain with at least source_max_from sources |
| `source_max_from` | 3 | sources that the rules list for the domain |
| `max_task_bytes` | 1,073,741,824 | bytes, old plus new tree |
| `large_task_bytes` | 268,435,456 | bytes, old plus new tree |
| `sample_bytes` | 8,388,608 | bytes of each side of a task in AI weights |
<!-- end rules-selection -->

## Repeat a draw

`order` and `fix` in `spec/tasks.py` are the two functions. They take `candidates.json`, the block hash and what each fetch gave. Recorded draws (`research/native-sources/`) of real lists and real blocks gave the same tasks on macOS arm64 and Linux x86-64. A published round gives both hashes in `round.json`.

## What this does not show

Whoever makes the list can leave an update out. The hash on chain proves that the list did not change later, not that it was complete ([trust model](../concepts/trust-model.md)).
