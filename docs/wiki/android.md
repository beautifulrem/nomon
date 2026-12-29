# Android bytecode

**Reader:** a miner who starts with Android. **Questions:** why does one new string change a whole app, and how much does it help to undo that? **Owner:** Nomon maintainers. **Source:** `research/domain-study/dex.py`, `research/domain-study/results/dex.jsonl`. **Review:** 2027-01-17.

The code of an Android app stands in DEX files. A DEX file has sorted tables: strings, types, fields, methods. The code refers to them by number.

Now a developer adds the string `about`. It is sorted in near the front, and each string behind it gets a number that is one higher. Every instruction that names one of them changes. The same happens to types, fields and methods.

## The experiment

We gave the entries of the new file the numbers of the old one, wherever both have the same entry, and then ran a general tool. Measured on 16 pairs of open apps on 2026-12-23:

<!-- begin dex -->
| App | Bytecode, bytes | Patch before | Patch after | Saved |
|---|---|---|---|---|
| `player.efis.pfd.ink` | 185,216 | 2,861 | 994 | 65% |
| `ar.kevinroberts.nicotind.tv` | 1,222,500 | 138,516 | 61,705 | 55% |
| `com.berdik.letmedowngrade` | 1,572,544 | 234,972 | 170,534 | 27% |
| `com.smartpack.packagemanager` | 1,651,916 | 214,598 | 162,044 | 24% |
| `fr.neamar.kiss` | 1,757,384 | 100,549 | 24,659 | 75% |
| `com.monstera.harbor` | 2,493,392 | 399,986 | 378,029 | 5% |
| `io.github.yazanj082.momiji` | 2,543,508 | 99,096 | 15,581 | 84% |
| `com.javimetallab.morselightcrypt` | 2,607,484 | 378,000 | 213,963 | 43% |
| `com.deepanjanxyz.notepad` | 4,323,508 | 1,419,715 | 1,419,139 | 0% |
| `me.timeto.app` | 4,656,344 | 740,454 | 793,798 | -7% |
| `com.nkls.nekovideo` | 4,998,028 | 1,520,508 | 1,484,074 | 2% |
| `com.atharok.barcodescanner` | 5,066,800 | 1,225,422 | 1,144,105 | 7% |
| `com.daemon.ssh` | 7,157,852 | 1,746,391 | 1,741,303 | 0% |
| `io.github.herrerad85.tallybook` | 18,251,104 | 2,106,013 | 832,050 | 60% |
| `com.secninjaz.octolab` | 19,646,720 | 1,414,402 | 511,046 | 64% |
| `net.yukh.currency` | 41,675,472 | 506,445 | 183,113 | 64% |

Smaller in 15 of 16 apps, by 44% in the geometric mean.
<!-- end dex -->

The transform can be undone by construction. **This study wrote no decoder**, so these are estimates of a size, not patches that restored an app. The start line has a decoder, and its patches restore the app: [Domain: Android apps](../spec/domains/android.md).

To repeat it, `research/domain-study/run.py` fetches the apps and measures them, and `dex.py` beside it has the transform.

## What else is in an app

| Part | Note |
|---|---|
| Resources (`resources.arsc`) | tables with numbers, like DEX |
| Images | compressed already. Unchanged ones cost nothing, changed ones all of it |
| Native libraries | the same as [native software](native.md) |
| Signature | new in each version, and it cannot be predicted |

## Open apps stand in for all

The tasks come from F-Droid, because its apps may be downloaded and published. Apps of a store are larger and hold more closed code. Nobody has measured whether a codec that is good here is good there.
