# Nomon checker contract

Start with `manifest.json`. Check the plain SHA-256 of every named file over its bytes.
Use the version in `rules.toml`, section `meta`. For a parameter take `testnet` when present
and `value` otherwise. Keep domain order from `schema.json`. Use the domain weights from
the TOML. `formats.md` gives wire formats and the reasons for refusal. `engine.md` lists
the effective parameters. The full edition adds the engine chapters after that list.
References to source files, studies and decisions are for background.
All inputs here are examples. No key, network, downloaded file or execution of a codec is needed.

## Run the cases

Each LF-terminated line of `vectors.jsonl` holds `id`, `fn`, `in`, `v` and either `out` or `error`.
Run each case from scratch. For the batch interface the executable gets the absolute path of
`rules.toml` as its only argument. It can read `schema.json` beside it. Read the same lines
on standard input with `out` and `error` removed. Until EOF, write one compact UTF-8 JSON
object per line, in order, with just the same `id` and either `out` (including null) or
`error`. Write diagnostics only to standard error. Exit successfully even for a refusal.
Return the listed code on refusal and `invalid` for other invalid inputs. Compare values
exactly, including types, array order and all keys. Object key order matters only inside
wire data and hashes. Use arbitrary precision integers, mathematical floor for division,
exact fractions for support and claims, M = 1000000 and U = 1000000000.

`coverage.json` indexes cases by rule and reason. For a total function, the negative
case shows a non-match, exclusion, opposite side of a threshold or different hash domain.
For `fix`, `few` means `T_FEW`. An execution, fetch or chain observation supplied in the
input tests the decision *given* that observation. In particular an infrastructure code in
`result_row` tests clearing a failure's numbers. It cannot establish what happened on a host.

## Bytes and fields

- `decode` reads `hex` as bytes with a limit of 1000 bytes. Apply only canonical JSON.
  Allow null, strings, lists, ASCII-keyed objects and integers in the schema's signed range.
  Use UTF-8 without BOM, no normalization or escaping of non-ASCII characters, escape quote
  and backslash, use the short escapes for backspace, tab, LF, form feed and CR, and lower
  case four-digit Unicode escapes for the remaining controls below space. Reject lone
  surrogates, duplicate keys and any change on re-encoding. Printable text constraints
  apply to typed fields only. File size limits include equality.
- `digest` hashes arbitrary bytes from `hex` under `name`. `tagged` joins `nomon:<kind>:1`
  and the parts with one LF between strings and no trailing LF, then hashes the UTF-8 bytes.
  An empty parts list hashes the prefix alone. `tree` takes [path, content hex] pairs,
  last value per path, and returns the stream in hex. An empty stream is valid.
- `file` takes `name`, UTF-8 `text` and byte `limit`. Check canonical form, the type, order
  and conditions below, then return the digest under the name. Use `handed_in` in the
  schema for errors, otherwise `invalid`. `manifest` is the same for a manifest under
  `max_manifest_bytes`. It checks structure only.
- In `schema.json`, a string names an inclusive range or a full-match regular expression.
  A trailing question mark or an object with only key `?` allows null. A one-element
  array describes zero or more elements. Longer arrays describe exact tuples.
  A sole key in angle brackets declares a map with that key type. All other objects
  have exactly the keys shown. Lists named in `order` increase strictly by the given
  tuple, numerically for integers and in byte order for strings. A dotted path selects
  the nested list in each object. A numeric key selects an array element from zero.
- A pack or unpack job needs two inputs, a check job none. Only unpack has non-null
  `expect`. In a failed `result`, compressed, fuel and output must be null. For `results`,
  `score` and the result in a receipt, cost, both fuels, both hashes and patch bytes must
  all be present on success and all null on failure. A preference signature is null exactly
  for a remark. Every candidate, task, passed row and receipt task needs nonempty old and
  new files. No two selected tasks share a domain and project.
- `read_text` splits at vertical bars. A head matching `n[0-9]{1,9}[a-z]` followed by a bar
  with an unsupported version or letter gives `C_VERSION`. All other defects give `C_FORMAT`.
  Return [letter, fields...] in schema order, parsing integer fields as unsigned canonical
  decimals in range. Match the entire address pattern, apply the length and dot-segment
  checks in formats section 2 and require a path segment of forty lower-case hex digits
  on all `moving` hosts and their subdomains.
- `read_preference` follows formats section 6. Decimal fields have no sign, no leading
  zero except zero itself and at most sixteen digits. Check the three header numbers
  against the integer range. After the header accept only lowercase word and number
  pairs, one space between, no final LF. Check unknown names before checking order and
  completeness, then the sum. Return the header values and a `domains` map.
- `preference` replays `prior` as in formats section 6, checking `known` is null or a hash
  seen in that log. Check the new message for the supplied network, block and signature.
  Use `coldkey` when given, otherwise `5FEcjV2ajPK2aeBy6xmQAWqViMX3sD7xixqS46yP8c7L8pHZ`.
  Compare the genesis without its leading `0x`. A null signature represents an authenticated
  remark. A different owner and zero stake give `P_HOTKEY` after message checks. Refuse a
  decreasing block with `P_LOG`. Return the appended row, numbered from zero.

## Entries and tasks

- `clock` returns [cutoff round, quicknet round]. The first is the first cutoff
  strictly after `block` (minimum round zero). The second is one plus
  ceil((time − 1692803367) / 3), without clamping before genesis. Round n has cutoff
  `first + n * round_blocks`. `season_at` floors (block minus first) divided by the
  blocks per season, also before round zero. `snapshot_blocks` returns the three
  blocks in ascending order as in formats section 6.
- Commitment fields are [kind, bytes in hex, quicknet round or null]. `is_entry` returns
  zero only for a nonempty list entirely of valid raw validator texts. `reveal` returns
  one only for a single raw claim with matching plain hash. `enter` checks registration,
  prior entry and the commitment at cutoff. `open_claim` returns a parsed claim after
  opening checks. Use formats section 2, with `time_lock` defaulting to one here.
  Under time lock compare publication time with `last_moment`. Under hash first compare
  `reveal_block` with the inclusive interval beginning at `opening_cutoff`.
- `licensed` requires a listed exact licence and a nonempty text. `delivery` checks the
  HTTPS URL, whole response status (200), byte count at most `size` and matching hash,
  in order. Success for these and `enter` is null. `admit` checks a manifest for the
  account above, licence, LICENSE size against the manifest limit, then module sizes.
  A previous entry of another account with both module hashes identical gives `B_KNOWN`.
  Return the manifest digest. `module` compares an observed count or weight to the
  named inclusive maximum. Success is null, excess weight gives `B_COMPILE` and excess
  count gives `B_MODULE`. Raw module measurement is outside this interface.
- `order_entries` returns hotkeys sorted by place as in formats section 5. The tie
  digest uses the hash at `cutoff_round`. `starts` takes [entry, domain, sealed bytes]
  in that order. Charge each domain's round bytes once per codec and per pair in progress.
  Skip zero-byte domains. Each new pair costs its sealed and round bytes. Exceeding
  `max_run_bytes` closes that domain to further starts. If none starts and none runs,
  start the first nonempty pair anyway. Return [entry, domain] pairs.
- For `project`, lowercase each address of an ordinary package and
  match the prefix `(?:[a-z+]+://|git@)(?:www\.)?([a-z0-9.-]+)(?:/|:)([^/\s]+)/([^/\s?#]+)`.
  Take the first listed host whose owner is outside apps, marketplace, orgs, sponsors
  and users. Strip one terminal `.git` from the repository. Fall back to lowercase
  source and name joined by a colon. For a weights publisher use only the name before
  the first slash. A listed subnet always uses its source alone.
- `eligible` tests only listed source for domain, strict publication and first seen
  cutoffs, then minimum age in days of 86400 seconds. Return null or the first refusal.
  `order` assumes already eligible candidates and returns [project, source, version_new]
  triples for every domain. Rank by the tagged select hash of block hash, domain,
  source and project. First take one per domain and project by minimum publication
  time, then source, then new version. For a listed subnet instead minimize the select
  hash with new version appended as another part. Keep the first input on ties.
  Both operations require an exact lower-case block hash. For `sample_offset` take the
  tagged sample hash of block hash, project and revision as a big-endian integer.
  Reject length below `sample_bytes` with `T_SIZE`. Reduce modulo length minus
  sample bytes plus one, then round down to a multiple of four.
- `fix` draws the same order. Outcomes are [domain, zero-based position, code, combined
  tree bytes or null]. Visit in schema domain order. Check source and young caps before
  asking for an outcome. The source cap applies from `source_max_from` listed sources.
  Young means strictly younger than `young_project_days` at cutoff. Count accepted
  tasks only. Stop immediately at a missing observation with `needed` set to the pair.
  After a successful observation, skip with `T_SIZE` above `max_task_bytes`, or
  above `large_task_bytes` if another large task occupies the round's single slot.
  Stop each domain at `tasks_per_round`. Return accepted positions, ordered passed
  [position, code] pairs, insufficient domains in visit order and null when no pair
  is needed. An insufficient domain releases its large slot and clears its tasks.

## Score and evidence

`job_limits` takes `kind` (`check`, `pack` or `unpack`) and nonnegative `old_bytes` and
`new_bytes`. Let m be ceil((`old_bytes` + `new_bytes`) / 1048576). For `check`, `fuel` is
zero; otherwise `fuel_<kind>_fixed` + `fuel_<kind>_per_mib` × m. Return `compile_ms` as
`max_compile_seconds` × 1000, `fuel` as a decimal string, `memory` as `guest_memory_bytes`,
`output` as `new_bytes` and `wall_ms` as `compile_ms` + ceil(`fuel` × 1000 / `min_fuel_per_second`).

`cost` returns the ceiling of unpacker bytes times `unpacker_share_ppm` divided by M as
`charged_bytes`, and its sum with patch and framing bytes as `cost`. Reject negative
counts and a nonpositive total. `result_row` uses charged bytes directly. Require a valid
expected digest and a positive integer rival cost when non-null. Take the first failure
(pack first, then unpack), rejecting codes outside ok, X and I. A successful pack needs
an unpack report. If both succeed require outputs with valid digests and both fuels.
An unpack hash mismatch gives `X_HASH`. Otherwise take patch size and hash from pack,
output hash from unpack and calculate cost. Preserve job domain, entry, round, index,
role and both fuel strings, applying formats section 5 for nulls. Compare only challengers.

`saving` returns [relative saving, log gain]. For a missing rival both are null. For
a missing own cost both are minus C, where C is `cap_ppm`. Otherwise require positive
costs. Relative saving is floor((rival − own) × M / rival) clamped to [−C,C].
`credit` takes an integer saving from zero through M/2. Start power at M squared and
sum at zero. For k from 1 through 59 replace power by floor(power × saving / M), then
add floor(power / k) to the sum. Return floor(sum / M).

For log gain let L be the larger cost and S the smaller. Double S until L is strictly
less than twice S. Count doublings h. For own no larger than rival take h times
credit(M/2) plus credit(floor((L−S) × M / L)). For a loss take the negative of
h times (credit(M/2)+1) plus, inside the negation, credit(ceil((L−S) × M / L))+1
only if L differs from S. Clamp the result to [−C, `start_cap_ppm`].

`bet` takes triples [start, rival, own]. Ignore null comparisons separately. Let Q be
2 to the power 64. Start every wealth and peak at Q. Set goal to
ceil(`max_entries` × M / `season_error_ppm`) times 2 to the power `test`.
For each margin m and bet b update wealth w on value x by
floor(w × (D + b × (x − m)) / D). After each task take the floor of the arithmetic
mean over bets at m. Keep its greatest value to date, including the initial Q.
From the lowest margin upward stop at the first peak below goal × Q. Return the
last passing margin or zero. All wealths, peaks, margins used as keys and bets used
as keys are unsigned decimal strings. In `bet` return goal and the current first
pairwise mean (`present`) as strings, and both proven margins as numbers.

- `proven` compares relative savings with the rival. D = M, bets from `bets`.
  Margins begin at `margin_ppm`, increasing by `ladder_step_ppm` while strictly below C.
- `start` compares log gains with the start line. D = 4M. Begin with the credits of
  the pairwise margins. Continue with multiples of twice `ladder_step_ppm` strictly
  above the last credit, through `start_cap_ppm` inclusive. For each m keep four
  times each original bet b for which b × (C + m) < M. If any was excluded, add
  the first of 6, 4, 3, 2 absent from the retained set, smaller than four times the
  largest original bet and satisfying b × (C + m) < 4M. Omit a margin with no bets.

## Replay a contest

`round` is a single transition. `before` includes evidence alongside state. `facts`
holds the round number, void flag, rules hash, tasks, bundles, results, ordered team,
the hotkeys with UIDs at the plan block, cutoff hashes by decimal round and start bundle by domain. Look
up parameters by hash in `rules`. `claims` is the effective season map. Begin from
empty domains, empty evidence, null previous and round, sequence zero and v one.
For a void return unchanged state and an empty record list. Otherwise require a strictly later
round. Keep an entry's original rules for its tests, deadlines and decay. Use the round's
rules for capacity, claims, standing and full gain. Apply the following order.

1. Keep waiting, testing and record entries. Match evidence on domain and entry.
   Require `max_entries`, `season_error_ppm` and `season_rounds` to agree for surviving and arriving
   entries. Start with the serialized domain order in the supplied state, byte
   order for canonical files. Add new domains in name order, initially empty charged map, entries,
   line and recent lists, and null waited. Write a start event for each with null
   hotkey and entry `start:<domain>`. Preserve domain insertion order thereafter.
2. Visit bundles in block then hotkey order. An opening is its cutoff round plus
   its own seal length. Process openings strictly after the last counted round
   through this one, for matching domain letters (null means all). Require fetched,
   admitted or refused. Ignore `C_SECOND` and `C_UNREGISTERED`. Charge even refusals
   to the first season with room from opening onward. `charged` maps season strings
   to counts. Stop there for refusals. Expire any older entry of the same hotkey
   without a positive pairwise proof. Insert a waiting entry in place order, with
   manifest as bundle, null reason, zero grows and waited, and sealed triples copied
   from recent starting at cutoff. Apply all bundle refusals across all domains.
   Only broken terms, not rebuilt and failed can remove a codec already on the line.
3. Align before evaluation and again after decisions. When the holder changes restart
   testing entries against it with test number increased, fresh evidence, zero
   counters and waited, and reset domain waited to null. Remove record entries
   unless still growing, still the last pair with their original rival and still
   carrying gains. This removes the evaluation, not the codec from the line.
   Initialize and store both complete ladders at Q immediately on each fresh
   start, even without tasks or when the first batch fails.
4. Queue waiting entries whose charged season has come, excluding fetched bundles.
   Sort by place then domain. Apply `starts` with sealed byte sums, testing entries
   on active domains as pairs in progress and the distinct always-run codecs as baseline.
   Start selected entries with test one. Roles in priority order are start, holder,
   previous during growth, then challenger. Run the first three on every current
   task. Only domains with tasks evaluate entries.
5. For each testing or growing entry visit sealed triples then the current triple.
   In each round ask for entry, rival and start for every index in the first batch
   through `screen_tasks` tasks. For the rest skip the batch when the current
   lowest pairwise mean times M is **below** Q times `screen_wealth_ppm` and no
   pairwise margin has passed. Jobs with the same domain, entry, task round and
   index are shared. Check role and saving, including nulls. A failed previous
   rival supplies −C instead of null. Count non-null pairwise observations in
   tasks. Update both ladders in index order, counting each visited round once.
   A failure of the evaluated entry stops it at the failing batch, without saving
   the new wealths or clearing sealed. Retain counters for completed batches and
   rounds. Otherwise write both proofs, wealths and peaks, clearing sealed.
   Reject duplicate, missing or surplus results.
6. In domain, entry, round, index order take the first failed code per entry,
   ignoring previous roles. Refuse each failed entry everywhere with that code,
   ending its records as `R_FAILED`. For each active domain whose holder survived,
   grow before choosing a new holder. Decrement grows when the rival is still
   immediately before the holder. Write a gain if proven credit rises or more
   can now be paid. Pick the first testing entry in place order with positive pairwise
   proof and at least one of the following conditions. The rival is start, uncovered
   is positive, or the start proof strictly exceeds domain credit. Domain waited
   is null without a winner, zero at the first eligible round, then increases by
   one. Only earlier testing entries whose opening is strictly before the winner's
   cutoff can delay it. Wait only while one such entry's present mean at the lowest
   margin is at least Q and domain waited is below the winner's `wait_rounds`.
   On a win write `R_BEATEN` unless beating start, write record, mark both entry and
   evidence record, set remaining growth to `growth_rounds` minus the winner's waited
   (minimum zero) and clear domain waited.
   If nobody is crowned, increment waited on every eligible entry and expire other
   testing entries at or beyond their term. Mirror terminal states in evidence.
7. End the gains of each unregistered codec as `R_LEFT`. Align again. Append the
   current [round, count, combined bytes] to recent for active domains. Keep only
   triples from the earliest cutoff still committed or readable anywhere, or none.
   Retain ended entries until the next counted round. Emit evidence only for entries
   with evidence, sorted by domain and entry. Set state round to this round.

Each record row uses the next sequence, this round, v one and the preceding row
digest under `record`, initially null. Unused credit, decay, gain and reason are null.
Append a line codec on start or record with empty gains and zero proven and spent.
On record or gain append [round, credit, decay] even for zero credit, setting the
codec's proven to credit(gain). Evidence proven and row gain are relative savings.

For a line, start uncovered at zero and for each codec replace it by
max(0, uncovered − codec proven) + codec spent. Domain credit sums all spent and
all granted amounts without decay. Let want = credit(pairwise proof), got be all
grants to this holder (zero on a win), cap be want against start and the start
proof otherwise. Pay the nonnegative part of the lesser of want minus uncovered
through the rival minus got, and cap minus current domain credit. Use the entry's
decay. A beaten codec keeps its gains. Every other end moves each granted amount,
or only its faded part for the last codec, to the predecessor's spent and clears
gains. Leaving registration stops there. Otherwise move its spent too, add its
proven credit to its successor if any, then delete it.

`step` and `history` use compact inputs. Begin empty. Override testnet parameters by
`rules_override` when present. The rules key is hex byte ab repeated 32 times.
The sole domain is native, start bundle hex byte cd repeated 32 times, team empty,
cutoff hashes the round numbers padded to 64 hex digits. Each task has 500 old
and 500 new bytes. For every requested job in a step use that step's `outcomes`,
looking up `entry@round:index` then entry then default cost 100000. A string means
failure with null cost. Derive challenger saving against the rival in the same table.
`step` returns state digests without evidence under `state` for every step, plus
concatenated [round, kind, entry, reason or gain] events.

`round` returns records, state digest, separate `evidence` digest, domain shares,
claims and plans under `weights` using the supplied owner, block and version key.
`history` returns these objects for every step. Ignore seed, use explicit draws.
Start with empty claims. At the first counted step of each season apply `steer` to
that step's stakes and preferences and the preceding claims. For a void repeat the
previous object with empty records. Use first cutoff zero, plan block offset from
cutoff, version key one and owner `5DFwbqZ2Z8dXSCHVDdXoAF5z3WV52khR4KBqPGfzcLSVxpN9`.

## Rewards, steering and weights

`shares` returns [hotkey map, vacant ppm]. For each grant start at credit × U.
For every round of age multiply by its own decay and divide by U, flooring at every
step. Faded credit equals original credit minus the final value divided by U and
floored. Sum the remaining values per hotkey. If the last codec has gains add
floor(`full_gain_ppm` × `standing_ppm` / M) × U to its mass. Divide each mass times
M by the larger of total mass and `full_gain_ppm` × U, flooring and omitting zeros.
The rest of M is vacant.

`domain_shares` takes `line`, chronological `book`, `domain`, `round` and `ran`.
Ignore `ran` and rows with `round` above the requested round. Take the latest row
in `book` for `domain` with `kind` equal to `record` and positive `credit_ppm`,
using round −1 when none qualifies. Compute `shares` at `round`. If `round` minus
that row's round is below `dry_rounds`, return the result unchanged. Otherwise
replace each hotkey payment by floor(payment × `dry_share_ppm` / M), omitting
zeros, with M minus the new sum as vacant.

`steer` sums stakes including silent wallets. For a nonpositive total set all support
to zero. Otherwise reject unknown domains and negative preferences. Sum each wallet's
stake fraction times its domain preference divided by the larger of M and its sum
of preferences. Missing stake is zero. For each support s request `domain_cap_ppm` × s
divided by (`half_support_ppm` / M + s), zero without support. If the sum exceeds
`steer_pool_ppm` scale proportionally to fit. Floor, then clamp to within
`season_step_ppm` of previous (default zero). If still over, reduce each positive
rise by the ceiling of excess times its share of total rises. Return these claims,
base weights as mechanism_0, and mechanism_1. For the latter let free be pool minus
claims, then floor (claim + floor(free × base / M)) × M / pool for each domain.

`weights` uses those two domain maps and the supplied claims. With `mechanism_domains`
instead return one hotkey map. Require an owner with a UID, known domains, nonnegative
integer maps with totals at most M per domain and per mechanism, and claims within
pool. Use formats section 7, omitting zeros and sorting by hotkey. Label owner burned,
then team members team and others outside. Return both plans in mechanism order.
`to_u16` returns [uid, value] pairs in ascending UID order. Require unique hotkeys
including owner and nonnegative integer weights with positive total. Resolve before
quantizing. Use `W_CHECK` on weight errors.

For `raw_u16` return the chain upscale of the array. Values range from 0 through
65535. Leave all zeros alone. Let T be the maximum, F = 2 to power 32. Above
T = 32768 take x = value × floor(65535 × F / T), otherwise
x = floor(value × 65535 × F / T). Return floor((x + F/2) / F). Exact halves
here round upward. Only plan quantization uses ties to even.
`readback` rejects a version key below required with `W_KEY`, then upscales planned
and returns it only if equal to returned, else `W_UNCONFIRMED`.

`split_mechanisms` tests the budget split shared by runtimes 602 and 603. For
nonnegative `amount` and two `split` shares summing to 65535, floor each
amount times share divided by 65535. Add the remainder to mechanism zero.
Return the two amounts in order. This stops before the epoch payout.

## Reading the edge cases

The numbers below match the questions raised on the first reading.

| Item | Interpretation |
|---|---|
| 1–2 | Named arguments are the keys of `in`. Use the exact return shapes in the examples, including the array for `clock`. Spaces in the outer request are harmless. Canonical form applies to embedded data. |
| 3–4 | Untyped JSON permits empty strings and literal U+2028. Typed text has separate limits. `tree` rejects a leading dot segment, keeps both `a` and `a/b` and resolves duplicate paths by last value. Archive extraction has stricter rules. |
| 5–6 | File rows sort in byte order, independently of selection order. A runner must clear memory on failure. The `file` reader accepts a memory observation but requires null output, fuel and compressed size on failure. A successful module check may lack output. |
| 7–9 | The schema checks account alphabet and length only. Address syntax permits `a..b`, port zero and encoded dots. Empty path segments are forbidden. Retrieval has separate checks. Both `n01c\|` and `n1z\|` give `C_VERSION`. Without a bar they give `C_FORMAT`. |
| 10–11 | Reject malformed decimals before checking unknown names. Any invalid prior row gives `P_LOG`. Cases supply canonical SS58-42 accounts. Decode base58 and take the 32 public key bytes between prefix and checksum. Verify the lower-case hex sr25519 signature under context `substrate` over UTF-8 text or its literal `<Bytes>` and `</Bytes>` wrapping. The positive example uses development account Alice. |
| 12–14 | Use the testnet season length. Snapshot numbers may be negative in arithmetic examples. See `clock` for pre-genesis arithmetic. The reserve affects planning only. Equality at the earliest seal time and latest opening passes. |
| 15–16 | Offline `delivery` makes no DNS query and tests the supplied size as an upper bound. A short body can pass here even though actual retrieval rejects it. A structural manifest may name an unlisted licence. Admission checks the licence. Neither operation imposes a terms version beyond the integer schema. |
| 17–18 | The forced start ignores baseline codecs. Any pair supplied as in progress, even in a zero-byte domain, prevents it. Keep the source prefix for a publisher, as in `huggingface:acme` for Acme/One. |
| 19–20 | No upstream trace or block hash enters `eligible`. Count even empty listed sources for the cap. On a missing observation retain positions accepted so far. Clear a short domain and release its large slot only on exhaustion. |
| 21–22 | A missing rival takes precedence even if both failed. Ignore unpack after pack failure. Validate outputs and fuels of successful reports before checking for a hash mismatch. |
| 23–24 | Negative division floors. An exact doubling has no residual surcharge. Compare extra bets with the retained scaled set. Peaks include Q even after a loss. |
| 25–26 | Sorting keys for a digest never mutates domain order. A deferred opening charges from its original season. Old refusal rows still apply to the line. |
| 27–28 | Only currently fetched bundles block a waiting start. Mirror expiration in evidence. Even a zero grant counts as a nonempty gains list for growth and standing. |
| 29–30 | Each screened evaluation round counts once. On failure retain counters of completed batches but restore the pre-evaluation ladders. A failed start removes only comparisons against start. |
| 31–32 | Test delay before expiration even at the term limit. Domain waited follows consecutive eligible rounds. Each entry has its own counter. Select failures by sorted job keys but emit end rows in domain traversal order with the ended codec's hotkey and bundle. |
| 33–35 | Never transfer cleared grants again. Compact histories begin with a counted step. A void compact step repeats the preceding report with empty records. A standalone void transition computes its report on unchanged state with supplied plan inputs. Include every domain in state with [hotkey map, vacant ppm]. |
| 36–38 | Sum all remaining grants by hotkey before rounding. Support stays fractional even when a display field floors it. Silent stake counts in total. Missing recipients add to the existing owner amount. UIDs are indices and cannot repeat. |
| 39–40 | Raw upscale uses the high branch strictly above 32768 and preserves all zeros. See `to_u16` for those cases. File checks are grouped by type. A negative digest example is a different valid digest. |
