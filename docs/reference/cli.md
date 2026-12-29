# Command line

**Reader:** someone who types a command. **Questions:** which commands exist, which options does each take, and what does the exit code mean? **Owner:** Nomon maintainers. **Source:** `nomon/cli.py`. **Review:** 2027-01-17.

Until there is a release, the commands run from a checkout of the repository, as `uv run nomon`. This page is generated from the parser that reads them.

| Exit code | Meaning |
|---|---|
| 0 | It worked |
| 1 | It was refused. The printed line begins with a [reason code](errors.md) |
| 2 | It could not start: the command, the folder or the wallet is not right |

<!-- begin commands -->
## nomon submit

Enter a codec, sealed until the tasks of its first rounds are known.

| Argument | Required | Meaning |
|---|---|---|
| `folder` | yes | Folder with manifest.json, LICENSE, pack.wasm and unpack.wasm. |
| `address` | yes | Https address where the same four files will be when the entry opens. |
| `--network` | yes | A network of networks.toml. One of: testnet. |
| `--wallet` | yes | Name of the wallet; only its hotkey signs. |
| `--wallet-hotkey` | no | Without it: `default`. |
| `--wallet-path` | no | Without it: `~/.bittensor/wallets`. |

## nomon prefer

State which domains your stake should back; the chain keeps it.

| Argument | Required | Meaning |
|---|---|---|
| `domain=ppm` | yes | Such as native=600000; all others get 0. |
| `--network` | yes | A network of networks.toml. One of: testnet. |
| `--wallet` | yes | Name of the wallet whose coldkey holds the stake. |
| `--wallet-path` | no | Without it: `~/.bittensor/wallets`. |
| `--send` | no | Sign and put it on chain; without it nothing is signed. |

## nomon score

Run a codec on one update, on this computer, as a round would.

| Argument | Required | Meaning |
|---|---|---|
| `bundle` | yes | Folder with manifest.json, LICENSE, pack.wasm and unpack.wasm. |
| `old` | yes | Old version: a .deb, a wheel, an app, a tar or any file. |
| `new` | yes | New version: a .deb, a wheel, an app, a tar or any file. |
| `--domain` | no | Needed if the bundle enters more than one. One of: native, android, weights. |
| `--json` | no | Print one object (docs/formats.md, section 8). |
| `--without-jail` | no | Run without the Linux OS jail (required outside Linux for strangers' code). |

## nomon bench

Compare codecs and public tools on two local files, offline.

| Argument | Required | Meaning |
|---|---|---|
| `old` | yes | Old version: a .snap, .deb, .whl, .apk, tar, or any file. |
| `new` | yes | New version: a .snap, .deb, .whl, .apk, tar, or any file. |
| `--domain` | no | Needed if the names of the files do not say it. One of: native, android, weights. |
| `--holder` | no | Folder with the bundle of the record holder, to compare it as well. |
| `--json` | no | Print the full JSON report. |
| `--without-jail` | no | Run the codecs without the Linux OS jail (required outside Linux for --holder). |

## nomon engine

Run the rounds of one validator; it holds no key.

| Argument | Required | Meaning |
|---|---|---|
| `--network` | yes | A network of networks.toml. One of: testnet. |
| `--hotkey` | yes | Address of this validator, as in networks.toml. |
| `--home` | yes | Folder of this process, with the bundle of each start line in start/<domain> and the list reviewed.txt. |
| `--replies` | yes | The folder with the publisher's answers. |
| `--recorded` | yes | The recorders' folder of days; only read. |
| `--without-jail` | no | Run codecs without the Linux jail: only our own. |

## nomon correct

Work out the rounds that networks.toml corrects again; stop the engine first; it sends nothing.

| Argument | Required | Meaning |
|---|---|---|
| `--network` | yes | A network of networks.toml. One of: testnet. |
| `--hotkey` | yes | Address of this validator, as in networks.toml. |
| `--home` | yes | Folder of this process, with the bundle of each start line in start/<domain> and the list reviewed.txt. |
| `--replies` | yes | The folder with the publisher's answers. |
| `--recorded` | yes | The recorders' folder of days; only read. |
| `--without-jail` | no | Run codecs without the Linux jail: only our own. |
| `--dry-run` | no | Only show what differs; the engine may run meanwhile. |

## nomon publisher

Sign and send for one validator; the only process with its hotkey.

| Argument | Required | Meaning |
|---|---|---|
| `--network` | yes | A network of networks.toml. One of: testnet. |
| `--db` | yes | The engine's database; it is only read. |
| `--rounds` | yes | The engine's folder of round files; only read. |
| `--outbox` | yes | This process's own database. |
| `--replies` | yes | The folder in which the engine finds the answers. |
| `--wallet` | yes | Name of the wallet; only its hotkey may be on this machine. |
| `--wallet-hotkey` | no | Without it: `default`. |
| `--wallet-path` | no | Without it: `~/.bittensor/wallets`. |
| `--dry-run` | no | Check the newest plan, print it and send nothing. |

## nomon status

Show round state, next deadline, weight age and submissions.

| Argument | Required | Meaning |
|---|---|---|
| `--db` | no | Path to the engine SQLite database. Without it: `engine.db`. |
| `--network` | no | A network of networks.toml. One of: testnet. Without it: `testnet`. |
| `--head-block` | no | Current finalized block number for deadline and weight age. |
| `--round` | no | Reconstruct one round timeline across all processes. |
| `--json` | no | Print structured JSON. |

## nomon verify

Recompute a signed round or one of its receipts.

| Argument | Required | Meaning |
|---|---|---|
| `target` | yes | Round folder or a receipt in that folder. |
| `--network` | no | One of: testnet, localnet. Without it: `testnet`. |
| `--without-jail` | no | Run only code you have reviewed. |
| `--fetch` | no | Download missing source files into this folder. |
| `--json` | no | Print the verdict and each checked result. |
<!-- end commands -->
