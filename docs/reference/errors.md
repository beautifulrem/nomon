# Errors

**Reader:** someone who got a code. **Questions:** what does this code mean, who carries it, and what do I do now? **Owner:** Nomon maintainers. **Source:** `spec/codes.py`. **Review:** 2027-01-17.

A refusal always has exactly one of these codes. The list is closed, and a retired code is never used again. The first letter says where it happened: **C**ommitment, **F**etch, **B**undle, e**X**ecution, **T**ask, **R**ecord, **W**eights, **P**reference, **I**nfrastructure.

<!-- begin codes -->
| Code | Meaning | Who carries it | What to do |
|---|---|---|---|
| `C_FORMAT` | commitment cannot be parsed | miner | Send the commitment with `nomon submit`. It writes the only accepted form. |
| `C_VERSION` | unknown version | miner | Update your checkout, then enter again next season. |
| `C_LATE` | claim not readable by block 1,800 of the opening round | miner; the entry is over and counts as an entry of its season | Submit again next season. `nomon submit` prints the time at which the seal opens. |
| `C_EARLY` | claim set to open sooner than the seal allows | miner; the entry is over and counts as an entry of its season | Submit again next season, and do not set the opening time by hand. |
| `C_MISMATCH` | claim does not match the hash, or names another hotkey | miner | Sign with the hotkey that the bundle names, and do not change the bundle after you submit. |
| `C_SECOND` | a second entry in one season | miner | Wait for the next season, or enter with another registered hotkey. |
| `C_UNREGISTERED` | the hotkey has no UID at the cutoff | miner | Register the hotkey before the cutoff. Check it with `btcli subnets metagraph N`, where N is the number of the subnet. |
| `F_UNREACHABLE` | host does not answer | nobody while it is tried again; miner, if the files have not arrived by block 1,800 of the opening round | Open the four addresses from another network. Keep the files there for the whole opening window. |
| `F_ADDRESS` | private address, too many redirects, not HTTPS | miner | Serve the files over HTTPS from a public host, with no more redirects than the rules allow. |
| `F_SIZE` | larger than stated | miner | Upload the files again. Each needs the size that `manifest.json` states. |
| `F_HASH` | content does not match its hash | miner | Upload the exact files of the bundle. Turn off anything on the host that rewrites them. |
| `B_MANIFEST` | wrong key, type or value | miner | Build the bundle again with `python -m nomon.bundle` and upload all four files. |
| `B_SIZE` | a module is over its limit | miner | Make the module smaller. The limits are `max_packer_bytes` and `max_unpacker_bytes`. |
| `B_MODULE` | not valid Wasm, or a feature, import or count that is not allowed | miner | Build for `wasm32-unknown-unknown` and import only the five functions of the module `nomon`. |
| `B_COMPILE` | asks more work of the compiler than is allowed, or the compiler refuses it | miner | Split large functions, and look at the weight limits of functions and modules. |
| `B_LICENCE` | licence missing or not on the list | miner | Choose a licence from `list.licences`, and put its full text into `LICENSE`. |
| `B_KNOWN` | same modules as an earlier entry of another hotkey | miner | Enter your own work. A copy never starts. |
| `X_FUEL` | out of fuel | miner | Do less work per byte. `nomon score` shows the fuel of both jobs. |
| `X_MEMORY` | asked for more memory than allowed | miner | Read the input in parts. `nomon score` shows the peak. |
| `X_OUTPUT` | wrote more than allowed | miner | Check the end condition of your loop. The limit of an unpacker is the size of the new tree. |
| `X_BAD_CALL` | host call with a bad address or length | miner | Check the offset and the length of every host call against `memory`. |
| `X_TRAP` | the program stopped itself, or its own error code | miner | Run the same update with `nomon score` and handle the case that stopped it. |
| `X_HASH` | the result is not the new tree | miner | Compare the restored tree with the new one on your computer, and look at the first byte that differs. |
| `X_UNSTABLE` | different results on two machines, also when repeated | miner; the entry is refused, a record ends as after a failed re-test | Remove what may differ between machines, such as the bits of a NaN. |
| `T_SIZE` | task over the size limit, or a second large task in one round | nobody; next in order | Nothing. The next candidate takes its place. |
| `T_EARLY` | content was public before the cutoff | nobody; not listed | Nothing. The update cannot be a task. |
| `T_PROJECT` | project already in this evaluation, below the age floor, or over the limit for young projects or for one source | nobody; not listed, or next in order | Nothing. The next candidate takes its place. |
| `T_TERMS` | the rules do not list this source for the domain, or its terms do not allow the use | nobody; not listed | Nothing. To propose a source, open the issue *Change of a rule*. |
| `T_GONE` | file vanished or changed after listing | nobody; next in order | Nothing. The next candidate takes its place. |
| `T_FORMAT` | package cannot be unpacked exactly | nobody; next in order | Nothing. The next candidate takes its place. |
| `T_SAME` | old and new content are equal | nobody; next in order | Nothing. The next candidate takes its place. |
| `T_FEW` | too few projects; domain `insufficient` | nobody | Nothing. The domain waits for the next round, and evidence stays as it was. |
| `R_BEATEN` | record passed on | holder; credit fades as before | Enter an improvement next season. Credit that you have earned goes on fading as before. |
| `R_FAILED` | holder failed the re-test | holder; the first failed task ends the record | Repeat the failed task with `nomon score`, repair the codec, and enter it again next season. |
| `R_LEFT` | hotkey deregistered | holder | Nothing brings the credit back. Register again to enter something new. |
| `R_BROKEN_TERMS` | disqualified, with the term that was broken | holder | Read the named term. You can object as the page on rules and terms says. |
| `R_NOT_REBUILT` | the source does not give the same modules | holder, after the grace period | Publish the source and the build image that give the same two modules before the grace period ends. |
| `W_KEY` | our version key is lower than the chain's | nobody; no weights are sent | Validator: update to the release that the chain asks for. |
| `W_CHECK` | the vector failed a check | nobody; the last good vector stays | Validator: keep the last good vector, and report the check that failed. |
| `W_UNCONFIRMED` | chain does not show what was sent | nobody; sent again | Validator: read the chain again. The publisher sends the same vector once more. |
| `P_FORMAT` | not in the exact form of a preference | staker; the older preference stays | Write the text with `nomon prefer`. |
| `P_DOMAIN` | names a domain that the rules do not have | staker; the older preference stays | Use the names of the domains in `rules.toml`. |
| `P_SHARES` | the shares are more than 1,000,000 ppm together | staker; the older preference stays | Lower the shares until their sum is at most 1,000,000 ppm. |
| `P_FOREIGN` | made for another network or subnet | staker; the older preference stays | Sign for the network and the subnet where you hold the stake. |
| `P_SEASON` | expires in a later season than the one in which it came | staker; the older preference stays | Sign again, with an `until` in the current season. |
| `P_EXPIRED` | came after its last block | staker; the older preference stays | Sign a new preference with a later `until`. |
| `P_REPLAY` | its nonce is not above the last one of this coldkey | staker; the older preference stays | Sign again. `nomon prefer` takes the number of the newest final block as the nonce. |
| `P_SIGNATURE` | not signed by the coldkey that it came with | staker; the older preference stays | Sign with the coldkey that holds the stake. |
| `P_HOTKEY` | came from a hotkey that holds no stake of its own | staker; the older preference stays | Sign with the coldkey, not with the hotkey. |
| `P_LOG` | an entry of the log was changed, removed or moved | who keeps the log; nothing is computed from it | Do not use this log. Ask for the one whose hash stands in the signed `round.json`. |
| `I_TIMEOUT` | wall clock | run again; miner if it repeats | The host runs the job again. If it repeats, make the codec faster. |
| `I_STACK` | native stack overflow | run again; miner if it repeats | The host runs the job again. If it repeats, use less recursion. |
| `I_HOST` | crash, disk, memory of the host | run again; miner if it repeats | The host runs the job again. Validator: check disk, memory and the log of the machine. |
| `I_DISAGREE` | two validators got different results, and the difference went away when repeated | nobody; the repeated result counts | Validator: keep both results, and report the difference. |
| `I_LIST` | lists not on chain by `list_deadline_block` | nobody; the round is void | Nothing. A void round changes no record. |
| `I_CHAIN` | stale or contradictory chain data | nobody; wait | Wait and try again. If it stays, compare two endpoints. |
<!-- end codes -->
