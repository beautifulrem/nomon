# First reading

Recorded after verifying the package and reading the six contract files, before opening the case data. Numbers identify observations, including questions resolved by later passages.

1. README, Run the cases. The envelope is specified but most argument and return object names are implicit. For example, clock returns two numbers without specifying tuple versus map.
2. README, Run the cases and formats §1. Canonical form applies to embedded files. A spaced outer request should still work even though a spaced manifest fails.
3. README, Bytes and fields and formats §1. Untyped decode accepts an empty string or an unescaped accented character. A typed name rejects both. A U+2028 in untyped text needs literal encoding.
4. README, Bytes and fields and formats §4. A repeated path takes its last content for tree but fails for an archive. It is unclear whether tree strips a leading ./ or checks file ancestry, e.g. a and a/b.
5. schema.json, order and domains. The visit order begins with native while byte-sorted file rows begin with android. Two equal numeric indices in one domain fail strict order.
6. README, Bytes and fields and formats §8. A failed result with memory still set is forbidden in §8 but omitted from the checker null list. A successful check need not have an output.
7. schema.json, patterns.account and formats §1. An address with the right alphabet but a bad checksum fits the schema. No checksum method is supplied.
8. README, read_text and schema.json, address. The regex accepts a..b, port 0 and encoded dots such as %2e. Empty labels are separately forbidden, and retrieval checks differ from syntax.
9. README, read_text and formats §2. A bar is necessary for version detection. n1z| has an unsupported letter while n1z alone is malformed. The status of n01c is less clear.
10. README, read_preference and formats §6. An unknown name plus a missing known name should give P_DOMAIN. A malformed decimal on that unknown line raises a precedence question.
11. README, preference and formats §6. No signature verification method or key material is provided. A well-formed but wrong signature needs an observation to distinguish it. An invalid prior row should collapse to P_LOG.
12. formats §6, Snapshots and rules.toml param.season_rounds. Testnet uses 3 instead of 30. At season zero a snapshot can be negative, outside the wire int range.
13. README, clock and formats §2. At a cutoff use the next cutoff. At the exact quicknet second use that round. Before quicknet genesis the minimum round is implicit.
14. README, enter and formats §2. The reserve affects planning but the minimum time is exactly the seal duration after cutoff. Equality at the last opening moment passes.
15. README, delivery and formats §3. An observed body shorter than size with matching hash meets the checker upper bound but fails the full retrieval rule. Offline hostname resolution is unspecified.
16. README, manifest and admit and formats §3. An unlisted licence can pass structure yet fail admission. No accepted value for terms beyond the int schema is specified.
17. README, starts and engine §5, Sealed entries. The forced start when nothing runs appears to ignore baseline codecs. A pair in a zero-byte domain might or might not count as in progress.
18. README, project and engine §6 step 0. A publisher name Acme/One suggests huggingface:acme. Whether to keep the source prefix is implicit in the shorter text.
19. README, eligible and order and engine §6 steps 1–4. Eligibility mentions a block hash without using it. A listed source empty today still counts for the source cap. A trace earlier than cutoff is outside the shorter eligibility test.
20. README, fix and engine §6 steps 4–5. On a missing second observation it is unclear whether to emit the first accepted position or only completed domains. A short domain releases its large slot.
21. README, Score and evidence and formats §5. A challenger failing on a task where its rival fails could get either null or minus cap. The missing rival rule comes first in saving.
22. README, result_row. An invalid unpack code behind a pack failure could be ignored by first failure or rejected by validation. The treatment of an ok report missing fuel before a hash mismatch needs care.
23. README, saving. For a loss by exactly a factor of two the residual is zero and only the doubling incurs the extra unit. Negative relative savings round down even for a loss by one byte.
24. README, bet. The additional start bet is tested against retained scaled bets. A rejected original bet of 2 can leave a scaled 4 plus an allowed 6. Wealth peaks start at Q even if all comparisons lose.
25. README, Replay a contest steps 1–2. Domain insertion order is significant even though canonical JSON sorts keys. A stored state with native then android can lose this order after serialization.
26. README, Replay steps 1–2 and engine §5, Season. An opening deferred through a void seems charged to its original season even if a new season began. An old refusal may still remove a record after its opening window.
27. README, Replay steps 2–4. When a fetched bundle disappears from the next list, exclusion by current fetched status may allow a waiting entry to start. An older expired entry's evidence may need its state changed too.
28. README, Replay steps 3–4 and formats §5. A record with one zero-credit grant still has a nonempty gains list. It can potentially grow and require the previous codec.
29. README, Replay step 5 and engine §5, Order of evidence. A screened round counts once too. A failure on task 7 retains the first batch's counters but not its wealth updates. Initial wealth storage for an immediately failed entry is unspecified.
30. README, Replay steps 5–6 and engine §3, No task may disappear. A start failure when another holder runs might void both comparisons or just the start comparison. A previous failure has its own explicit exception.
31. README, Replay step 6 and engine §5 rule 2. A delaying entry on its final term round may get another chance to delay before expiration. A winner's waited and domain waited may differ after an eligibility change.
32. README, Replay steps 6–7. If two holders fail across domains, failure selection order and record emission order are distinct. The end row's hotkey and bundle values are not explicit.
33. README, Replay after step 7 and engine §5 rule 5. On departure of the last codec only the faded part transfers, including rounding of fractional remaining credit. A later removal must not transfer the grant twice.
34. README, step and history and formats §8, Test vectors. The shorter history description mentions only state hashes. Full history requires claims and plans. A first void has no previous object to repeat.
35. README, round and history. It is unclear if shares includes all domains, vacant values or only active hotkey maps. A void stored round has fresh plan inputs unlike a compact void.
36. README, Rewards and formats §7. A zero-credit grant on the last codec could still qualify for standing. Several grants to one hotkey should be summed before rounding.
37. README, steer and formats §6, The season file. A fractional unit of support may round away in the published file but the checker requests exact fractions. A silent wallet still increases the denominator.
38. README, weights and formats §7. An owner may appear among recipients, and missing recipients transfer to the owner before scaling. Duplicate UIDs with distinct hotkeys are not addressed.
39. README, raw_u16 and engine §7. The calculation changes strictly above 32768, and tie handling here differs from the ties-to-even plan calculation. A vector of all zeros has no usable divisor.
40. coverage.json, rules and codes. The index groups multiple file rules and mentions raw upscaling indirectly. A fail label such as digest-1 may be a different valid result, not an error.
