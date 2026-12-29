# Nomon documentation

**Reader:** arrives by search. **Questions:** where do I start, which guide fits my task, and what exists? **Owner:** Nomon maintainers. **Source:** `website/pages.json`. **Review:** 2027-01-17.

Nomon is a contest on the Bittensor network for programs that make software updates small.

- **Send in** two small programs, with a manifest and a licence. One makes a patch from an old and a new version. The other restores the new version from the old one and the patch. You commit them before the updates exist on which they are tested.
- **Get tested.** Validators run both programs on fresh updates. Every byte has to come back, and a hash shows it. The cost is the size of the patch plus a share of the program that restores. The smaller cost wins, but one lucky result earns nothing: the gain has to hold over many updates.
- **Look at the proof.** [What works today](status.md) lists what is proven and what is only planned, with a test or a date for each line. The state of the network:

<!-- begin status -->
> **Testnet, subnet 772, read at block 8,762,246 on 2026-12-28 at 20:53 UTC.** Registered at block 8,730,599. Emission has not started, so nobody has been paid. Weights were set once, from block 8,752,722, and burn everything. Validators that set them: 1 for mechanism 0 and 1 for mechanism 1. No round is published. Registered keys: 13. With a validator permit: 2.
<!-- end status -->

## I want to

- **Check a result:** start with the [judging guide](judges.md) and [what is not done or not proven](open.md). To compute our answers and numbers again, follow [recompute a result](validate/recompute.md). The same page has the commands for a whole round. [Check a round](../website/src/check-round.html) works a round out again in the browser.
- **Try the unpacker offline.** [Build the site](../website/README.md) and open `website/dist/try.html`, or run the local [quickstart](quickstart.md) without a wallet.
- **Earn with a codec:** read the [mining overview](mine/index.md) first, because most entries earn nothing. Then [build a codec](mine/build-a-codec.md), [test it](mine/test-locally.md) and [submit it](mine/submit.md).
- **Run a validator:** the [overview and requirements](validate/index.md) come first, then [install, run and leave](validate/install.md), and [monitor it](monitoring.md).
- **Steer with stake:** the [staking overview](steer/index.md) says what you can lose. [State a preference](steer/publish.md) is the guide.
- **Bring another subnet:** [what a patch would save](subnets.md).
- **Use the data:** [round files and formats](use/data.md).
- **Use a codec on whole models:** [`nomon-patch`](use-codec.md).
- **Understand the rules:** read [how a round works](concepts/round.md), [scoring explained](concepts/scoring.md) and [how rules change](governance.md). The [specification](spec/index.md) has every rule with its test.
- **Learn the subject:** the [wiki](wiki/index.md) explains methods, attacks and our own studies, with the ones that failed.

<!-- begin waiting -->
Not published yet: Records and seasons.
<!-- end waiting -->

## Start here

- [What works today](status.md) — feature states linked to tests, plus open gaps.
- [Whitepaper](../paper/nomon.pdf) — the rules, the proofs and the measured numbers, with a list of what is not proven.
- [Quickstart](quickstart.md) — run `nomon score` locally with no wallet and no tokens.
- [Networks and official addresses](networks.md) — generated from [`networks.toml`](../networks.toml) with verification queries.
- [How rules change](governance.md) — proposal states, emergency limits, and the public table of special rights.
- [Versions](versions.md) — which number changes when, supported releases, and the formats that can still be read.
