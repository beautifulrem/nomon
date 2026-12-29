# Thin line: round 1 on testnet (WP-11)

One Debian update went the whole way once, from the download to two weight vectors that were read back from testnet 772. `round-1/` holds the public files of that round, with the signatures of the validator. Two commands check it. Neither needs a wallet.

## Check it

```sh
(cd runner && cargo build --release --locked)
uv run --locked research/thin-line/recompute.py ../thin-line-work
uv run --locked research/thin-line/read_weights.py
```

`recompute.py` builds our codec from its source and takes the two Debian packages from `snapshot.debian.org` by their SHA-256. It unpacks them, makes and applies the patch, and compares the results with the signed files. Exit code 0 means:

- **Computed again and equal:** both trees and their licence, the patch, the fuel of packer and unpacker, the restored output, the cost, the weight plans and the two vectors. The stored rows from the chain have to be these vectors.
- **Only held to signed hashes:** the list of candidates, the list of bundles, and the update that was passed over before this task. The draw and the licence check that refused that update are not repeated.

 The first run downloads the tools of [the codec](../../codecs/start/native/README.md) and the packages; after that it works offline on the same folder.

`read_weights.py` asks each endpoint of `networks.toml` alone, at the two blocks of `round-1/chain.json`, and compares the hash of the block, the row and the key that holds UID 0. Exit code 0 means that all of them are equal, 1 that an endpoint says something else, and 75 that none answered.

`tests/test_thin.py::test_the_stored_round_gives_its_two_burned_vectors_again` checks the same files without the packages and without the codec run. It also changes each file but `manifest.json` in one place and expects a refusal. The manifest belongs to the bundle, which only `recompute.py` reads.

## What the round is

| | |
|---|---|
| Task | mp3diags 1.5.01-2+b6 to 1.5.01-2+b7 for arm64, drawn by the hash of block 8,748,700; the first update of the draw was refused by the licence check |
| Cost | patch 44,129 bytes + 989 for the size of the unpacker = 45,118 bytes |
| Codec | our own start codec, in no miner's name |
| Record book | empty |
| Digest of the receipt | `3aa31cd51180720985fc8a5a47be95e3f2a6e2902ffde2cf63a50058765c0e99` |

| Mechanism | Sent in | Hash of the call | Revealed in | Read back at | Row of UID 1 | Label |
|---|---|---|---|---|---|---|
| 0 | 8752722-0006 | `0x9728840202f666628a6b8f458305571f683dab8ffa967f4e69cdfeee37f7eb0b` | 8,752,882 | 8,752,886 | `[[0, 65535]]` | burned |
| 1 | 8752736-0006 | `0x205b7116f3b8b1334a56a8648f58f828ff13b616a53c6e737828bdb57ad8bd40` | 8,752,882 | 8,752,917 | `[[0, 65535]]` | burned |

UID 0 is the key of the owner of the subnet. Weight for it is burned.

## What the round is not

- It proves no improvement. One task cannot, so no record was set and nobody was paid.
- It is not one of the daily rounds, and no miner took part.
- That a miner with a record gets a weight in the same way was shown only on a local chain, with a **labelled test** record. It is not in these files.
- The runs behind it were all ours. Nobody outside the team has repeated it yet.

## After version 1 of the rules

The round belongs to version 1: its receipt names the hashes of `rules/1.toml` and of `spec/` as `rules/frozen.json` keeps them for that version. The code of an older `spec/` is not kept beside a newer one. So from version 2 on:

- **Still checked with the newest code:** the signatures, the hashes of the files, the version of the rules, and the weights on chain with `read_weights.py`.
- **Computed again only with the code of version 1.** In a clone with the whole history: `git checkout $(git log --diff-filter=A --format=%H -- research/thin-line/recompute.py)`, then the commands above. The test without the packages is skipped under other rules and says why.

The packages are free software under the GPL and the LGPL and are not stored here.
