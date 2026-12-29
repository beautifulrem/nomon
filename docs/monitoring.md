# Monitor a validator

**Reader:** runs a validator, or wants to know whether ours is alive. **Questions:** is it healthy, who notices when it is not, and what do I do first? **Owner:** Nomon maintainers. **Source:** `nomon/monitor.py`, `nomon/metrics.py`, `deploy/monitoring/`. **Review:** 2027-01-17.

There are two watchers, because a machine that stands still cannot say so. The **metrics** come from the validator's own machine and see everything. The **outside monitor** runs on computers of GitHub and sees only what is public.

## The outside monitor

`python -m nomon.monitor testnet` reads every endpoint in [`networks.toml`](../networks.toml), the published round files, our public pages and one or more small test files of each source of a draw. It needs no key. Anybody can run it, for our validator or for another one that stands in that file:

<!-- run: network -->
```sh
uv run --locked python -m nomon.monitor testnet
```

It prints two lines of JSON. The first has the chain, our validator, the round files and our pages. The second is the same with the test files of the sources, which are on the hosts of others. If those hosts are silent and the time is over, the first line still counts. How it judges:

- **Late is counted in blocks.** Weights are late 450 blocks after the last ones, a tempo and a quarter. A tempo is 360 blocks, and new weights are due once in each. That leaves 270 blocks, 54 minutes, for looks that come late, before two tempos are over. A look that comes hours late still judges correctly, because the block says how old the weights are and the clock does not.
- **Endpoints come first.** One that does not answer, whose newest final block is older than ten minutes or more than one minute ahead of our clock, that has another genesis hash or that answers nonsense is named and left out. When none is left, or two tell different things about the same final block, the validator is not judged.
- **The program of the chain** is compared with the versions that we have checked, `CHECKED_RUNTIMES` in [`nomon/chain.py`](../nomon/chain.py). `runtime` has the version and `runtime_checked` is false for an unknown one. The weights are judged all the same.
- **A round is late** 23 hours after its draw: 600 blocks after `publish_block`. The hash of its `records.json` has to match `round.json`.
- **The programs of the validator are heard through `alerts.json`** beside its round files. Once an hour `nomon.public` writes there when the engine and the publisher last lived, and the codes of what they want somebody to see. The details stay on the machine, because they can hold a path of ours or words of a stranger. A program that has written nothing for four hours is silent: a job may take 48 minutes, and the file goes out once an hour.
- **Each test file of a source is asked by itself.** A draw reads the test files (`canaries` in `sources/*.toml`) to tell a dead host from a dead package. The monitor names the host, the address and the reason of each one that does not come, also when another file of the same host does.

[`deploy/status.py`](../deploy/status.py) keeps what the monitor saw for 90 days, writes the status page and raises alerts:

- The page shows each thing with the time of its last good look. What the chain does not tell now is "unknown", with what was true at that time. After 60 minutes without a new look it calls itself stale. The headline also names that time, for a browser without JavaScript. A look whose time is still to come is refused. A time in which nobody looked is shown as such and never as good.
- An alert is a public issue with the label `monitor`, one for each fault, and it is closed when a later look sees that the fault is over. Weights, rounds, an unknown runtime, endpoints that differ and each code in `alerts.json` are raised at the first look. A silent chain, a silent page or program, and round files or an `alerts.json` that cannot be read any more are raised at the second, because the way to them can fail as well. One dead endpoint of two, or a dead test file, is on the page at once and becomes an issue after an hour.
- The code `entry_unread` is work for a person and no failure. It opens an issue and makes no day of the page red.
- You may close an issue yourself while its fault lasts. The monitor opens the next one only after it saw that the fault was over.

[`monitor.yml`](../.github/workflows/monitor.yml) runs both. GitHub starts scheduled runs late or not at all, so each run waits ten minutes and starts the next one. The schedule only begins the chain again when it broke.

The workflow writes nothing until its two switches in the settings of the repository are on. The page and the alerts are planned to begin when there are weights to watch.

**What it does not do.** It cannot notice a dead page within ten minutes: a look every quarter of an hour is too slow for that, and a service that asks every minute has to do it. If GitHub itself stands still, only the page's own age says so.

## Metrics of a validator

`python -m nomon.metrics testnet ENGINE.DB NOMON.PROM` writes them as a text file that Prometheus reads through its node exporter. Start it once a minute. It asks the chain itself and opens the database of the engine for reading only. What it cannot see is left out or infinite, never a good number.

**Before the first weights** the age of the weights is infinite, and `NomonWeightsMissing` wakes somebody until they are there. That is intended: who starts these metrics has a validator that should send. It is the same without a UID. The outside monitor judges a validator that never sent as "not started yet" and raises nothing, because nothing has failed yet.

| Metric | Warns | Wakes somebody |
|---|---|---|
| `nomon_metrics_time_seconds` | | 10 minutes old, or missing |
| `nomon_weight_age_blocks{hotkey,mechanism}` | over 720, two tempos | over 1,440, four tempos |
| `nomon_chain_head_age_seconds` | over 120 | over 600 |
| `nomon_endpoints_ok` | under 2 | |
| `nomon_endpoints_agree` | | 0: they differ |
| `nomon_round_open_age_blocks` | over 13,650: 21.5 hours after the draw | over 14,100: 23 hours |
| `nomon_rounds{state}` | one more `void` or `missed` | |
| `nomon_round_lost_host{host,status}` | named in the warning of a lost round | |
| `nomon_round_number` | | |
| `nomon_jobs_total{code}` | codes `I_` above 2% of a day | above 10% |
| `nomon_not_understood_total{code}` | one more `not_understood` | one more `nothing_understood` |
| `nomon_disk_free_ratio` | under 0.2 | under 0.1 |
| `nomon_kernel_current` | 0 for an hour | 0 for 20 hours |

`nomon_round_open_age_blocks` counts from the cutoff of the oldest round that is not finished. When all are finished, it counts from the cutoff at which the next one has to be opened, so an engine that opens no more rounds, or never opened one, is seen as well. A validator that joins later is late until it has caught up with the rounds before it.

`nomon_round_lost_host` is there only when a missing file of the draw cost the newest lost round, because its host did not give it. Its value is the number of that round. The status is what the host answered, or `none`.

In `nomon_jobs_total` a code that begins with `I_` is a failure of our machine, and one with `X_` means that the sandbox stopped the miner's code (`X_FUEL`, `X_MEMORY`, `X_OUTPUT`). `nomon_not_understood_total` counts, for each round, the places in our own code that stumbled over what a source or a package says: `strange` once or twice, `not_understood` from the third time on, `nothing_understood` if nothing else came of the source. The validator that makes the lists also runs recorders, which write the last three of this list. It has what each metric says:

<!-- begin metrics -->
| Metric | What it says |
|---|---|
| `nomon_metrics_time_seconds` | When this file was written. An old one says that nobody looks |
| `nomon_chain_head_age_seconds` | Age of the newest final block that an endpoint shows |
| `nomon_endpoints_ok` | Endpoints of networks.toml that answer and move on |
| `nomon_endpoints_agree` | 1 if they tell the same at one final block, 0 if not |
| `nomon_weight_age_blocks` | Blocks since the validator set weights, for each mechanism |
| `nomon_round_number` | The newest round that the engine knows |
| `nomon_round_open_age_blocks` | Blocks since the cutoff of the oldest round that is not finished or not even opened |
| `nomon_rounds` | Rounds in each state |
| `nomon_round_lost_host` | Number of the newest lost round, if this host ended its draw. Status none: no answer at all |
| `nomon_jobs_total` | Runs of miner code by result. I_: our machine failed. X_: the sandbox stopped the code |
| `nomon_not_understood_total` | Places in our code that stumbled over a source in a round: once or twice, often, always |
| `nomon_disk_free_ratio` | Free part of the disk that holds the engine's database |
| `nomon_kernel_current` | 1 if the newest installed kernel runs, 0 if a restart is due |
| `nomon_source_last_ok_seconds` | Seconds since the last good run of the recorder of each source |
| `nomon_records_bytes` | Size of all that the recorders keep |
| `nomon_watch_time_seconds` | When the watch over the recorders last ran |
<!-- end metrics -->

## Disk of a validator

The engine keeps the unpacked old and new version of every task, because a result can only be checked with them. The rules bound what one round can take:

| Domain | One round at most |
|---|---|
| Native software and Android apps | 13.7 GB |
| AI weights | 0.4 GB |
| **All domains** | **14.1 GB** |

A task has at most 1 GiB, and only one task of a round may have more than 256 MiB. AI weights always take pieces of 8 MiB.

**The limit is a proposal:** **155 GB** for the open round and the ten before it. A day usually takes far less: the draw of 25 December 2026 took 1.0 GB for native software. Android apps are not measured yet. The published files of a round are small beside that: 0.15 MB in our largest trial, with 42 jobs.

**Nothing removes old tasks yet**, so the disk fills beyond the limit after ten full rounds. Until that exists, `nomon_disk_free_ratio` warns at 20% and wakes somebody at 10%. The recorders of the validator that makes the lists have their own limit, `max_record_bytes` in [`rules.toml`](../rules.toml).

## The monitoring kit

[`deploy/monitoring/`](../deploy/monitoring/) has the alert rules, their tests, a dashboard and an example set-up for the machine of the validator. That machine needs:

- this repository at the commit of your validator, with its Python environment (`uv sync --locked`);
- an engine that has run, because the metrics come from its database, which they only read;
- Docker with Compose 2.23.1 or later, and an account that may use Docker and `sudo`.

1. Let systemd write the metrics once a minute. `nomon-metrics.service` has the user and the paths of our own validator: the code in `/opt/nomon/validator/current`, the database in `/var/lib/nomon-engine`. Only the engine's user and its group can enter that folder, so the service runs as that user, but may write to nothing except `/var/lib/nomon-metrics`. Put your user and your paths into the file, then:

<!-- not run: it installs a service, and needs an engine at work -->
```sh
sudo cp deploy/monitoring/nomon-metrics.service deploy/monitoring/nomon-metrics.timer /etc/systemd/system/
sudo systemctl enable --now nomon-metrics.timer
```

   After a minute `/var/lib/nomon-metrics/nomon.prom` has a line for each metric. If not, `journalctl -u nomon-metrics` says why. Without systemd, let another timer run `uv run --locked python -m nomon.metrics testnet ENGINE.DB NOMON.PROM`, as a user who may read the database and write to the folder.

2. Start the three containers:

<!-- not run: it starts the three containers of the kit -->
```sh
NOMON_METRICS=/var/lib/nomon-metrics docker compose --file deploy/monitoring/compose.yaml up --detach
```

3. Open `http://127.0.0.1:3000/d/nomon`. "Metrics written" has to be under two minutes. From another computer, reach it through SSH: `ssh -L 3000:127.0.0.1:3000 HOST`. Neither page asks for a password, and nobody can log in to the dashboard to change it. Do not open their ports to others.
4. Stop the timer (`sudo systemctl stop nomon-metrics.timer`) and wait 17 minutes. `NomonMetricsOld` fires 15 to 16 minutes after the last write, and has to stand under "Alerts that fire". Start the timer again.

The kit shows alerts and sends none. To get them on a phone, add your Alertmanager to `deploy/monitoring/prometheus.json`, under [`alerting`](https://prometheus.io/docs/prometheus/latest/configuration/configuration/#alertmanager_config).

On 2026-12-28 we walked the steps of that day on a new Debian 13 machine, with a database that no engine was writing. The dashboard showed the age of the weights about eight minutes after the start of the machine. **Not proven yet:** the kit beside an engine that judges rounds, and from a release. The rules are tested with a value on both sides of each limit (`deploy/check.sh alerts`).

## When an alert fires

| Case | First action |
|---|---|
| Weights are old | read `nomon status` and the outbox. Never send by hand before the chain was read back |
| Chain halted or upgraded | wait, and compare `spec_version`. [Check a new version](dependencies.md#a-new-runtime-of-the-chain) and make a dry run before the next real weights |
| An endpoint fails, or two differ | send nothing while two differ. Compare the hash of one final block with a third source |
| A test file of a source is gone | open its address by hand. If the host answers and only the file is gone, choose another small file for `sources/*.toml` |
| Round late | see which job runs. Publish late or void the whole round, and never drop single entries |
| Our machine fails jobs | look at memory, disk and the load of the machine. The engine repeats such a job by itself |
| A source is not understood | the round goes on without it, so its tasks may be fewer or others than those of the list maker. The event of the round (process `sources`) names the source, the line of our code and one example. If all of a source fails, take it for a fault of ours: compare the hash of the tasks with another validator before the weights go out, and repair the reader |
| Disk is full | move old round folders that the archive has. Never delete the database or its `-wal` file |
| A critical hole in Wasmtime or the kernel | pause the domains that it touches, update, restart, run the probe of the jail, end the pause. There are 24 hours |
| A recorder is quiet | read its journal. A day that nobody recorded cannot be fetched again |
| The metrics stand still | look whether the timer runs, and then whether the machine does |

## Pause new code

When new code from outside is a danger, one domain or all of them can be paused. No key is needed: a pause is a row in [`pauses.toml`](../pauses.toml), and whoever may merge into this repository can add one.

<!-- not run: the first command changes pauses.toml, which pauses a domain -->
```sh
uv run --locked python -m nomon.pause testnet --domains weights --hours 24 --reason "what is wrong"
uv run --locked python -m nomon.pause testnet
```

The first command adds a row that begins at the newest block, and the second says what is paused now. A pause ends at its last block, whether or not anybody is awake. It counts in the block in which the lists close, once in 7,200 blocks, so merge the row before that, and put the file into the release that runs (`/opt/nomon/validator/current/pauses.toml` on A). The engine reads it each time, so it needs no restart. In that round the domain gets no task and no codec of it runs, neither a new one nor one that was admitted before. An entry that opens then waits with its place, and comes in with the first lists after the pause. The round's page names the pause, and a validator that knows it refuses lists that pass over it. A round whose lists were closed before goes on: to stop its jobs, stop `nomon-engine.service`. The command refuses a pause that reaches no such block and says how many hours do. A pause lasts 72 hours at most, and another one of the same domain is refused without the address of a public report. Other domains go on, and the last good weights stay.
