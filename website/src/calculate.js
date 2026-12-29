// The calculators for miners and stakers (USE-07). The rules answer through `ask`, which runs checker/. Only the last
// step, from parts per million to coins, happens here.
import { checker, fill } from "./load.js";

const PPM = 1e6;
const DAYS = 30;

// What a miner is paid on each of the first days after a record. `others` is a gain of somebody else that is still paid.
export async function miner(ask, params, { domain, gain, others, pool }) {
  const [mine, theirs] = await ask([gain, others].map((ppm) => ["credit", { saving_ppm: ppm }]));
  if (mine.error || theirs.error) throw new Error("A gain lies between 0% and 50%.");
  const line = [{ hotkey: null, gains: [] }];
  if (others) line.push({ hotkey: "others", gains: [[0, theirs.out, params.decay_ppb]] });
  line.push({ hotkey: "you", gains: [[0, mine.out, params.decay_ppb]] });
  const book = [{ credit_ppm: mine.out, domain, kind: "record", round: 0 }];
  const days = await ask(Array.from({ length: DAYS }, (_, round) => ["domain_shares", { book, domain, line, ran: 1, round }]));
  return days.map(({ out }) => ((out[0].you ?? 0) / PPM) * pool);
}

// What the claims are, season after season, if only this stake states a preference and keeps it.
export async function staker(ask, { domain, part, seasons }) {
  const given = { preferences: { you: { [domain]: PPM } }, stakes: { you: part, others: PPM - part } };
  const claims = [];
  for (let season = 0, previous = {}; season < seasons; season += 1) {
    const [{ out, error }] = await ask([["steer", { ...given, previous }]]);
    if (error) throw new Error("A part of the stake lies between 0% and 100%.");
    claims.push(previous = out.claims);
  }
  return claims;
}

const coins = (value) => value.toLocaleString("en", { maximumFractionDigits: value < 100 ? 1 : 0 });
const percent = (ppm) => `${(ppm / 10_000).toLocaleString("en", { maximumFractionDigits: 2 })}%`;

function start() {
  const numbers = JSON.parse(document.querySelector("#numbers").textContent);
  const value = (form, name) => Number(form.elements[name].value);
  const calculate = (id, work) => {
    const form = document.querySelector(id), said = form.parentElement.querySelector("[role=status]");
    const table = form.parentElement.querySelector("tbody");
    let turn = 0;
    form.addEventListener("input", () => {
      turn++;
      table.replaceChildren();
      said.textContent = "Press Calculate for the new values.";
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const mine = ++turn;
      table.replaceChildren();
      said.textContent = "Calculating. The first time reads a file of about 2.5 MB beside this page.";
      try {
        const engine = await checker();
        if (mine !== turn) return;
        const { rows, message } = await work(form, engine);
        if (mine !== turn) return;
        fill(table, rows);
        said.textContent = message;
      } catch (error) {
        if (mine === turn) said.textContent = error.message;
      }
    });
  };
  for (const field of document.querySelectorAll("[name=price]")) field.value = numbers.prices[1].toFixed(4);
  calculate("#miner", async (form, { ask, data }) => {
    const domain = form.elements.domain.value, price = value(form, "price"), spent = value(form, "spent");
    const paid = await miner(ask, Object.values(data.rules[numbers.network])[0], {
      domain, gain: Math.round(value(form, "gain") * 10_000), others: Math.round(value(form, "others") * 10_000),
      pool: numbers.miners * (numbers.weights[domain] / PPM),
    });
    const sum = (days) => paid.slice(0, days).reduce((all, day) => all + day, 0);
    const rows = [1, 7, 30].map((days) => [
      `${days} ${days === 1 ? "day" : "days"}`, coins(sum(days)), coins(sum(days) * price), coins(sum(days) * price - spent),
    ]);
    const left = sum(DAYS) * price - spent;
    return { rows, message: `After ${DAYS} days you would have ${left < 0 ? "lost" : "gained"} ${coins(Math.abs(left))} TAO, if nobody else took the record and the price stayed.` };
  });
  calculate("#staker", async (form, { ask }) => {
    const domain = form.elements.domain.value, part = Math.round(value(form, "part") * 10_000);
    const claims = await staker(ask, { domain, part, seasons: 6 });
    const rows = claims.map((claim, at) => [`${at + 1}`, percent(claim[domain] ?? 0)]);
    const earned = numbers.stakers * (part / PPM) * DAYS;
    return { rows, message: `In ${DAYS} days this stake would earn about ${coins(earned)} alpha, or ${coins(earned * value(form, "price"))} TAO, before the fee of the validator.` };
  });
}

if (typeof document !== "undefined" && document.querySelector("#numbers")) start();
