# Register and submit

**Reader:** a miner who is ready to enter. **Questions:** which steps cannot be undone, what does each mistake cost, and how do I enter? **Owner:** Nomon maintainers. **Source:** `nomon/cli.py`, `spec/entries.py`. **Review:** 2027-01-17.

## What cannot be undone

| Step | Why it is final | What a mistake costs |
|---|---|---|
| Register a hotkey | The price is burned or locked by the chain | the registration |
| Submit | The chain fixes the claim for its round. A look at the tasks must not lead to a new entry | the only entry of the hotkey in this season |
| Publish the source | Others can read it | your head start |

A coldkey that somebody else has seen is lost for good. No step here ever asks for its words.

## 1. Keys

Make a new wallet for mining. The coldkey pays and is paid. Keep it off servers. The hotkey signs entries.

<!-- not run: it makes a real key and prints its secret words, which must not reach a log -->
```sh
uv run --locked btcli wallet create --wallet my_miner --wallet-hotkey default
```

## 2. Register

[Networks](../networks.md) has the number of the subnet for each network, and the query that proves it.

<!-- not run: it pays the registration from a wallet, and the chain does not give it back -->
```sh
uv run --locked btcli subnets burn-cost N --network test
uv run --locked btcli subnets register --netuid N --network test --wallet my_miner --hotkey default --max-burn 1
```

## 3. Put the four files where the validators find them

An `https://` address without a query, on a public host. On GitHub or Hugging Face the address has to name a commit, not a branch. The files may arrive later than the entry: they have to be there **when the seal opens**.

## 4. Submit

<!-- not run: it needs a key with a place in the subnet, and a commitment cannot be taken back -->
```sh
uv run --locked nomon submit codecs/target/bundle/mine https://example.org/mine --network testnet --wallet my_miner
```

The command makes the checks of a validator first and signs only if all pass. It then prints the round, the cutoff, the time at which the seal opens, and until when the files have to be there. Note these times.

<!-- begin rules-submission -->
| Parameter | Value | Unit |
|---|---|---|
| `sealed_rounds` | 3 | rounds |
| `open_blocks` | 1,800 (180 on localnet) | blocks after the cutoff |
| `reveal_reserve_blocks` | 600 (60 on localnet) | blocks |
| `time_lock` | 1 | 1 time-locked claim on chain, 0 hash at the cutoff and the claim itself after the seal |
| `max_entries` | 128 | entries per season and domain; an entry has one stake for all its tests, also when the holder changes |
| `season_rounds` | 30 (3 on testnet, 3 on localnet) | rounds |
<!-- end rules-submission -->

If a cutoff is very near, the command waits for the next round.

## 5. Check that it stands

`nomon submit` prints the block that holds your entry. Ask the chain yourself with the block explorer or with `btcli`. [Follow a submission](after-submission.md) has the states.

## Mistakes that cost an entry

- The address answers with a redirect to a private network, or with a page instead of the file.
- A host "optimises" files, so their hash changes.
- The bundle was built for another hotkey than the one that signs.
- The files are taken down before the seal opens.

Each of these ends the entry, and the hotkey waits for the next season.
