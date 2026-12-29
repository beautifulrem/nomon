# Rules versions

**Reader:** someone who compares two rounds. **Questions:** which rules applied to a round, and what changed between two versions? **Owner:** Nomon maintainers. **Source:** `rules/frozen.json`. **Review:** 2027-01-17.

A round names the hash of the rules that judged it. Each hash belongs to exactly one version.

<!-- begin versions -->
| Version | First round | Scoring | SHA-256 of `rules.toml` | SHA-256 of `spec/` |
|---|---|---|---|---|
| 1 | 0 | 1 | `e64d83b076a5d964ac10a52547eeee82057ec05d4ae067103fb2eae460e549bc` | `20fdd0bdc95a1fade47bf7b6ffb36e5912473cc604dd4a4760e936ebff9c1645` |
<!-- end versions -->

- **Version** goes up with every change after the first use of the file. The old file stays as `rules/<version>.toml`.
- **Scoring** goes up only when a stored score would come out differently.
- An entry keeps the rules under which it was sealed. The key `rules` in `bundles.json` has their hash.

`tests/test_spec_source.py` refuses a change of `spec/` or `rules.toml` that leaves this table behind.
