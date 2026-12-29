# Install, run and leave

**Reader:** an operator with a Linux machine. **Questions:** how do I install the parts that exist, how do I check them, and how do I remove them? **Owner:** Nomon maintainers. **Source:** `deploy/jail/setup.sh`, `runner/`, `nomon/jail.py`. **Review:** 2027-01-17.

**Not yet:** the service that runs whole rounds. These steps prepare a machine for it, and they are enough to check a codec as a validator does.

## 1. The programs

Install Git, [rustup](https://rustup.rs) and [uv](https://docs.astral.sh/uv/). Then, in the root of a clone:

<!-- test: deploy/check.sh::check_rust -->
```sh
uv sync --locked
cargo build --release --locked --manifest-path runner/Cargo.toml
```

## 2. The jail

Read [the script](../../deploy/jail/setup.sh) first. It runs as root: it installs `bubblewrap` and gives your user a range of subordinate user IDs.

<!-- not run: it changes the machine as root. CI runs the script on its own Linux machines -->
```sh
sudo deploy/jail/setup.sh
```

## 3. Try to break out

This starts the jail, tries eleven ways out of it, and takes away one protection after another to see that each loss is noticed. Without a jail the tests are skipped and say so.

<!-- test: deploy/check.sh::check_pytest -->
```sh
uv run --locked pytest -q -rs tests/test_jail.py
```

## 4. Run a codec as in a round

The [quickstart](../quickstart.md) scores three updates. The last line of each score has to say that the jail was on.

## 5. Compare the settings of the chain

<!-- run: network -->
```sh
uv run --locked deploy/settings.py testnet
```

Each line shows a value of the file and the same value on chain. Exit code 1 means that they differ.

## Keys

The hotkey of a validator belongs to a user of its own, which no codec and no downloader runs as. The coldkey never touches this machine.

## Leave

1. Stop the service. The chain goes on with your last weights for a while, and then without you.
2. Tell your stakers, so that they can move.
3. Take the stake away with `btcli stake remove --netuid N --amount all`, where N is the number of the subnet.
4. Delete the clone, and the entry for your user in `/etc/subuid` and `/etc/subgid`.

Nothing of ours stays on the machine. A key that was on it stays a risk: make a new one if you go on elsewhere.
