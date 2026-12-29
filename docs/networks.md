# Networks and official addresses

**Reader:** someone checking against fakes. **Questions:** which chain and subnet are official, what do we never ask for, and how do I report a fake? **Owner:** Nomon maintainers. **Source:** `networks.toml`, `state.toml`. **Review:** 2027-01-17.

<!-- begin status -->
> **Testnet, subnet 772, read at block 8,762,246 on 2026-12-28 at 20:53 UTC.** Registered at block 8,730,599. Emission has not started, so nobody has been paid. Weights were set once, from block 8,752,722, and burn everything. Validators that set them: 1 for mechanism 0 and 1 for mechanism 1. No round is published. Registered keys: 13. With a validator permit: 2.
<!-- end status -->

Every address below is generated from [`networks.toml`](../networks.toml). Tools in this repository read that file and refuse a chain with a different genesis hash.

<!-- begin networks -->
## Testnet

| Field | Value | Verification query |
|---|---|---|
| Genesis hash | `0x8f9cf856bf558a14440e75569c9e58594757048d7b3a84b5d25f6bd978263105` | `uv run --locked deploy/state.py testnet` |
| NetUID | 772 | `uv run --locked btcli subnets show 772 --network test --json` |
| First cutoff block | 8,734,300 | `networks.toml` (`first_cutoff`) |
| Block time | 12 s | `networks.toml` (`block_seconds`) |
| Endpoints | `wss://test.finney.opentensor.ai:443`, `wss://test.chain.opentensor.ai:443` | `networks.toml` (`endpoints`) |
| Owner coldkey | `5DFwbqZ2Z8dXSCHVDdXoAF5z3WV52khR4KBqPGfzcLSVxpN9` | `uv run --locked btcli subnets show 772 --network test --json` (`owner_coldkey`) |
| Team coldkeys | `5DFwbqZ2Z8dXSCHVDdXoAF5z3WV52khR4KBqPGfzcLSVxpN9` (owner), `5Co6gNHbE5ESb6NfcDMUnFjNNQJE7bvrzfvK25QVvJsL2BKd` (owner), `5Fn4CMsjsKqDfU7KXA1Y9c9HecrHAP9VG1GvxcUBNCJ3HDMr` (owner), `5F6pW9nXXaByVxf4XjSbHgWadoW1ppbQaLPQgzYyN68JqGBB` (owner), `5HbAAsCqWmnZmPVD975T2xMzymkz4HuSnN9TpmE4ze1YQECD` (owner) | `uv run --locked btcli subnets metagraph 772 --network test --json` |
| Listed validators | `5GpkdRLsRv1EB9MsfJGaRaDDFyHypC3YUNjtmBW7fZsNaAAS` | `uv run --locked btcli subnets metagraph 772 --network test --json` (`validator_permit`) |
| Listed miners | `5Ccz5XNwSiWWCaBUi3ZoQ22WdFdz5sqZM5uXRdYRUFoucqD4` (improvement), `5FjRN4wBMXnXgSzPYMhGseXaF8VGZnWEHGb9UdxMhAriSxbK` (improvement), `5HWUbj8kuC79wVtxTMzNPb1pkqaXoMN9R3BN3J3869a9hRU2` (hostile), `5H6UqKurVzFQfChEYU4b4cMHC1ErjnPd8cntyGPekskFyLpn` (hostile), `5EfE3vV6tFmifw8N6eUEmGzcvMcmyP4yfPWFLCaguDBrAuwg` (hostile), `5CBB1bueFZqDwXfArDcTg9Cx3TmyM7wxqP8uxNLBWTo9KFH3` (hostile), `5FEcjV2ajPK2aeBy6xmQAWqViMX3sD7xixqS46yP8c7L8pHZ` (reference), `5CmAmK1Hjq3YtsoW1JkXndhRc8LXAuzPy4k3wGS2ngwad9Qx` (reference), `5EyoBKdwD3KZsdAc4a99c5v4DShyLd8Va4qajJHhKUY9kTt3` (reference), `5DcidkCASFwRYBevAvc5w9XLxQVqB9fb5ybGUBqDiA3XqfLi` (reference), `5FeEtj2XSQMJSjXnn3JWTaRzZJ77m3Nb8iLdHRhQRhaR3fhF` (reference) | `uv run --locked btcli subnets metagraph 772 --network test --json` |
<!-- end networks -->

## Verification notes

- Compare every address character by character against the output of the query beside it.
- Mainnet has no entry in [`networks.toml`](../networks.toml) yet; any claim of an official mainnet Nomon subnet before one is added here is fake.
- No mirror, results, or round-file URL is listed in [`networks.toml`](../networks.toml) yet.

## What we never ask for

- We never ask for a seed phrase, mnemonic, private key, or password.
- We never ask you to send TAO or alpha to a personal address for a listing, review, or early access.
- We never ask you to run an unsigned binary or disable your OS firewall or verification checks.

## How to report a fake

Report impersonating sites, accounts, repositories, or addresses through the private process in [`SECURITY.md`](../SECURITY.md) or by opening a repository issue. Include the exact URL, address, or transaction hash so others can compare it with the table above.
