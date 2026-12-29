# Recorded replies

The two command outputs in [judges](judges) belong to the judging guide. Step 3 of the [quickstart](../../docs/quickstart.md) scores the three Debian updates below. The test in step 4 also uses both builds of sniproxy.

Small pieces of real replies, for the tests of the recorders. Names and addresses of people, long texts and fields that no test needs were cut out; nothing else was changed. The tests build whole replies from them (a compressed index, its hash, a signed file) and say so where they invent something.

| Folder | From | Read on |
|---|---|---|
| `databases` | not a reply: the engine's own database in the middle of a round, one file for each version of its schema, written by `tests/old_database.py` with invented tasks and test keys (STO-02) | 2026-12-27 |
| `debian` | `dists/sid` at deb.debian.org and `dists/buildd-unstable` at incoming.debian.org: the head of each `InRelease` with the hashes of the lists we use, and the paragraphs of six source packages | 2026-12-24 |
| `debian/sniproxy*.deb` | Two unchanged arm64 builds from `pool/main/s/sniproxy/` at deb.debian.org. Their notices list BSD-2-Clause and FSFULLR. The latter is outside the task licence list, so these packages serve as local codec fixtures only. | 2026-12-25 |
| `debian/librust-*.deb` | Three unchanged arm64 updates from Debian main. See the file hashes below. | 2026-12-25 |
| `fdroid` | `index-v2.json` at f-droid.org: four apps with all their versions | 2026-12-24 |
| `firefox` | not a reply: small stand-ins for two releases of the shape that archive.mozilla.org has, signed with a key made for the test | 2026-12-26 |
| `formats` | not a reply: one example of each file format and version, `<name>-<version>.json`, made from the test vectors. Nothing here ever changes; a new version adds a file (API-06) | 2026-12-27 |
| `github` | the newest releases of four projects at api.github.com, each with the file for arm64 Linux and one other file | 2026-12-24 |
| `huggingface` | the list of models by last change, and for two of them page, files with commits, and base model at huggingface.co. The accounts called `example`, `example-one` and `example-two` are real entries under invented names | 2026-12-24 |
| `pypi` | the index at pypi.org at two moments 80 minutes apart, cut down to three projects that changed in between; the file lists of the three; and the pages of the two new versions that have a wheel for arm64 Linux, with licence, addresses and the upload time of each file. `late.json`: the entry of one project in the index and its file list, read in the same minute, seven hours after the index first named the change. The file list still carries the number of the change before | 2026-12-24, 2026-12-25 |
| `sn127` | block number, time and two commitments of subnet 127 from the state of the chain; the files of both models and of their parents at huggingface.co. The account of both models is called `example` here, also in the commitments. `accepted` has the two hashes of these commitments in the form of the subnet's public list | 2026-12-24 |

## Debian updates for the quickstart

The recorder saw these files on 2026-12-25 UTC. We downloaded both sides on 2026-12-26 UTC and checked the sizes and hashes against that record. Append each path to `https://deb.debian.org/debian/pool/main/r/` to get the original address. Use the local copy if the mirror has retired a build.

| Path | Bytes | SHA-256 | Licence |
|---|---:|---|---|
| `rust-atty/librust-atty-dev_0.2.14-3+b1_arm64.deb` | 8,300 | `781b22970b3140885f5fbf6bb81174b045a0fe8b8fc47562ed4e98a36e938491` | MIT |
| `rust-atty/librust-atty-dev_0.2.14-4_arm64.deb` | 8,052 | `885ca2e3cabb5b0da5e0ade80d7cd05e88583466654bf6e1a1629eca546a33a3` | MIT |
| `rust-getch/librust-getch-dev_0.3.1-1+b2_arm64.deb` | 3,728 | `f0ac4fbd062250628b16d128a89952bde48cd63ed1f6ce3a21b3da37d173d70f` | Apache-2.0 |
| `rust-getch/librust-getch-dev_0.3.1-2_arm64.deb` | 3,620 | `6233eb83a1b2d5fb9975991ad47164c5a20cc1154dcff4b98ef8e696c07477f0` | Apache-2.0 |
| `rust-process-alive/librust-process-alive-dev_0.2.0-1_arm64.deb` | 6,840 | `82521240c3b84390f3360f28ba30eaec2af2b8cbd200522f9941ed93f0a684f1` | MIT |
| `rust-process-alive/librust-process-alive-dev_0.2.0-2_arm64.deb` | 6,652 | `424d1435eb0f2f0bc57fa35ab745b53200659fa990ea63b1807f56bfc1967db4` | MIT |

Each archive keeps the upstream and packaging notices under `usr/share/doc/<package>/copyright`. The atty and process-alive packages include the MIT text. The getch packages refer to the Apache License 2.0, included in [LICENSE](../../LICENSE). Keep those notices and licence texts with any copy.
