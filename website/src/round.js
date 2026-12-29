// Works a published round out again (WEB-07). It gets the files of one or more round folders and a function `ask` that
// runs checker/, and says for each step whether it matches. It never runs a codec.
export const MATCH = "match", MISMATCH = "mismatch", UNCHECKED = "not checked here";

const text = (bytes) => new TextDecoder().decode(bytes);
const hex = (bytes) => Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
const bare = (name) => name.replace(/\.json$/, "");
const same = (a, b) => canonical(a) === canonical(b);
const canonical = (value) => {
  if (Array.isArray(value)) return `[${value.map(canonical).join()}]`;
  if (value && typeof value === "object") return `{${Object.keys(value).sort().map((key) => `${key}:${canonical(value[key])}`).join()}}`;
  return JSON.stringify(value);
};

// The hash that round.json, the signature and the next round name.
async function digest(name, bytes) {
  const head = new TextEncoder().encode(`nomon:${name}:1\n`), all = new Uint8Array(head.length + bytes.length);
  all.set(head);
  all.set(bytes, head.length);
  return hex(new Uint8Array(await crypto.subtle.digest("SHA-256", all)));
}

// round.json, and nothing that only looks like one: everything else is read with its help.
function head(path, bytes) {
  try {
    const value = JSON.parse(text(bytes));
    if (Number.isInteger(value.round) && Object.values(value.files).every((hash) => typeof hash === "string")) return value;
  } catch { /* said below */ }
  throw new Error(`${path ? `${path}/` : ""}round.json is not a valid round file.`);
}

// [path, File] of any number of folders -> one object for each folder that holds a round.json.
export async function rounds(files, limit) {
  const folders = new Map();
  for (const [path, file] of files) {
    if (!path.endsWith(".json")) continue;
    if (file.size > limit) throw new Error(`${path} is larger than a file of a round may be.`);
    const at = path.lastIndexOf("/"), folder = path.slice(0, Math.max(at, 0));
    if (!folders.has(folder)) folders.set(folder, {});
    folders.get(folder)[bare(path.slice(at + 1))] = new Uint8Array(await file.arrayBuffer());
  }
  const found = [];
  for (const [folder, held] of folders) {
    if (!held.round) continue;
    const hashes = Object.fromEntries(await Promise.all(Object.entries(held).map(async ([name, bytes]) => [name, await digest(name, bytes)])));
    const read = (name) => (held[name] ? JSON.parse(text(held[name])) : undefined);
    found.push({ folder, hashes, head: head(folder, held.round), read });
  }
  if (!found.length) throw new Error("There is no round.json in these files. Choose the folder of a round, or the folder above several.");
  return found.sort((a, b) => a.head.round - b.head.round);
}

// The rounds before one, newest first, by the hash that each names. A folder that is missing ends the list.
function before(all, round) {
  const line = [];
  for (let at = round; at?.head.previous; ) {
    at = all.find((other) => other.hashes.round === at.head.previous);
    if (at) line.push(at);
  }
  return line;
}

const UNKNOWN_RULES = "This page does not know the rules version of the round.";
const many = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;

// The files that the validator signs through round.json, for each kind of folder (docs/formats.md, section 5). `stakes`
// only opens a season.
const SIGNED = {
  round: ["bundles", "candidates", "evidence", "preferences", "records", "results", "state", "tasks", "weights"],
  sample: ["book", "bundles", "candidates", "receipt", "records", "results", "tasks", "weights"],
  void: ["records"],
};
// chain.json comes later. run.json of a sample has a signature of its own, and manifest.json belongs to its bundle.
const APART = { round: ["round", "chain"], sample: ["round", "chain", "run", "manifest"], void: ["round", "chain"] };
// A folder with evidence or a state is a full round, whatever else is in it.
const isSample = ({ head, hashes }) =>
  Boolean(hashes.receipt || head.files["receipt.json"]) && !["evidence", "state"].some((name) => hashes[name] || head.files[`${name}.json`]);

function files(round) {
  const { head, hashes } = round, kind = isSample(round) ? "sample" : head.state === "void" ? "void" : "round";
  const named = { ...head.files, ...(hashes.measured && { "measured.json": head.own }) };
  const held = Object.keys(hashes).filter((name) => !APART[kind].includes(name));
  const needed = new Set([...SIGNED[kind], ...held]);
  const unnamed = [...needed].map((name) => `${name}.json`).filter((name) => !named[name]);
  if (unnamed.length) return [MISMATCH, `round.json does not name: ${unnamed.join(", ")}.`];
  const wrong = Object.keys(named).filter((name) => hashes[bare(name)] !== named[name]);
  if (wrong.length) return [MISMATCH, `Missing or changed: ${wrong.join(", ")}.`];
  return [MATCH, `${many(Object.keys(named).length, "file")} ${Object.keys(named).length === 1 ? "has" : "have"} the hash that round.json names.`];
}

// The rounds before are read as well, so their files have to be the signed ones too.
function link(round, line) {
  const broken = line.map((other) => [other.head.round, files(other)]).find(([, [result]]) => result === MISMATCH);
  if (broken) return [MISMATCH, `Round ${broken[0]}: ${broken[1][1]}`];
  if (line.length) return [MATCH, `Round ${line[0].head.round} has the hash that this round names.`];
  return [UNCHECKED, "No folder with the hash that this round names was chosen."];
}

const burnedTo = (plans) => plans[0].rows.find(([, , kind]) => kind === "burned")?.[0];
const accounts = (state) => Object.values(state.domains).flatMap(({ entries, line }) => [...entries, ...line]).map(({ hotkey }) => hotkey);

// Everything that `round` of the checker needs. `known` is what the chain said, if it was asked.
function question(data, round, line, known) {
  const { head, read } = round, network = data.networks[head.network];
  const past = line.find((other) => other.head.state !== "void");
  const start = head.round === 0 && head.previous === null;
  if (!past && !start) return [null, `The round before is needed as well: ${head.round - 1}. Choose the folder above both.`];
  const state = read("state"), bundles = read("bundles"), rules = data.rules[head.network];
  const params = rules[head.rules], season = Math.floor(head.round / params.season_rounds);
  const stakes = [round, ...line].find((other) => other.read("stakes") && Math.floor(other.head.round / params.season_rounds) === season);
  const gone = Object.values(state.domains).flatMap(({ entries }) => entries).filter(({ reason }) => reason === "R_LEFT").map(({ hotkey }) => hotkey);
  const burned = burnedTo(read("weights"));
  const listed = [...new Set([burned, ...bundles.map(({ hotkey }) => hotkey), ...accounts(state)])].filter((hotkey) => hotkey && !gone.includes(hotkey)).sort();
  const weights = read("weights");
  return [{
    before: start ? { domains: {}, evidence: [], previous: null, round: null, sequence: 0, v: 1 } : { ...past.read("state"), evidence: past.read("evidence") },
    block: head.plan_block,
    claims: stakes?.read("stakes").claims ?? {},
    facts: {
      bundles, results: read("results"), round: head.round, rules: head.rules, tasks: read("tasks").tasks, void: 0,
      cutoff_hashes: Object.fromEntries([round, ...line].map((other) => [`${other.head.round}`, other.head.cutoff_hash])),
      registered: known?.hotkeys ?? listed,
      start: Object.fromEntries(Object.entries(state.domains).map(([domain, { line: codecs }]) => [domain, codecs[0].bundle])),
      team: network.miners,
    },
    owner: known?.owner ?? burned ?? null,
    rules,
    version_key: weights[0].version_key,
  }, stakes ? "" : `The first round of season ${season} is needed for the claims of the stakers.`];
}

// A round sets two rows of weights, one for each mechanism (docs/formats.md, sections 5 and 7).
const MECHANISMS = [0, 1];
const of = (rows, mechanism) => rows.filter((row) => row.mechanism === mechanism);
const lacks = (rows) => MECHANISMS.some((mechanism) => !of(rows, mechanism).length);

// What has to hold before weights.json, chain.json and the chain can match: the rules of nomon/round.py for a round whose
// weights were read back (_to_weighed, _check_reading). The first that applies is the answer. What is missing or unknown
// is not checked, and what contradicts the rules is a mismatch.
const NO_MATCH = [
  [({ head, rows, plans }) => head.state === "void" && !rows?.length && !plans?.length, UNCHECKED, "A void round plans no weights."],
  [({ head }) => head.state === "void", MISMATCH, "A void round plans no weights, but this folder has some."],
  [({ head }) => head.state !== "published", UNCHECKED, "This page does not know the state of the round."],
  [({ rules }) => !rules, UNCHECKED, UNKNOWN_RULES],
  [({ rows }) => !rows, UNCHECKED, "The folder has no chain.json yet. It comes when the weights have been read back."],
  [({ plans }) => !plans || lacks(plans), UNCHECKED, "weights.json does not plan both mechanisms, 0 and 1."],
  [({ rows }) => lacks(rows), UNCHECKED, "chain.json does not hold both mechanisms, 0 and 1."],
  [({ rows }) => rows.some(({ mechanism }) => !MECHANISMS.includes(mechanism)), MISMATCH, "chain.json has weights of a mechanism that weights.json does not plan."],
  [({ rows }) => MECHANISMS.some((mechanism) => new Set(of(rows, mechanism).map(({ block }) => block)).size !== 1), MISMATCH, "chain.json has to name one block for each mechanism."],
  [({ head, rows }) => !Number.isInteger(head.plan_block) || !rows.every(({ block }) => Number.isInteger(block) && block >= head.plan_block), MISMATCH, "chain.json names a block from before the plan."],
  [({ rows }) => rows.some(({ planned, returned }) => planned !== returned), MISMATCH, "Weights came back from the chain with another value than the planned one."],
];

// chain.json has to hold the planned weights and nothing else, and so has the chain. Without the chain the accounts of
// chain.json count as registered: whoever is missing there gave its share to the owner of the subnet, as in spec/weights.py.
async function onChain(ask, rules, round, known) {
  const rows = round.read("chain"), plans = round.read("weights");
  const refused = NO_MATCH.find(([applies]) => applies({ head: round.head, rules, rows, plans }));
  if (refused) return refused.slice(1);
  const owner = known?.owner ?? burnedTo(plans);
  if (!owner) return [UNCHECKED, "Only the chain knows the owner of the subnet. Ask it."];
  for (const { mechanism, rows: shares } of plans) {
    const told = of(rows, mechanism), vector = Object.fromEntries(shares);
    const hotkeys = known ? known.sent[mechanism] ?? [] : [...new Set([owner, ...told.map(({ hotkey }) => hotkey)])];
    const [{ out, error }] = await ask([["to_u16", { hotkeys, owner, vector }]]);
    const planned = Object.fromEntries((out ?? []).map(([uid, value]) => [hotkeys[uid], value]));
    if (error || told.length !== out.length || !same(planned, Object.fromEntries(told.map((row) => [row.hotkey, row.planned])))) {
      return [MISMATCH, `chain.json does not hold the weights of mechanism ${mechanism} that weights.json plans.`];
    }
    if (known && !same(planned, known.weights[mechanism])) return [MISMATCH, `The chain holds other weights of mechanism ${mechanism} than the planned ones.`];
  }
  if (!known) return [UNCHECKED, `The folder says that ${many(rows.length, "weight")} came back as planned. Ask the chain to see it for yourself.`];
  const blocks = MECHANISMS.map((mechanism) => `block ${of(rows, mechanism)[0].block} for mechanism ${mechanism}`);
  return [MATCH, `At ${blocks.join(" and ")} the chain held the planned weights and no other.`];
}

// The steps of one round: [what, result, detail].
export async function examine(ask, data, all, round, known) {
  const { head, hashes, read } = round, line = before(all, round);
  const steps = [["Files of the round", ...files(round)]];
  if (head.previous) steps.push(["Link to the round before", ...link(round, line)]);
  const changed = steps.some(([, result]) => result === MISMATCH), unsigned = "The files are not those that round.json names.";
  const recomputed = ["Evidence", "Records", "State of the contest", "Weights, as planned"], rules = data.rules[head.network]?.[head.rules];
  const later = [
    ["Weights, on the chain", ...(changed ? [UNCHECKED, unsigned] : await onChain(ask, rules, round, known))],
    ["Results of the codecs", UNCHECKED, "A browser does not run codecs. That needs the command line."],
    ["Draw of the tasks, and signature", UNCHECKED, "That needs the command line as well."],
  ];
  if (changed) return [...steps, ...recomputed.map((what) => [what, UNCHECKED, unsigned]), ...later];
  if (isSample(round)) return [...steps, ...recomputed.map((what) => [what, UNCHECKED, "This is a trial with a single task and not a full round. Its files hold nothing to work this out from."]), ...later];
  if (head.state === "void") return [...steps, ...recomputed.map((what) => [what, UNCHECKED, "This round is void. It changes nothing."]), ...later];
  if (!rules) return [...steps, ...recomputed.map((what) => [what, UNCHECKED, UNKNOWN_RULES]), ...later];
  const [given, missing] = question(data, round, line, known);
  if (!given) return [...steps, ...recomputed.map((what) => [what, UNCHECKED, missing]), ...later];
  const [{ out, error }] = await ask([["round", given]]);
  if (error) return [...steps, ...recomputed.map((what) => [what, MISMATCH, `The rules refuse this round: ${error}.`]), ...later];
  const verdict = (ok, detail) => (ok ? [MATCH, detail] : [MISMATCH, "The rules give something else for these results."]);
  const assumed = known ? "" : " Registered hotkeys are taken from the folder, not from the chain.";
  return [
    ...steps,
    ["Evidence", ...verdict(out.evidence === hashes.evidence, `${read("evidence").length} lines, worked out from ${read("results").length} results.`)],
    ["Records", ...verdict(same(out.records, read("records")), `New rows of the record book: ${out.records.length}.`)],
    ["State of the contest", ...verdict(out.state === hashes.state, `It is what the next round starts from.${assumed}`)],
    ["Weights, as planned", ...(missing ? [UNCHECKED, missing] : verdict(same(out.weights, read("weights")), `Both vectors.${assumed}`))],
    ...later,
  ];
}
