# Domain: AI weights

**Reader:** a miner who works on AI models. **Questions:** which models become a task, which bytes of them does the codec see, and what does a real task look like? **Owner:** Nomon maintainers. **Source:** `nomon/sources/weights.py`, `sources/`, `rules.toml`. **Review:** 2027-01-17.

Fine-tuned models against the model that they were tuned from. A task is one piece of 8 MiB, not a whole model.

## Where the files come from

| Source | The new side | The old side | One project is |
|---|---|---|---|
| Hugging Face | A model whose weight files changed, and that names exactly one base model as its parent | The base model that it names | the account that published it |
| Subnet 127 | A model that the validators of that subnet accepted | The parent that its owners fixed for the pool | the whole subnet, whoever published the model |

Only these files count: `model.safetensors`, or its numbered parts, at the top of the repository. A model behind a request form, an adapter such as LoRA, and a model that names several parents are left out. Both sides need one licence each from the open list `weights_licences` in the [parameters](../../reference/parameters.md).

The hash of a whole weight file is the one that Hugging Face states. Nobody downloads the whole file to check it, so a receipt marks it `stated`. The bytes of the piece are hashed by each validator.

## What the codec sees

1. Read the headers of both sides. Keep the tensors that agree in name, shape and type, where the type is `BF16`, `F16` or `F32`. One leading `model.` in a name does not count.
2. Keep the type with the most bytes. Put its tensors one after the other, in the byte order of their names. Now both sides are streams of equal length.
3. The hash of the block that draws the tasks gives the place of the piece. So nobody knows the place before.
4. Cut the same 8,388,608 bytes out of both streams. Each side becomes a [tree](../../formats.md#4-tree-stream) with one file, named `bf16`, `f16` or `f32`.

A codec therefore sees numbers without a header. The name of the file is their type, and it learns neither the names nor the shapes of the tensors. The piece can begin and end inside a tensor.

A model with fewer matching bytes than one piece is passed over with `T_SIZE`. If the two pieces are equal, it is passed over with `T_SAME`. That happens: a tuned model can leave many tensors as they were.

## Many days have too few tasks

A round needs 24 usable tasks in a domain. With fewer the domain is `insufficient`: it gets no task, and no entry gains evidence. We drew the tasks of four recorded days, 2026-12-24 to 12-27, three times each with different seeds. **Each draw had 10 to 16 usable tasks, so this domain would not have run on any of these days.** This was measured with the draw of rules version 1. The first day was recorded from 11:42 UTC on. The [study](../../../research/weights-supply/README.md) has the counts for each day.

- The piece often lies in a part that the tuning did not change (`T_SAME`).
- Many models have fewer matching bytes than one piece, for example because their number type changed (`T_SIZE`).
- Only two tasks of a round may come from projects under a year old. Many publishers are younger.

So do not count on AI weights in each round. We are looking for a remedy, and it would need a change of the rules.

## One worked task

`AImused/r-e40031085a2111fc2a32`, submitted to subnet 127, against its parent `Qwen/Qwen3.5-4B`. The matching tensors have 9,078,523,392 bytes of `bf16` on each side. This computes the place of the piece from the block hash:

<!-- run -->
```sh
uv run --locked python - <<'EOF'
from spec.params import load
from spec.tasks import sample_offset

block_hash = "116975db5fd0d3685bdf7d929e72cb764d43e3696e4bb1280644d88019f357ba"
revision = "51dc9fa997e4f6dc5622629e76aea03316859384"
print(sample_offset(block_hash, "sn127", revision, 9_078_523_392, load("testnet")))
EOF
```

```text
5721384520
```

At this place lies a part of the tensor `language_model.layers.26.mlp.up_proj.weight`. What came out:

| | SHA-256 |
|---|---|
| Old piece | `9b18e09beb7dab6f60a758200ef9ca77a7089945c794848fcb8366ebb3c00d60` |
| New piece | `bc6d6a204d07c816f16b1be03820a00d89d18c03ed22ab398dad342277f6d4ab` |
| Old tree | `be6fb87c040ea780ec5ed63c6270c5d60bae5260a00d44f98b2d9bf011e038c3` |
| New tree | `d738161b3e1904482b8b8da6ef8bc22f09d2f3afb605c6aed967b7a6150538c4` |

A Mac on arm64 and a Linux machine on x86-64 cut the same bytes. `research/weights-sources/` has every address, every range and both results. Its script fetches the pieces again, without the rest of the models.

## Rules

| Rule | What must hold | Test |
|---|---|---|
| `weights.1` | The same block gives the same piece, also from tensors that lie in several files | `tests/test_weights_sources.py::test_sample_cuts_matching_tensors_across_shards_deterministically` |
| `weights.2` | Tensors of another shape do not match, also with equal length | `tests/test_weights_sources.py::test_sample_rejects_mismatched_tensor_shapes_with_equal_byte_length` |
| `weights.3` | Too few matching bytes give `T_SIZE` | `tests/test_weights_sources.py::test_sample_below_sample_bytes_is_refused_with_t_size` |
| `weights.4` | A licence outside the open list is refused | `tests/test_weights_sources.py::test_weights_licence_must_be_on_weights_open_list` |
| `weights.5` | A model that subnet 127 accepted counts for that subnet, whichever source found it | `tests/test_weights_sources.py::test_tsk10_accepted_model_is_assigned_to_subnet_whichever_account_or_source_found_it` |
| `weights.6` | The old side of such a model is the fixed parent | `tests/test_weights_sources.py::test_tsk10_old_side_is_the_fixed_parent_of_the_subnet` |
| `weights.7` | If the Hub is busy and gives no other file either, the draw stops and no model is passed over. If only the files of this model do not come, it is passed over with `T_GONE` | `tests/test_weights_sources.py::test_a_busy_hub_stops_the_draw_and_does_not_pass_the_model_over` |

## The start line

A codec of ours that reads the bytes as numbers: `codecs/start/weights`. [Baselines](../../reference/baselines.md) has its hashes, and [the wiki](../../wiki/weights.md) says why a tuned model stays close to its parent.
