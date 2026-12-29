# Versions

**Reader:** someone who runs a validator or a checker, or who reads an old file. **Questions:** which number changes when, which release may still judge and pay, and which formats can still be read? **Owner:** Nomon maintainers. **Source:** `rules.toml`, `networks.toml`, `nmip/releases.toml`, `nomon/versions.py`, `nomon/store.py`. **Review:** 2027-01-17.

## The numbers

Each number counts one thing. None follows from another.

| Number | Now | Where | It goes up when | What happens then |
|---|---|---|---|---|
| Format version | 1 | `v` in every file, `n1` before every text on chain | the bytes of a format change | a season of notice, then the old one ends (API-06) |
| Rules version | 1 | `[meta] version` in `rules.toml` | a rule or a number in `rules.toml` or `spec/` changes | it holds from the round in `from_round`; an entry keeps the version of its cutoff |
| Scoring version | 1 | `[meta] scoring` in `rules.toml` | the same codec on the same task could give another result | no stored result of an older version is used again |
| Weights version key | 1 | `version_key` in `weights.json` | older releases have to stop at once | the chain refuses weights with a lower key once the owner raises `weights_version` |
| Database schema | 3 | `PRAGMA user_version` in `engine.db` | a table of the engine changes | the engine upgrades the file and keeps a copy (`engine.md`, section 8) |
| Terms version | 1 | `terms` in the manifest | the [terms](terms.md) change | new entries accept the new terms; an entry that is in keeps its own |
| Release | 0.0.1 | `pyproject.toml` | the software changes | nothing for stored results or for entries that are in |

The weights version key is part of `weights.json`, whose hash validators compare. Two releases with different keys therefore write different files for the same payment. It must not go up with every release.

## Supported releases

A release carries the last season in which it may judge and pay, as `last_season` in [`networks.toml`](../networks.toml). In that season and in the one before it writes a warning in every round, and `nomon status` shows it. After it the engine opens no further round, so no new weights are planned. Whoever installs a newer release goes on with the same database.

A release knows nothing of what comes after it, so new rules start only after the last season of every published release that does not know them. [`nmip/releases.toml`](../nmip/releases.toml) lists those releases, and `nmip.check` refuses an earlier start. A late last season therefore also delays the next change of the rules.

| Release | Network | Last season | State |
|---|---|---|---|
| 0.0.1 | testnet | 6 | not released yet |

Release 0.0.1 knows version 1 of the rules only, and version 2 may start in season 7. So it ends with season 6, and the next release comes before that. Its warnings begin with season 5, about 2027-01-08.

### An upgrade that came too late

Install a release before the first round of new rules begins. The database remembers the rules of every round. If the new release has other rules for one of them, the engine refuses to start and names that round. It repairs nothing by itself, because the weights of that round cannot be taken back.

1. Leave the new release installed and stop the engine.
2. Move `engine.db`, `engine.db-wal`, `engine.db-shm` and the folder `blobs` beside it out of the way. Keep them: they show what the validator did. Leave the database of the publisher where it is, because it knows what was sent.
3. Move the public folder of each round from the named one on out of the way too, and say in public that you replace it. The engine never signs a second version of a round while it finds its first one there.
4. Start with an empty database and let the engine catch up every round from the first one on (`catch_up` in `nomon/round.py`). It takes the signed rounds of the list maker, computes each again by its own rules, and runs no codec. It marks them as not judged by itself.
5. The next round is an ordinary one.

There is no command for step 4 yet. A backup from before the first round of the new rules shortens the way: then only the rounds after it are missing.

## Formats

[Formats](formats.md) defines each one. `tests/recorded/formats/` holds an example of every version ever used, and the tests read all of them. A format that ends is listed here one season before.

| Format | Versions that are read | Ends |
|---|---|---|
| `bundles` | 1 | no date |
| `candidates` | 1 | no date |
| `chain` | 1 | no date |
| `evidence` | 1 | no date |
| `fuel` | 1 | no date |
| `job` | 1 | no date |
| `manifest` | 1 | no date |
| `measured` | 1 | no date |
| `preferences` | 1 | no date |
| `receipt` | 1 | no date |
| `records` | 1 | no date |
| `result` | 1 | no date |
| `results` | 1 | no date |
| `round` | 1 | no date |
| `score` | 1 | no date |
| `signed` | 1 | no date |
| `stakes` | 1 | no date |
| `state` | 1 | no date |
| `tasks` | 1 | no date |
| `weights` | 1 | no date |
