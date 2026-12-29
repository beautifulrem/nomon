# Receipt and verification

Recipient role: clean-room second-implementation author

Received: 2026-12-26T06:23:00Z

Compiler: go version go1.27.4 darwin/arm64

Checked the plain SHA-256 of manifest.json with shasum -a 256 and verified all seven listed digests with shasum -a 256 -c before implementation. All matched.

| File | Bytes | SHA-256 |
| --- | ---: | --- |
| README.md | 23855 | 5f0269c76875c46e8337a4178a3467062190b4a305776ee2917daa230e7ead88 |
| coverage.json | 11794 | 1772019254dc126d343202311887ef8713d6a0a498595533d5318662253c732f |
| engine.md | 66798 | 59bca5b4475b0d978a49125b8305757d6ce04edaa0cb5b0711a3c2e93b162c18 |
| formats.md | 56755 | 0e6c611daa6fbe208602b05afe430dd5dc17ab0ba0198cbc463ca7ccc826b3c5 |
| manifest.json | 609 | 2d577df7df0a3cc193b6fa6d6db2ac4e5615c10402eb74bf997df95d21066824 |
| rules.toml | 28745 | f72c00c9ae10a19d82dde95f07ff0960faab233fe8564fb52736806f686f36be |
| schema.json | 8370 | 33b7db0afe28b5aa195080cbce3d77e11c5122617cae5a46032a60290b560abe |
| vectors.jsonl | 2601162 | 982f1997f33c76382b16fe22bb72b6aa87b992e71a9fdc3d9c247024012804ec |

## Independent implementation and integration

The recipient was the isolated Go checker author for the Nomon second implementation.
The original receipt above identifies all Nomon material supplied before development.
The author worked in an empty directory with the package and task instructions,
without the repository, history or implementation notes. The original executable's
plain SHA-256 is `b84537a89dd9941ca696091e00df7ce55cecb150fea26238de873bbd858bc911`.
The unedited first reading has digest `4126cc1c49083ceceb1be8976dba928a1850395ff094aeb93cb91c24154055c0`.
Items 17 and 29 have wording edits for the page check. Their questions are unchanged.

The 2026-12-26 revision has manifest SHA-256
`2c02ab3aac0012801af408fdbeb674380acdff006fe93d0bc6c62daeb987b6a2`.
It follows the independent delivery. The guide answers all forty observations in
order. Five added examples cover a valid signature, its use with a different
account, pre-genesis time, address syntax and a failed report with a memory reading.
See DISCREPANCIES.md for the original and revised probes. Integration made the build
portable and allowed the test suite to use a package selected by `NOMON_PACKAGE`.
The executable reads only its input, rules and schema.

From a checkout, use the pinned toolchain and a new absolute package path.
The last argument of the comparison names the executable. ROUNDS is the root
of a round archive with its input snapshots. For a repeatable example use
the archive writer in `tests/test_checker.py`.

```sh
uv run --locked -m vectors.export "$PACKAGE"
checker/build.sh
(cd checker && NOMON_PACKAGE="$PACKAGE" go test -count=1 ./... && go vet ./...)
uv run --locked -m vectors.compare "$PACKAGE" "$ROUNDS" checker/checker > differences.jsonl
```
