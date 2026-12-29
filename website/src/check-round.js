// The page that checks a round. Files stay in the browser. The chain is asked only after a click on its button.
import { ask as askChain } from "./chain.js";
import { checker, fill } from "./load.js";
import { examine, rounds } from "./round.js";

const find = (id) => document.querySelector(id);
let all = [], turn = 0;

const chosen = () => all.find(({ folder }) => folder === find("#round").value);

// [what to say, the steps of a round]
async function result(round, known) {
  const { ask, data } = await checker(), steps = await examine(ask, data, all, round, known);
  const count = (word) => steps.filter(([, result]) => result === word).length;
  return [`Round ${round.head.round}: matching steps ${count("match")}, mismatches ${count("mismatch")}, not checked here ${count("not checked here")}.`, steps];
}

// Only the last question of the visitor is answered: an answer that comes after a newer one belongs to another round.
async function work(what) {
  const mine = ++turn, latest = () => mine === turn;
  find("#steps").replaceChildren();
  find("#said").textContent = "Working. The first time reads a file of about 2.5 MB beside this page.";
  let said, steps;
  try {
    [said, steps] = await what(latest);
  } catch (error) {
    [said, steps] = [error.message, [["All steps", "not checked here", error.message]]];
  }
  if (!latest()) return;
  find("#said").textContent = said;
  fill(find("#steps"), steps);
}

// What the old folder said goes at once, or its buttons would answer for a folder that the visitor has left.
function show(found) {
  all = found;
  find("#round").replaceChildren(...all.map(({ folder, head }) => new Option(`${head.network}, round ${head.round}${head.corrects ? ", a correction" : ""}`, folder)));
  find("#round").value = all.at(-1)?.folder;
  find("#round").disabled = find("#chain").disabled = !all.length;
}

find("#files").addEventListener("change", ({ target }) => work(async (latest) => {
  show([]);
  const { data } = await checker(), limit = Math.max(...Object.values(data.rules).flatMap(Object.values).map((p) => p.max_round_file_bytes));
  const found = await rounds([...target.files].map((file) => [file.webkitRelativePath || file.name, file]), limit);
  if (!latest()) return [];
  show(found);
  return result(chosen());
}));
find("#round").addEventListener("change", () => work(() => result(chosen())));
find("#chain").addEventListener("click", () => work(async () => {
  const round = chosen(), { head, read } = round, rows = read("chain"), { data } = await checker();
  const named = [...(rows ?? []), ...(read("bundles") ?? [])].map(({ hotkey }) => hotkey);
  const paid = (read("weights") ?? []).flatMap((plan) => plan.rows.map(([hotkey]) => hotkey));
  const network = data.networks[head.network];
  let known;
  try {
    known = await askChain(network, head, rows, [...new Set([...named, ...paid, ...network.validators])]);
  } catch (error) {
    const [said, steps] = await result(round);
    return [`${error.message} ${said}`, steps]; // what the files say stays, and an older answer of the chain goes
  }
  return result(round, known);
}));
