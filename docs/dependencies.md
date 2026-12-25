# Dependencies

Every package and program that we chose ourselves, with its licence, who added it and why. `tests/test_dependencies.py` fails if one is missing here, or stands here without being used. What these bring along is in the lock files, each with a hash; `deploy/check.sh dependencies` searches all of them for known holes and unwanted licences.

A new one needs a job that a few lines of our own cannot do, a licence that `deploy/check.sh` accepts, and its line here in the same commit.

## pyproject.toml

| Name | Licence | Added | Why |
|---|---|---|---|
| bittensor | Apache-2.0 | 2026-12-24, beautifulrem | reads the chain, and encodes and signs what we send there; the SDK of the makers of the chain |
| pytest | MIT | 2026-12-23, beautifulrem | runs the tests |
| ruff | MIT | 2026-12-23, beautifulrem | finds common mistakes and keeps one format |
| ty | MIT | 2026-12-24, beautifulrem | checks types; from the makers of uv and ruff, so no further publisher to trust |
| uv_build | MIT or Apache-2.0 | 2026-12-25, beautifulrem | builds the package, so that `nomon` is a command; it comes with uv and brings nothing along |

## Python and Rust

`.python-version` and `rust-toolchain.toml` name one exact version each.

| Name | Licence | Added | Why |
|---|---|---|---|
| python | PSF-2.0 | 2026-12-23, beautifulrem | the rules, the engine and the checks are written in it. 3.14.11 or later: before that, `http.client` accepts a malformed length of a reply (CVE-2026-103995), and `nomon/fetch.py` reads replies from hosts that strangers choose. `requires-python` in `pyproject.toml` names the same version, so an installer that does not read `.python-version` refuses an older Python too |
| rust | MIT or Apache-2.0 | 2026-12-24, beautifulrem | compiles the runner and our own codecs. One version for all, because the hash of a module depends on the compiler |

## mise.toml

Programs for the checks. We run them and ship none of them, so their licences do not reach our code.

| Name | Licence | Added | Why |
|---|---|---|---|
| uv | MIT or Apache-2.0 | 2026-12-23, beautifulrem | installs Python and the packages of `uv.lock` |
| node | MIT | 2026-12-24, beautifulrem | builds the home page |
| actionlint | MIT | 2026-12-24, beautifulrem | reads the workflows for mistakes |
| zizmor | MIT | 2026-12-24, beautifulrem | reads the workflows for holes |
| shellcheck | GPL-3.0 | 2026-12-24, beautifulrem | finds mistakes in shell scripts |
| shfmt | BSD-3-Clause | 2026-12-24, beautifulrem | keeps one format in shell scripts |
| taplo | MIT | 2026-12-24, beautifulrem | checks TOML files and keeps one format |
| gitleaks | MIT | 2026-12-24, beautifulrem | finds keys, addresses of machines and private paths in every commit |
| lychee | MIT or Apache-2.0 | 2026-12-25, beautifulrem | opens every address that the pages and `claims.toml` name |
| osv-scanner | Apache-2.0 | 2026-12-24, beautifulrem | looks up all lock files for known holes and licences |
| cargo-nextest | MIT or Apache-2.0 | 2026-12-24, beautifulrem | runs Rust tests, each in its own process |
| cargo-deny | MIT or Apache-2.0 | 2026-12-24, beautifulrem | refuses unwanted licences, sources and double versions of Rust packages |
| cargo-machete | MIT | 2026-12-24, beautifulrem | finds Rust packages that nothing uses |

## .github

| Name | Licence | Added | Why |
|---|---|---|---|
| actions/checkout | MIT | 2026-12-24, beautifulrem | fetches the repository |
| jdx/mise-action | MIT | 2026-12-24, beautifulrem | installs mise, and with it the programs above |

## deploy

Programs for the script that builds the runner for Linux on another computer. The script names the versions that it was tried with and refuses others.

| Name | Licence | Added | Why |
|---|---|---|---|
| zig | MIT | 2026-12-25, beautifulrem | links for Linux on x86-64 and arm64 against a chosen version of the C library |
| cargo-zigbuild | MIT | 2026-12-25, beautifulrem | lets `cargo` link with zig |

## runner

| Name | Licence | Added | Why |
|---|---|---|---|
| libc | MIT or Apache-2.0 | 2026-12-24, beautifulrem | measures what a run used, and asks the system for what a jail has to refuse |
| serde | MIT or Apache-2.0 | 2026-12-24, beautifulrem | turns jobs and results into Rust types |
| serde_json | MIT or Apache-2.0 | 2026-12-24, beautifulrem | reads and writes them as JSON |
| sha2 | MIT or Apache-2.0 | 2026-12-24, beautifulrem | hashes of modules and files |
| wasmtime | Apache-2.0 WITH LLVM-exception | 2026-12-24, beautifulrem | runs the programs of miners and counts every step |
| wat | MIT or Apache-2.0 | 2026-12-24, beautifulrem | tests only: writes small modules as text |
| zstd | BSD-3-Clause | 2026-12-24, beautifulrem | size of a compressed module, a part of the score |

## codecs

The codecs in Rust (the start line for AI weights, the miner's sample and their shared library; not in the public repository yet) use no outside package.

What our start line for native software (not published yet) puts into its modules. A module of ours is submitted like a miner's: its manifest names one licence of `list.licences` in `rules.toml`, ours Apache-2.0, and everything that is linked into it has to allow that. A row names the licence of every part, joined by "and"; "or" means that we may choose. `tests/test_dependencies.py` demands that each part is offered under a licence of the list, or under one of two more: Apache-2.0 with the exception of LLVM, which only allows more than Apache-2.0 does, and CC0-1.0, which gives up every right. We read each licence in the release itself on 2026-12-24. The README of a codec lists what the linker really took for it, with the texts that those parts ask for.

| Name | Licence | Added | Why |
|---|---|---|---|
| xz | 0BSD | 2026-12-24, beautifulrem | liblzma of XZ Utils 5.8.5 compresses the streams of a patch. Only the library is taken; the scripts and the build files of that package have other licences |
| brotli | MIT | 2026-12-24, beautifulrem | Brotli 1.2.1, the second compressor for the streams of a patch |
| wasi-sdk | Apache-2.0 WITH LLVM-exception and MIT and BSD-2-Clause and BSD-3-Clause and CC0-1.0 | 2026-12-24, beautifulrem | WASI SDK 35 compiles C++ to Wasm. Its C++ library and compiler-rt are under the first of these. Its C library, wasi-libc, is offered under the same, under Apache-2.0 or under MIT; in it, musl is under MIT, cloudlibc under BSD-2-Clause, musl-fts under BSD-3-Clause, and the allocator dlmalloc under CC0-1.0. The start line for native software takes `string.cpp` of the C++ library, `abort`, `sbrk` and `errno` of wasi-libc, `memchr`, `memcmp`, `strnlen` and `strlen` of musl, and dlmalloc. It takes nothing of compiler-rt, cloudlibc or musl-fts |

zstd 1.6.0, which the runner links to measure a module, is offered under BSD-3-Clause or GPL-2.0. We take it under BSD-3-Clause.

## tests/localnet

| Name | Licence | Added | Why |
|---|---|---|---|
| ghcr.io/raofoundation/subtensor-localnet | Apache-2.0 | 2026-12-25, beautifulrem | the program of the chain with blocks of 0.25 s, for tests on a chain of our own; from the makers of the chain, pinned by digest |

It is the build of runtime 602 (tag `v602`, of 2026-12-22), which testnet and mainnet ran on 2026-12-25. The makers keep the SDK in the repository of the chain and test it against the chain of the same commit. There the pinned SDK 11.3.14 belongs to runtime 508 (tag `v508`, of 2026-12-16, digest `sha256:2b177855465b322d734f0ab6299c482bc81f0f2b2f715a516247fb0df92ac91e`), and tag `v602` has SDK 11.3.17. We test against what our subnet lives on, with the SDK that the wait of 7 days lets us pin; that the two work together is what `deploy/check.sh localnet` shows. On the image of `v508` the same tests pass as well, but more slowly: in one run on 2026-12-25 the set-up of the subnet took 499 s there, against 114 s and 120 s in two runs on `v602`.

This image did not wait 7 days: it was three days old when it was pinned, and it is a week old on 2026-12-29 at 23:39 UTC. We took it sooner because testnet ran this runtime already, and because it runs only for a test, on a chain of its own, with no keys but those that the test made.

## website

| Name | Licence | Added | Why |
|---|---|---|---|
| esbuild | MIT | 2026-12-24, beautifulrem | puts the scripts of the home page into one file |
| gsap | [its own](https://gsap.com/standard-license): free on any website, not open source | 2026-12-24, beautifulrem | moves the drawings of the home page |
| lenis | MIT | 2026-12-24, beautifulrem | smooth scrolling of the home page |
| marked | MIT | 2026-12-25, beautifulrem | turns the documents that the site shows from Markdown into HTML |

## Updates

A new version waits 7 days, because a stolen account at a package index is mostly noticed within days. Each tool has the wait in its own settings. `deploy/test_locks.py` tries it out with an index of its own: uv, cargo and npm pass over a version that is an hour too young and take it with the command of the last column, and each of the three stops an install when a file does not have the hash of the lock file. mise does the same for a program of the checks: it compares the file with the hash in `mise.lock`. The cases for npm read `website/.npmrc`, so they run only where the home page is. Dependabot opens one pull request a month for the actions and for the Python packages, and at once for a known hole.

| Pin | Where the wait is set | Update by hand | When a fix cannot wait 7 days |
|---|---|---|---|
| `uv.lock` | `exclude-newer` in `pyproject.toml` | `uv lock --upgrade` | add `exclude-newer-package = { <name> = false }` under `[tool.uv]` in `pyproject.toml`, run `uv lock --upgrade-package <name>`, and remove the line a week later |
| `Cargo.lock` | `global-min-publish-age` in `.cargo/config.toml` | `cargo update` | `CARGO_RESOLVER_INCOMPATIBLE_PUBLISH_AGE=allow cargo update --package <name> --precise <version>` |
| `package-lock.json` | `min-release-age` in `website/.npmrc` | `npm update` | `npm install --min-release-age=0 <name>@<version>` |
| `mise.toml` and `mise.lock` | `minimum_release_age` in `mise.toml` | `mise outdated --bump` lists what is new. Write the version into `mise.toml`, then run `mise lock --platform linux-x64,linux-arm64,macos-arm64` | `MISE_MINIMUM_RELEASE_AGE=0s mise outdated --bump`, then the same |
| `.python-version` | nowhere; python.org has the date of each release | write the full version, such as `3.14.11`, here and after `>=` in `requires-python` of `pyproject.toml`, then run `uv lock`. uv fetches that build and compares it with the hash that uv itself carries, so `uv python list` has to know the version | the same |
| `rust-toolchain.toml` | nowhere; blog.rust-lang.org has the date of each release | write the full version, and build the recorded modules again in the same commit. rustup compares what it fetches with the hashes in the list of that release; the repository holds no hash for it | the same |
| the image in `tests/localnet/localnet.py` | nowhere; it follows the runtime that testnet runs, and the repository of the chain on GitHub has the date of each tag | when testnet runs a new runtime: `docker pull ghcr.io/raofoundation/subtensor-localnet:v<spec_version>` prints the digest; write it and the number into `IMAGE` and `SPEC`, then run `deploy/check.sh localnet` | the same |
| actions in `.github/workflows` | `cooldown` in `.github/dependabot.yml` | the full commit hash of a release, with its version as a comment | the same |
| mise in `.github/workflows` | nowhere; its releases are dated on GitHub | its version, the same as on our machines, and for each machine the hash of the program: the lines for `mise-v…-linux-x64`, `-linux-arm64` and `-macos-arm64` in `SHASUMS256.txt` of that release | the same |

The wait works while a version is chosen. `uv.lock` records when each file was uploaded, so `tests/test_dependencies.py` also refuses a version there that is not a week old or has no date, unless `pyproject.toml` names it as a fix. The other lock files have no dates. `uv run deploy/ages.py` asks crates.io and the registry of npm for every version in them and lists what is not a week old; whoever changes or reviews one of these lock files runs it. It is no part of `deploy/check.sh` yet: the lock files of the runner and of the home page were written before the wait was set, and their last version is a week old on 2026-12-30.

One container image is used, by the tests of the local chain. An image has to be named with the hash of its content (`name@sha256:…`), because a tag can be moved to another image; `tests/test_dependencies.py` refuses a file that asks for an image by tag alone. In Python it knows a name by its registry, so there the name is written with it (`ghcr.io/…`, `docker.io/…`, `quay.io/…`).
