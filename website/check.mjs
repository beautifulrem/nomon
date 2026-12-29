// Reads every built page as a visitor without a mouse, without a script or with a screen reader needs it (WEB-04,
// WEB-06): the rules of axe-core for WCAG 2.2 AA, links that lead somewhere, the contrast of the colours, and no request
// to anybody else. `node check.mjs [folder]` ends with 1 and one line for each fault.
//
// jsdom draws nothing. So axe cannot measure colours here, and contrast() works them out from the style sheets.
import axe from "axe-core";
import { JSDOM } from "jsdom";
import { createHash } from "node:crypto";
import { readdir, readFile, stat } from "node:fs/promises";
import { dirname, join, relative, resolve } from "node:path";

const folder = resolve(process.argv[2] ?? "dist");
const TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"];
const FIRST_VIEW = 300_000;
const faults = [];
const names = (await readdir(folder, { recursive: true })).filter((name) => name.endsWith(".html")).sort();
const pages = new Map();
for (const name of names) pages.set(name, new JSDOM(await readFile(join(folder, name), "utf8"), { runScripts: "outside-only" }));

const luminance = (hex) => {
  const [r, g, b] = [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16) / 255)
    .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a, b) => {
  const [low, high] = [luminance(a), luminance(b)].sort((x, y) => x - y);
  return (high + 0.05) / (low + 0.05);
};
const styles = await readFile(new URL("src/page.css", import.meta.url), "utf8");
const colour = Object.fromEntries([...styles.matchAll(/--(\w+): (#[0-9a-f]{6})/g)].map(([, name, hex]) => [name, hex]));
for (const [text, ground, least] of [
  [colour.ink, colour.stone, 4.5], [colour.night, colour.stone, 4.5], [colour.ink, "#ffffff", 4.5],
  [colour.stone, colour.ink, 4.5], [colour.night, "#ffffff", 3], // the edge of a field, and the focus
]) {
  const found = contrast(text, ground);
  if (!(found >= least)) faults.push(`page.css: ${text} on ${ground} has a contrast of ${found.toFixed(2)}, not ${least}`);
}

// What a policy may allow. Only the page that asks the chain names somebody else, and only nodes of the chain.
const SOURCE = /^('none'|'self'|file:|data:|'unsafe-inline'|'wasm-unsafe-eval'|'sha256-[\w+/]+=*')$/;
const strict = (name, content) => {
  const parts = new Map(content.split(";").map((part) => part.trim().split(/\s+/)).map(([key, ...values]) => [key, values]));
  const fixed = ["default-src", "base-uri"].every((key) => parts.get(key)?.join() === "'none'") && parts.has("form-action");
  return fixed && !parts.get("script-src")?.includes("'unsafe-inline'") && [...parts].every(([key, values]) =>
    values.every((value) => SOURCE.test(value) || (name === "check-round.html" && key === "connect-src" && value.startsWith("wss://"))));
};

const outside = (value) => /^(https?:)?\/\//.test(value);
for (const [name, { window }] of pages) {
  const { document } = window;
  window.eval(axe.source);
  const { violations } = await window.axe.run(document, {
    runOnly: TAGS, resultTypes: ["violations"], rules: { "color-contrast": { enabled: false } },
  });
  for (const { id, nodes } of violations) for (const node of nodes) faults.push(`${name}: ${id}: ${node.target}`);

  // The policy stands before everything that it has to rule.
  const first = document.querySelector("meta[http-equiv], script, style, link"), policy = first?.content ?? "";
  if (first?.httpEquiv !== "Content-Security-Policy" || !strict(name, policy)) faults.push(`${name}: has no policy, or a weaker one`);
  for (const { textContent: code } of document.querySelectorAll("script:not([src], [type])")) {
    if (!policy.includes(createHash("sha256").update(code).digest("base64"))) faults.push(`${name}: runs a script that its policy does not name`);
  }

  // Nothing is loaded from elsewhere, and nothing is kept in the browser of a visitor.
  for (const node of document.querySelectorAll("[src], link[href], [srcset], [data], [action]")) {
    for (const key of ["src", "href", "srcset", "data", "action"]) {
      if (outside(node.getAttribute(key) ?? "")) faults.push(`${name}: loads ${node.getAttribute(key)}`);
    }
  }
  if (document.querySelector(".walls") && !document.documentElement.classList.contains("still")) faults.push(`${name}: hides its lists without a script`);
  // One page may open a connection: the check of a round, after a click that says so.
  const code = [...document.querySelectorAll("script, style")].map((node) => node.textContent).join("\n");
  for (const bad of code.match(/document\.cookie|localStorage|sessionStorage|indexedDB|sendBeacon|WebSocket|@import|url\(["']?https?:/g) ?? []) {
    if (name === "check-round.html" && bad === "WebSocket") continue;
    faults.push(`${name}: uses ${bad}`);
  }

  for (const link of document.querySelectorAll("a[href]")) {
    const [file, part] = link.getAttribute("href").split("#");
    if (/^[a-z]+:/.test(file)) continue;
    const target = file ? relative(folder, resolve(folder, dirname(name), file)) : name;
    if (!pages.has(target)) faults.push(`${name}: the link to ${target} leads nowhere`);
    else if (part && !pages.get(target).window.document.getElementById(part)) faults.push(`${name}: ${target} has no part ${part}`);
  }
  // A screen reader lists the parts of a page by name, and repeats the header of a row before each of its cells.
  const labels = [...document.querySelectorAll("[role=group][aria-label]")].map((node) => node.getAttribute("aria-label"));
  for (const label of new Set(labels.filter((label, at) => labels.indexOf(label) !== at))) faults.push(`${name}: two parts have the name "${label}"`);
  for (const row of document.querySelectorAll("tbody tr")) {
    if (row.cells[0]?.tagName === "TD" && row.cells[0].textContent.trim()) faults.push(`${name}: the row "${row.cells[0].textContent.trim().slice(0, 40)}" has no header`);
  }
  for (const node of document.querySelectorAll("[tabindex]")) {
    if (Number(node.getAttribute("tabindex")) > 0) faults.push(`${name}: a tabindex above 0 changes the order of the keyboard`);
  }

  const sheets = [...document.querySelectorAll('link[rel="stylesheet"]')].map((node) => resolve(folder, dirname(name), node.getAttribute("href")));
  let bytes = (await stat(join(folder, name))).size;
  for (const sheet of sheets) bytes += (await stat(sheet)).size;
  if (bytes > FIRST_VIEW) faults.push(`${name}: the first view has ${bytes} bytes`);
}

console.log(faults.length ? faults.join("\n") : `${pages.size} pages: no fault`);
process.exit(faults.length ? 1 : 0);
