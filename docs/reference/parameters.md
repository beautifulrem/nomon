# Parameters

**Reader:** anyone who needs the exact value. **Questions:** what is the value of a rule, how was it chosen, and which names do the rules list? **Owner:** Nomon maintainers. **Source:** `rules.toml`. **Review:** 2027-01-17.

Every constant of the protocol, generated from [`rules.toml`](../../rules.toml). No other page is typed by hand with these numbers. `ppm` is one millionth, so 10,000 ppm are 1%.

The status says how far a value can be trusted: *measured* comes from data of the outside world, *simulated* from a simulation on measured noise, *proposed* is reasoned and waits for a measurement, and *testnet* was confirmed there.

## Values

<!-- begin parameters -->
| Parameter | Value | Unit | Status | Reason |
|---|---|---|---|---|
| `max_entries` | 128 | entries per season and domain; an entry has one stake for all its tests, also when the holder changes | proposed | 128 is the most UIDs with two mechanisms (research/reports/05-chain.md). One entry per UID and season is an assumption: RQ-05 |
| `season_error_ppm` | 50,000 | ppm, probability | proposed | At most one season in twenty may see a false record in a domain. A policy choice |
| `margin_ppm` | 10,000 | ppm of the record's cost | simulated | Smallest gain worth paying for. research/record-rule |
| `ladder_step_ppm` | 5,000 | ppm of the record's cost | proposed | Resolution of the proven gain. Checked in phase 2 against the size of real records |
| `cap_ppm` | 250,000 | ppm of the record's cost | simulated | Limit of what one task can count for. Best of 10%, 25% and 50% over the three domains. research/record-rule |
| `start_cap_ppm` | 1,500,000 | ppm of natural-log gain over the start line; ceiling of the start-line credit bound | simulated | X3, research/record-rule/anchor.json. Covers cumulative multi-step gains up to 77.7% over the start line |
| `bets` | [1, 2] | bets on each task; the evidence is the mean of their wealth | simulated | X15, research/record-rule. A bet times (cap_ppm + the highest margin) must stay below 1, or one task could take everything |
| `tasks_per_round` | 24 | tasks per domain, each from a different project | simulated | A 5% gain is noticed in 5 to 7 rounds, but only about 1% of it is proven then (research/record-rule). Validator cost at this number is still unmeasured: phase 2, E9 |
| `full_gain_ppm` | 100,000 | ppm of the record's cost | proposed | Live proven gain at which a domain pays its whole share. X4: at half of it, slices of a 20% gain earn 1.31 to 1.49 times the whole. Set again from phase 2 records |
| `standing_ppm` | 20,000 | ppm of full_gain_ppm, counted for the holder of the record on top of its live gains | simulated | X4, research/reward-rules. With 2% doing nothing for 90 days earns 14% of a new 5% gain in native software; with 5% it earns 30%, and a quarter is allowed |
| `dry_rounds` | 60 | calendar rounds without a newly credited record in the domain | simulated | D140, two mainnet seasons. The timing exception is measured in research/record-rule/tables.md |
| `dry_share_ppm` | 500,000 | ppm of normal domain pay left during a drought | simulated | D140, keep half to reward maintenance. Burn the rest to avoid rewarding a rival domain |
| `decay_ppb` | 977,159,968 | ppb per round | proposed | Half-life of 30 days at one round a day; another round length needs another value. Set again from the pace of testnet records |
| `max_unpacker_bytes` | 4,194,304 | bytes | measured | X11: our unpackers have 247,851 bytes (native) and 12,412 bytes (weights), far below 4 MiB (research/wasm-cost/native, research/wasm-cost/weights) |
| `unpacker_share_ppm` | 10,000 | ppm of the unpacker's compressed size, charged to every task | proposed | Assumes one unpacker serves 100 updates. Phase 1 reports how sensitive the ranking is to it |
| `steer_pool_ppm` | 300,000 | ppm of miner emission | proposed | The owner's 70/30 rule. On chain: mechanism split [45875, 19660] |
| `domain_cap_ppm` | 200,000 | ppm of miner emission | proposed | The most stake can add to one domain |
| `season_step_ppm` | 50,000 | ppm of miner emission per season | proposed | The most one domain's steered share can move in a season |
| `half_support_ppm` | 100,000 | ppm of the subnet's alpha stake, owner excluded | measured | Backing that earns half the cap. Compared with holders on 139 live subnets. research/steering |
| `round_blocks` | 7,200 (720 on localnet) | blocks | proposed | One day. X9 |
| `open_blocks` | 1,800 (180 on localnet) | blocks after the cutoff | proposed | Until then an opened claim and its files must have arrived. X9 |
| `list_block` | 6,900 (690 on localnet) | blocks after the cutoff | proposed | Lists are closed |
| `list_deadline_block` | 7,100 (710 on localnet) | blocks after the cutoff | proposed | Last block in which the hashes of the lists count; the draw is at round_blocks. Later or never: the round is void |
| `start_block` | 7,500 (750 on localnet) | blocks after the cutoff | proposed | tasks.json is fixed; runs begin |
| `plan_block` | 10,800 (1,080 on localnet) | blocks after the cutoff | proposed | The registered hotkeys for the plan are read here. Also the target for publication |
| `publish_block` | 13,500 (1,350 on localnet) | blocks after the cutoff | proposed | Latest end of the exchange of results |
| `season_rounds` | 30 (3 on testnet, 3 on localnet) | rounds | proposed | Season of round r is r // season_rounds. Three on testnet, so that two changes of preference fit before the submission |
| `reveal_reserve_blocks` | 600 (60 on localnet) | blocks | proposed | Added to the time lock for a wrong guess of the time of the cutoff. X12 |
| `time_lock` | 1 | 1 time-locked claim on chain, 0 hash at the cutoff and the claim itself after the seal | proposed | X12, research/time-lock: 7 of 7 seals opened on time so far; decided on 2026-12-28 |
| `sealed_rounds` | 3 | rounds | simulated | X2, research/reward-rules: with 3% of the noise shared a follower gets at most 3.4% of the pay. Four and five rounds cost honest later entries pay |
| `term_rounds` | 20 | rounds in which the domain ran and the entry was scored, sealed ones included | proposed | Fallback of X9 |
| `growth_rounds` | 20 | rounds after a record in which its proven gain, and so its pay, can still grow | simulated | X1, research/reward-rules. The holder before it runs beside it for as long |
| `wait_rounds` | 3 | rounds after the first pass | simulated | X2, research/reward-rules. The longest that a record waits for an earlier entry whose code the winner's author could have read |
| `max_run_bytes` | 18,874,368,000 | bytes of old plus new tree in one run, counted once for every codec that reads them | measured | 18,000 MiB. X11: a codec that burns all its fuel takes 2.1 to 8.0 s per MiB on our server, so a run of the dearest domain alone takes its two cores 20.0 hours, within the 20-hour round budget (research/wasm-cost/rules.py). Decides how many entries start in a run |
| `screen_tasks` | 6 | tasks at the start of a round | proposed | Fallback of X10 |
| `screen_wealth_ppm` | 500,000 | ppm of the starting wealth, at the lowest margin | proposed | Below it the rest of the round is skipped for the entry. X10 |
| `project_min_days` | 90 | days | proposed | X13 |
| `young_project_days` | 365 | days | proposed | X13 |
| `young_projects_max` | 2 | tasks per domain and round from young projects | proposed | X13 |
| `source_max` | 12 | tasks per domain and round from one source, in a domain with at least source_max_from sources | proposed | X8 |
| `source_max_from` | 3 | sources that the rules list for the domain | proposed | With two sources the limit would make a domain insufficient whenever one of them is quiet. X8 |
| `sample_bytes` | 8,388,608 | bytes of each side of a task in AI weights | measured | Independent pieces of this size cost 0.2% more on a whole model. research/weight-steps |
| `max_task_bytes` | 1,073,741,824 | bytes, old plus new tree | proposed | Largest pair in the domain study: 774 MiB |
| `large_task_bytes` | 268,435,456 | bytes, old plus new tree | proposed | At most one task above it per round, all domains together. X9 |
| `max_package_overhead_bytes` | 134,217,728 | bytes of one package that are not content: headers, directories, padding, zeros at the end | proposed | 128 MiB. A tar header, a member of a .deb and a compressed stream each count 512 bytes, so a package has at most 262,144 of them |
| `max_window_log` | 27 | power of two, in bytes, of the largest window or dictionary that compressed data may ask for | proposed | 128 MiB, where the zstd decoder itself stops unless told otherwise. xz -9 asks for 64 MiB |
| `max_tar_extension_bytes` | 1,048,576 | bytes of one extension header of a tar: a long name of GNU tar or a pax header | proposed | A path has at most 1,024 bytes. The rest is room for the other records of pax, which are not read |
| `guest_memory_bytes` | 1,073,741,824 | bytes | measured | Two jobs fit into the server. X11: our engine for native software needs 473 MiB at most on the pairs of the study (research/wasm-cost/native) |
| `fuel_pack_fixed` | 792,000,000,000 | fuel for one job that packs, whatever its size | measured | X11: larger of native (792.8B over 78 pairs, set by derailed_k9s; 304B without it) and weights (9.2B over 102 8 MiB tasks), giving every pair at least 1.50x its need (research/wasm-cost/rules.py) |
| `fuel_pack_per_mib` | 1,820,000,000 | fuel for each MiB of old plus new tree, rounded up, beside the fixed part | measured | X11: larger of native (1.814B/MiB over 78 pairs) and weights (1.084B/MiB over 102 8 MiB tasks), 1.5 times all fuel divided by all MiB (research/wasm-cost/rules.py) |
| `fuel_unpack_fixed` | 19,200,000,000 | fuel for one job that unpacks, whatever its size | measured | X11: larger of native (19.21B over 78 pairs, set by biomejs_biome; 15.6B without it) and weights (7.88B over 102 8 MiB tasks, set by allenai_OLMo-2-0425-1B) (research/wasm-cost/rules.py) |
| `fuel_unpack_per_mib` | 370,000,000 | fuel for each MiB of old plus new tree, rounded up, beside the fixed part | measured | X11: larger of native (135.4M/MiB over 78 pairs) and weights (369.7M/MiB over 102 8 MiB tasks: 48 study pairs plus 54 weight-factor tasks), rounded up so both start lines pass with >= 1.5x reserve (research/wasm-cost/rules.py) |
| `min_fuel_per_second` | 2,200,000,000 | fuel per second of the slowest machine that a round allows for; after that a job ends with I_TIMEOUT | measured | A third of the 6.6 billion of our server, the slower of our machines (X11, research/wasm-cost/native) |
| `max_packer_bytes` | 16,777,216 | bytes | measured | X11: twice our largest module, never less than this. The largest has 954,186 bytes, so this floor decides (research/wasm-cost/native) |
| `max_functions` | 20,000 | functions in one module | measured | X11: ours have 436 and 19. A module with this many compiles in 4.3 s on our server (research/runner, 0 and 10 parameters) |
| `max_locals` | 1,000 | locals in one function, parameters included | measured | X11: ours have 80 at most. The dearest module with this many in every function compiles in 14 s on our server (research/runner, 998 locals) |
| `max_table_entries` | 10,000 | entries of the one table that is allowed | measured | X11: ours have 32 and none. 1,000 segments that each fill such a table take 0.5 s on our server (research/runner, fullest table) |
| `max_items` | 1,000 | entries in each other section of a module | measured | X11: ours have 12 at most. As many types with 1,000 values each compile in 4.9 s on our server, as many entries in another section in 0.1 s (research/runner, most types to most exports) |
| `max_function_weight` | 400,000 | bytes + width * steps + dear operators + values that calls move, of one function (docs/engine.md, section 3) | measured | X11 and research/runner: all 492 single-operator and pair functions at this weight compile within 1.9 s, 7.6 MB code and 582 MiB peak on our server |
| `max_module_weight` | 10,000,000 | sum over all functions | measured | X11 and research/runner: all 114 dearest modules at this weight compile within 42 s and run with a 1 GiB guest under 1,246 MiB on our server and 1,151 MiB on arm64 Linux |
| `weight_beside` | 32 | values of a function beside its locals and its operand stack | measured | research/runner: calibrated across the 114 dearest modules under the 1,408 MiB jail cap |
| `weight_entry` | 8 | steps of a function before its first operator; weight of a value that a call hands over or gets back | measured | research/runner: calibrated across the 114 dearest modules; 25 multi-value call modules compile within 5.0 s and 102 MiB peak on our server |
| `weight_library` | 4 | steps of an operator that the runtime serves: call_indirect, ref.func, and every operator on tables, memory size and whole ranges of memory | measured | research/runner: calibrated across the 114 dearest modules under the 1,408 MiB jail cap |
| `weight_dear` | 24 | weight of an operator that becomes many instructions of the processor, beside its bytes | measured | research/runner: calibrated over all 396 operators and 96 conversion pairs; all 72 dear operators keep every function under 2.4 s, 8 MiB code and 640 MiB |
| `max_stack_bytes` | 1,048,576 | bytes | proposed | X6 |
| `max_compile_seconds` | 240 | seconds; I_TIMEOUT after that | measured | research/runner: four times the slowest compilation (60 s beside other work, 42 s alone) of all 114 dearest modules within the weight limits on our server |
| `max_manifest_bytes` | 65,536 | bytes | proposed | Also the limit for LICENSE. The longest common licence, GPL-3.0, has 35,149 bytes |
| `max_redirects` | 3 | redirects of one download, or of one question to a source | proposed | GitHub and Hugging Face need one or two |
| `max_first_byte_seconds` | 60 | seconds from asking one address to the head of its reply | proposed | Name, connection and TLS included. Each redirect starts again |
| `max_bundle_seconds` | 600 | seconds for the four files of a bundle together | proposed | 35 kB/s are enough for the largest bundle |
| `max_preference_bytes` | 4,096 | bytes | proposed | A preference has under 400 |
| `max_round_file_bytes` | 16,777,216 | bytes | proposed | 128 entries with 96 tasks give about 6 MB of results |
| `max_record_item_seconds` | 172,800 | seconds since a source named an item | proposed | An item that still fails then is given up, and the run names it: a page that is broken for good must not be asked for ever. Two days, so that a source that is down for a day loses nothing, and because the cache of PyPI may show the page of a project for a day as it was before a change |
| `max_record_failures` | 10 | items of one source that fail one after the other | proposed | Then the source itself is broken, and the run of its recorder ends as failed. An item that failed in an earlier run does not count while the source answers for another |
| `max_record_wait_seconds` | 86,400 | seconds | proposed | The longest pause that a source can ask of a recorder, whatever its reply says |
| `max_record_bytes` | 20,000,000,000 | bytes on disk for the records of all sources together | proposed | A third of the disk of our server. The records of the first six hours took 56 MB |
| `record_warn_ppm` | 800,000 | ppm of the disk, and of max_record_bytes | proposed | From here on every run of a recorder says that the disk is filling |
| `record_stop_ppm` | 900,000 | ppm of the disk, and of max_record_bytes | proposed | From here on no recorder starts a run |
| `record_quiet_warn_seconds` | 21,600 | seconds since the last good run of a recorder | proposed | From here on the hourly check warns. The slowest source is asked every two hours |
| `record_quiet_alarm_seconds` | 86,400 | seconds since the last good run of a recorder | proposed | From here on the check fails and somebody is woken: a day that nobody recorded cannot be fetched again |
<!-- end parameters -->

## Values on chain

These are not in `rules.toml`. The owner of the subnet or the chain sets them, and [the reading](../../state.toml) has the block.

<!-- begin chain-values -->
Testnet, read at block 8,762,246, `0x7e2d72da145a5b243170e0a9a75091bd658c14021e745dc5a91ac3c9da87b11e`, with `uv run --locked deploy/state.py testnet`.

| Value | On chain |
|---|---|
| Subnet | 772 |
| Registered at block | 8,730,599 |
| Emission since block | not yet |
| Split of the emission | mechanism 0: 70.0%, mechanism 1: 30.0% |
| Keys | 13 |
<!-- end chain-values -->

## Lists

<!-- begin lists -->
| List | Names | What it is for |
|---|---|---|
| `subnets` | `sn127` | Subnets whose miners supply tasks. Each is one source and one project (TSK-10) |
| `code_hosts` | `github.com`, `gitlab.com`, `codeberg.org`, `bitbucket.org`, `salsa.debian.org`, `gitlab.freedesktop.org`, `gitlab.gnome.org`, `invent.kde.org`, `framagit.org` | Where an address names the project itself, so that one tool in Debian, PyPI and GitHub is one project. The hosts with the most packages; X8 shows which are missing |
| `licences` | `0BSD`, `Apache-2.0`, `BSD-2-Clause`, `BSD-3-Clause`, `ISC`, `MIT`, `MPL-2.0`, `Zlib` | SPDX names that a submission may carry. All allow anybody to mirror, use and ship the winner, also inside closed products. RQ-17 |
| `task_licences` | `0BSD`, `AGPL-3.0-only`, `AGPL-3.0-or-later`, `Apache-2.0`, `Artistic-1.0-Perl`, `Artistic-2.0`, `BSD-2-Clause`, `BSD-2-Clause-Views`, `BSD-3-Clause`, `BSD-3-Clause-Open-MPI`, `BSD-Attribution-HPND-disclaimer`, `BSL-1.0`, `CC-BY-4.0`, `CC-BY-SA-4.0`, `CC0-1.0`, `CDLA-Permissive-2.0`, `EPL-2.0`, `EUPL-1.2`, `GPL-1.0-or-later`, `GPL-2.0-only`, `GPL-2.0-or-later`, `GPL-3.0-only`, `GPL-3.0-or-later`, `ISC`, `LGPL-2.0-only`, `LGPL-2.0-or-later`, `LGPL-2.1-only`, `LGPL-2.1-or-later`, `LGPL-3.0-only`, `LGPL-3.0-or-later`, `LPPL-1.3c`, `MIT`, `MIT-0`, `MPL-1.1`, `MPL-2.0`, `MulanPSL-2.0`, `NCSA`, `OFL-1.1`, `PSF-2.0`, `PostgreSQL`, `Python-2.0`, `Unicode-3.0`, `Unicode-DFS-2016`, `Unlicense`, `Vim`, `WTFPL`, `Zlib`, `bzip2-1.0.6` | SPDX names of free and open licences that a package in native software or Android may carry (OSI, FSF, DFSG). Receipts publish hashes and official links only (D12, LAW-02) |
| `task_exceptions` | `Autoconf-exception-2.0`, `Autoconf-exception-3.0`, `Bison-exception-2.2`, `Classpath-exception-2.0`, `FPC-exception-2.0`, `Font-exception-2.0`, `GCC-exception-2.0`, `GCC-exception-3.1`, `LLVM-exception`, `Linux-syscall-note`, `OCaml-LGPL-linking-exception`, `OpenSSL-exception`, `Qt-GPL-exception-1.0` | SPDX WITH exceptions allowed alongside an open licence in task_licences |
| `task_closed_words` | `commercial use requires permission`, `educational use only`, `for educational purposes only`, `functional source license`, `non-commercial`, `noncommercial`, `proprietary and confidential`, `proprietary license` | Lower-case phrases whose presence in a licence text disqualifies a task package as non-open (D170) |
| `weights_licences` | `apache-2.0`, `mit`, `bsd-3-clause`, `cc0-1.0`, `cc-by-4.0` | What the page of a model at Hugging Face may declare, on both sides of a task, in the spelling of the pages. The open list of research/domain-study |
<!-- end lists -->
