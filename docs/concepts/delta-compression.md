# Delta compression

**Reader:** someone who is new to compression. **Questions:** what is a patch, why is it small, and what makes one codec better than another? **Owner:** Nomon maintainers. **Source:** `research/domain-study/`, `research/paper_numbers.py`. **Review:** 2027-01-17.

You have version 1 of a file, and version 2 is out. Most of version 2 is already on your disk. A **patch** holds only what your computer cannot work out from version 1. A program that makes patches and applies them is a **codec**: the *packer* reads both versions and writes the patch, and the *unpacker* rebuilds version 2 from version 1 and the patch.

## A real example

Two releases of the AI model SmolLM2-135M, the base and its fine-tuned version. This command prints how many bytes each method needs for the second one:

<!-- run -->
```sh
uv run --locked python research/paper_numbers.py bars
```

```text
| new | 269060552 | 269.1 | 100 |
| zstd | 210438270 | 210.4 | 78 |
| BitX | 153096576 | 153.1 | 57 |
| ordered | 140702192 | 140.7 | 52 |
```

The first line is the whole file. `zstd` packs it without looking at version 1. `BitX` and *ordered differences* look at version 1, and understand that the bytes are numbers.

## Where the bytes go

A patch has three kinds of content:

- **Copies.** "Take 4,000 bytes from place X of the old file." Cheap, if a long piece did not change.
- **Corrections.** "The same piece, but these numbers moved by 16." When a function in a program grows, every address behind it shifts. A codec that knows what an address is writes the shift once. One that does not writes thousands of small changes.
- **New content.** What was never there has to be sent.

A good codec finds more copies, predicts more corrections, and then writes both with few bits. So a method that is strong for programs can be weak for AI weights. That is why there are [three domains](domains.md).

## What Nomon adds to the size

- **The unpacker costs something.** Otherwise a codec could hide data in it. Each task pays a fixed share of its compressed size ([scoring](scoring.md)).
- **Every byte must be right.** One wrong byte in the result is worth nothing, however small the patch is.
- **What counts is the content.** For a package we compare what is inside, unpacked to one stream of bytes ([formats](../formats.md#4-tree-stream)). So a smaller patch here is not yet a smaller download of the same package file.

The [native start line](../../codecs/start/native/README.md) and the [sample codec](../../codecs/template/README.md) are two codecs to read. You can [damage a real patch in the browser](../../website/src/try.html).
