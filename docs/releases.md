# Releases

**Reader:** someone who installs Nomon, or who makes a release. **Questions:** how do I install, upgrade, go back and remove it, and how do I know that the files are the right ones? **Owner:** Nomon maintainers. **Source:** `deploy/install.py`, `deploy/release.py`, `deploy/upgrade.py`, `deploy/post_release.py`, `deploy/rebuild_winner.py`. **Review:** 2027-01-17.

**Current release:** none. No release is signed yet. The first one comes with its version, its digest, its address and its key in this place.

## What a release has

| File | What it is |
|---|---|
| `nomon-VERSION-SYSTEM.tar.gz` | the program and the runner for Linux on x86-64, Linux on arm64 or macOS on arm64 |
| `nomon-VERSION-SYSTEM.image.tar` | the same as a container image for Linux |
| `sbom.cdx.json`, `sbom.spdx.json` | every package that runs, with version and hash, in two common forms |
| `provenance.json` | the commit, the compiler versions, the hashes of the runners, the digests of the images, and the last season that the release supports, from `networks.toml` |
| `SHA256SUMS`, `SHA256SUMS.sig` | the hash of every other file, and the signature over them |

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and `ssh-keygen` of OpenSSH. Put all files of the release into one folder. Take `deploy/install.py` and the list of allowed signers from this repository and never from the place of the release: a changed release could bring a program that accepts it. Then run one command in the checkout, the same on all three systems. DIGEST stands above, beside the version:

<!-- test: tests/test_releases.py::test_an_installed_release_runs_and_goes_back_and_away -->
```sh
uv run --no-project --no-config --python 3.14 python -I deploy/install.py install --release FOLDER --signers allowed_signers --digest DIGEST
```

The options before `deploy/install.py` keep out every module and every project that lies in your folder. They do not keep out a folder `.venv` there or in a folder above: uv would run the Python in it. So never start the command in the folder of the release or below it. The commands below start with the same words, here shortened to `install.py`.

The program is `~/.nomon/nomon`. With `--prefix DIR` it goes elsewhere. The packages come from PyPI, each with the hash that stands in the signed release, and none is built on your machine. Two things have no hash in the release: uv, and the Python that uv fetches if you have none that fits.

It refuses a release that is not signed, was changed, is older than the installed one, or does not support the season that you give with `--season`. On a first install nothing is there to compare with, so an old signed release would pass. Only the digest shows that you have the current one. Without `--digest` the program warns and prints the version, the digest and the last season.

The first install keeps the list of signers in `~/.nomon/allowed_signers`, and every upgrade has to be signed by one of them. If a new version does not start, or its runner does not belong to it, the old one stays in use. If a call was cut off, make the same call again.

On Linux, run `sudo ~/.nomon/current/deploy/jail/setup.sh "$(id -un)"` once, or the runner cannot lock up the codec of somebody else.

- **Upgrade:** the same command with the files and the digest of the new release. It needs no `--signers`. Nothing upgrades itself.
- **Go back:** `install.py rollback`. It turns to the version before and says how long that took. Then restart what runs `nomon`.
- **Remove:** `install.py remove`. It removes only a folder that it made.
- **Container:** `install.py image --release FOLDER --signers allowed_signers --digest DIGEST` loads the image if it is the signed one, tries it and prints the digest to run. It knows nothing of an installed version, so it compares with none. The jail of the runner needs systemd, which a container lacks. So use the image for your own codec only.

## One validator after the other

One validator goes first. The next one follows after a full round with equal results ([`deploy/upgrade.py`](../deploy/upgrade.py)):

<!-- test: tests/test_releases.py::test_the_second_validator_waits_and_takes_the_same_release -->
```sh
uv run --no-project --no-config --python 3.14 python -I deploy/upgrade.py first --state upgrade.json --from-round N --release NEW --digest DIGEST
upgrade.py compare --state upgrade.json ROUND_OF_THE_FIRST ROUND_OF_THE_SECOND
upgrade.py next --state upgrade.json --release NEW
```

All three commands start with the words of the first. N is the first round that begins after the upgrade. `compare` works the hashes out of the files of both rounds. It refuses two rounds of the same validator, and two that ran the same program, unless the release kept the runner. A round names the runner and the rules that judged it, but not the release. So with the same runner, look at `~/.nomon/install.json` on both to see that they run two releases, and an equal round says nothing about new rules before those begin. After a difference this release goes no further, and the first validator goes back.

For 48 hours after that, [`deploy/post_release.py`](../deploy/post_release.py) notes the programs, the weights on both mechanisms and whether the results are equal. A trouble, or a gap of more than 6 hours between two looks, starts the 48 hours again.

### When a hole is critical

There is one exception, for a published advisory that touches us. A critical fix has to run within 24 hours, and a full round can take as long. So the first validator repeats the newest published round with the new release, and if every result is equal, the second one follows at once:

<!-- test: tests/test_releases.py::test_after_an_advisory_the_newest_round_again_lets_the_next_validator_go -->
```sh
upgrade.py recompute --state upgrade.json --advisory URL --home ENGINE_FOLDER --network testnet
```

`recompute` stands between `first` and `next`, in place of `compare`. It runs every job of that round again, on the first validator's own files, and compares the codes, costs, fuel and hashes. It refuses a round that the version before did not judge, and a release that changes `spec/`. The address of the advisory stays in the state file. This shows that the fix changes no score of that round. It says nothing about differences between validators, so compare the next full round as well.

If a result differs, the second validator does not follow. The affected domains stay paused in `pauses.toml` ([monitoring](monitoring.md)), and the order above holds for the next release.

## From one network to the next

A release goes from a local chain to testnet and then to mainnet as the same files. The owner starts the workflow [`promote`](../.github/workflows/promote.yml) with the digest and the network. It finds the published release with that digest, checks the signature and every hash, and builds nothing. [`deploy/promote.py`](../deploy/promote.py) then reads what `post_release.py` said on the network before. Each note names its network. For a local chain, `--networks FILE` names a file with its entry, because `networks.toml` has none:

The notes are comments in two public issues. GitHub adds no file to an [immutable release](https://docs.github.com/en/code-security/concepts/supply-chain-security/immutable-releases). Only the owner can post looks that count, so the gate protects against mistakes, forgetting and a quiet removal, not against a dishonest owner.

- **To begin**, the owner opens and locks one issue for each network and puts their numbers in [`deploy/looks.toml`](../deploy/looks.toml). A zero blocks promotion from that network. Labels do not select an issue.
- **After each look**, `gh issue comment ISSUE --body-file -` posts the line that `post_release.py look` prints, even when it reports trouble. Keep one log per issue across releases. Start it empty and post every line in order. The names of the round folders can be in it, so give them without the path of your home folder.

The clock uses the time of the look in UTC. Post it within 6 hours. The gate checks the whole line and refuses a comment that GitHub marks as changed. Each line names the SHA-256 hash of the previous line in the log. The first has `previous` set to `null`. A missing first or middle look breaks the chain and blocks promotion. A broken log is not repaired: open a new issue, put its number in the file and start an empty log, so the 48 hours begin again.

GitHub may leave out the last look or several at the end. Until a later look points back to them, the gate cannot tell. An older quiet look can still pass within 6 hours, even if the missing one reported trouble. Check the issue against the log before starting the run. We have no proof that GitHub reports deletions or returns every comment.

The rules:

- **For testnet** the newest look has to be of this digest on the local chain, quiet and at most 6 hours old.
- **For mainnet** the notes of testnet also have to show seven quiet days of this digest that touch two seasons. A security fix can go earlier with a written reason, which the run shows. A blank one is none. The rule about the newest look still holds.

**Not proven yet:** no release has gone this way, because none is signed. The list `allowed_signers` comes with the first key. The owner also has to make both environments in the settings of the repository, with a required reviewer, and to open both issues. The digest in the notes is what the operator typed: a round names its runner and not its release.

## Make a release

1. Set the version in `pyproject.toml`, run `uv lock`, and commit. CI tries every commit of `main` on three fresh machines: it installs, scores, upgrades, goes back and removes.
2. Build the three runners on a Mac with `deploy/build-runner.sh FOLDER macos`, which needs `zig` and `cargo-zigbuild` in the versions that it names. Then run `uv run deploy/release.py build`. It reads the commit and not the folder, and the same commit gives the same bytes.
3. Add the images with `uv run deploy/release.py image`.
4. Sign on the computer that has the key with `uv run deploy/release.py sign`. It refuses to run in CI, where no key may be, and refuses a commit that is not published. It builds the release again from the commit and refuses every file that is missing, differs or does not belong there. It refuses a runner that names a folder of the computer that built it, such as `/Users/` or `/home/`. Else it takes the runners and the images as they are, because nobody can build them to the same bytes yet (`REL-03`).

## A winning codec

[`deploy/rebuild_winner.py`](../deploy/rebuild_winner.py) takes the source, the image and the command from the manifest and builds the codec twice in a container. The first run may download a compiler. Then the modules are deleted and the network is cut off, and only the modules of the second run count. If they are the same bytes, it publishes the bundle with the source and a receipt. A build that hides a finished module in another form would still pass, so somebody has to read the source.
