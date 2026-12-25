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
| osv-scanner | Apache-2.0 | 2026-12-24, beautifulrem | looks up all lock files for known holes and licences |
| cargo-nextest | MIT or Apache-2.0 | 2026-12-24, beautifulrem | runs Rust tests, each in its own process |
| cargo-deny | MIT or Apache-2.0 | 2026-12-24, beautifulrem | refuses unwanted licences, sources and double versions of Rust packages |
| cargo-machete | MIT | 2026-12-24, beautifulrem | finds Rust packages that nothing uses |

## .github

| Name | Licence | Added | Why |
|---|---|---|---|
| actions/checkout | MIT | 2026-12-24, beautifulrem | fetches the repository |
| jdx/mise-action | MIT | 2026-12-24, beautifulrem | installs mise, and with it the programs above |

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

What our own first codecs put into their modules. The codecs are not in this repository yet. A module of ours is submitted like a miner's: its manifest names one licence of `list.licences` in `rules.toml`, ours Apache-2.0, and everything that is linked into it has to allow that. A row names the licence of every part, joined by "and"; "or" means that we may choose. `tests/test_dependencies.py` demands that each part is offered under a licence of the list, or under one of two more: Apache-2.0 with the exception of LLVM, which only allows more than Apache-2.0 does, and CC0-1.0, which gives up every right. We read each licence in the release itself on 2026-12-24.

| Name | Licence | Added | Why |
|---|---|---|---|
| xz | 0BSD | 2026-12-24, beautifulrem | liblzma of XZ Utils 5.8.5 compresses the streams of a patch. Only the library is taken; the scripts and the build files of that package have other licences |
| brotli | MIT | 2026-12-24, beautifulrem | Brotli 1.2.1, the second compressor for the streams of a patch |
| wasi-sdk | Apache-2.0 WITH LLVM-exception and MIT and BSD-2-Clause and BSD-3-Clause and CC0-1.0 | 2026-12-24, beautifulrem | WASI SDK 35 compiles C++ to Wasm. Its C++ library and compiler-rt go into the modules under the first of these. Its C library, wasi-libc, is offered under the same, under Apache-2.0 or under MIT; in it, musl is under MIT, cloudlibc under BSD-2-Clause, musl-fts under BSD-3-Clause, and the allocator dlmalloc under CC0-1.0 |

zstd 1.6.0, which the runner links to measure a module, is offered under BSD-3-Clause or GPL-2.0. We take it under BSD-3-Clause.

## website

| Name | Licence | Added | Why |
|---|---|---|---|
| esbuild | MIT | 2026-12-24, beautifulrem | puts the scripts of the home page into one file |
| gsap | [its own](https://gsap.com/standard-license): free on any website, not open source | 2026-12-24, beautifulrem | moves the drawings of the home page |
| lenis | MIT | 2026-12-24, beautifulrem | smooth scrolling of the home page |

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
| actions in `.github/workflows` | `cooldown` in `.github/dependabot.yml` | the full commit hash of a release, with its version as a comment | the same |
| mise in `.github/workflows` | nowhere; its releases are dated on GitHub | its version, the same as on our machines, and for each machine the hash of the program: the lines for `mise-v…-linux-x64`, `-linux-arm64` and `-macos-arm64` in `SHASUMS256.txt` of that release | the same |

The wait works while a version is chosen. `uv.lock` records when each file was uploaded, so `tests/test_dependencies.py` also refuses a version there that is not a week old or has no date, unless `pyproject.toml` names it as a fix. The other lock files have no dates. `uv run deploy/ages.py` asks crates.io and the registry of npm for every version in them and lists what is not a week old; whoever changes or reviews one of these lock files runs it. It is no part of `deploy/check.sh` yet: the lock files of the runner and of the home page were written before the wait was set, and their last version is a week old on 2026-12-30.

Nothing here uses a container image yet. One has to be named with the hash of its content (`name@sha256:…`), because a tag can be moved to another image; `tests/test_dependencies.py` refuses a file that asks for an image by tag alone.
