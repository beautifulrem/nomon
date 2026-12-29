// Bundles everything into pages that open from disk without a server: the home page, the demo, the search, and one page
// for each document that pages.json lists. A document is text and a style sheet, without a script.
import { build } from "esbuild";
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdir, readFile, rm, writeFile } from "node:fs/promises";
import { posix } from "node:path";
import { gzipSync } from "node:zlib";
import { inScript, plain, render } from "./document.mjs";

const FIRST_VIEW = 300_000; // bytes of one page with its style sheet
// Where website/src/age.js says how old the reading is. Without a script the text above and below names the hour.
const AGE = '<p class="age" data-read="%read%" data-due="%due%"></p>';
const ROOT = new URL("../", import.meta.url).pathname;
const REPOSITORY = "https://github.com/beautifulrem/nomon";

// What checker/ has to say in a page: the program itself, from its source, and the rules that it reads.
const GOROOT = execFileSync("go", ["env", "GOROOT"], { encoding: "utf8" }).trim();
const checker = async () => {
  execFileSync("go", ["build", "-trimpath", "-buildvcs=false", "-ldflags=-s -w", "-o", `${ROOT}website/dist/checker.wasm`, "."], {
    cwd: `${ROOT}checker`, env: { ...process.env, GOOS: "js", GOARCH: "wasm", GOWORK: "off", GOTOOLCHAIN: "local", CGO_ENABLED: "0" },
  });
  const wasm = gzipSync(await readFile("dist/checker.wasm"), { level: 9 }).toString("base64");
  await rm("dist/checker.wasm");
  const data = execFileSync("uv", ["run", "--locked", "-m", "vectors.browser"], { cwd: ROOT, encoding: "utf8" }).trim();
  await writeFile("dist/checker.js", `globalThis.NOMON={data:${data},wasm:"${wasm}"};${await bundle("src/checker.js")}`);
  return JSON.parse(data);
};

const bundle = async (entry) => {
  const { outputFiles } = await build({
    entryPoints: [entry], bundle: true, minify: true, write: false, format: "iife", target: "es2022",
    loader: { ".woff2": "dataurl" }, alias: { wasm_exec: `${GOROOT}/lib/wasm/wasm_exec.js` },
  });
  return outputFiles[0].text.replaceAll("</script", "<\\/script");
};
// The browser itself refuses what a page has no need of: a request to anybody, and a script that this build did not make.
// A page from a disk has no origin, so 'self' alone would refuse its own style sheet there.
const HERE = "'self' file:";
const NEEDS = { "calculate.html": `${HERE} 'wasm-unsafe-eval'`, "check-round.html": `${HERE} 'wasm-unsafe-eval'`, "try.html": "'wasm-unsafe-eval'" };
const guarded = (name, html) => {
  const hashes = [...html.matchAll(/<script>(.*?)<\/script>/gs)].map(([, code]) => `'sha256-${createHash("sha256").update(code).digest("base64")}'`);
  const policy = ["default-src 'none'", "base-uri 'none'", `form-action ${HERE}`, "img-src data:", "font-src data:", `style-src ${HERE} 'unsafe-inline'`];
  if (hashes.length) policy.push(["script-src", ...hashes, NEEDS[name]].filter(Boolean).join(" "));
  if (name === "check-round.html") policy.push(["connect-src", ...new Set(Object.values(networks).flatMap(({ endpoints }) => endpoints))].join(" "));
  return html.replace('<meta charset="utf-8">', (tag) => `${tag}\n<meta http-equiv="Content-Security-Policy" content="${policy.join("; ")}">`);
};
const write = async (name, text, beside = 0) => {
  if (name.endsWith(".html")) text = guarded(name, text);
  if (name.endsWith(".html") && Buffer.byteLength(text) + beside > FIRST_VIEW) throw new Error(`${name} is too heavy`);
  await mkdir(posix.dirname(`dist/${name}`), { recursive: true });
  await writeFile(`dist/${name}`, text);
};

await rm("dist", { recursive: true, force: true });
await mkdir("dist");
const [css, js, pageCss, tryCss, tryJs, age] = await Promise.all(
  ["src/style.css", "src/main.js", "src/page.css", "src/try.css", "src/try.js", "src/age.js"].map(bundle),
);
const { networks } = await checker();

// What changes with the rounds comes from the round files and the last reading of the chain. NOMON_ROUNDS names another
// folder of rounds than the one of the repository.
const site = ["run", "--locked", "deploy/pages.py", "--site", ...(process.env.NOMON_ROUNDS ? ["--rounds", process.env.NOMON_ROUNDS] : [])];
const made = JSON.parse(execFileSync("uv", site, { cwd: ROOT, encoding: "utf8", maxBuffer: 2 ** 28 }));
const aged = (text) => text.replace("%read%", made.read).replace("%due%", made.due);
await write("index.html", aged(made.texts["website/src/index.html"]).replace("/*css*/", () => css).replace("/*js*/", () => js));

// Offline browser unpacker demo (P4): embeds the verified start-line weights unpack.wasm and sample patch.
const tryHtml = await readFile("src/try.html", "utf8");
const tryData = await readFile("src/try-data.json", "utf8");
const tryWasmB64 = (await readFile("src/weights-unpack.wasm")).toString("base64");
const tryInlineData = `window.__NOMON_TRY_DATA__=${inScript(JSON.parse(tryData))};window.__NOMON_TRY_WASM_B64__=${inScript(tryWasmB64)};`;
await write("try.html", tryHtml
  .replace("/*css*/", () => tryCss)
  .replace("/*data*/", () => tryInlineData)
  .replace("/*js*/", () => tryJs));

const sections = JSON.parse(await readFile("pages.json", "utf8"));
for (const page of sections.flatMap((section) => section.pages)) page.there = !page.waits;
// A round has a page for good, under its own address. It is not in the menu, only in the list of rounds.
const played = made.pages.map(({ file, label }) => ({ id: "", label, file, path: file.slice(0, -1), there: true }));
const known = [...sections, { name: "Rounds", pages: played }];
const frame = await readFile("src/page.html", "utf8");
await write("page.css", pageCss);

const ran = JSON.parse(await readFile("checked.json", "utf8"));
const rules = Number((await readFile(`${ROOT}rules.toml`, "utf8")).match(/^version = (\d+)/m)[1]);
const today = new Date().toISOString().slice(0, 10);
const plainWords = (body) => body.replace(/<script[\s\S]*?<\/script>|<[^>]*>/g, " ").toLowerCase();
const index = [];
for (const page of sections.flatMap((section) => section.pages).filter((page) => page.there)) {
  const text = made.texts[page.file] ?? await readFile(ROOT + page.file, "utf8");
  const { html: built, entry } = render({ page, text, sections, known, frame, repository: REPOSITORY, checked: { ran: ran[page.file], rules, today } });
  if (built.includes("<script")) throw new Error(`${page.path} needs a script`);
  await write(`${page.path}.html`, page.id === "P2" ? aged(built.replace("</h1>", `</h1>\n${AGE}`)).replace("</body>", () => `<script>${age}</script>\n</body>`) : built, Buffer.byteLength(pageCss));
  await write(`${page.path}.md`, plain(page, text, known, REPOSITORY));
  index.push(entry);
}

for (const [at, page] of played.entries()) {
  const { text } = made.pages[at], { html: built } = render({ page, text, sections, known, frame, repository: REPOSITORY });
  if (built.includes("<script")) throw new Error(`${page.path} needs a script`);
  await write(`${page.path}.html`, built, Buffer.byteLength(pageCss));
  await write(`${page.path}.md`, plain(page, text, known, REPOSITORY));
}
await write("rounds/index.json", JSON.stringify({ rounds: made.index, v: 1 }));

// The three pages that need a script. Each says in its text what it does without one.
for (const [path, label] of [["calculate", "Calculate a reward"], ["check-round", "Check a round"], ["search", "Search"]]) {
  const page = { id: "", label, path, file: `website/src/${path}.html` }, body = await readFile(`src/${path}.html`, "utf8");
  const script = await bundle(`src/${path}.js`), { html: built, entry } = render({ page, text: `# ${label}\n`, sections, frame, repository: REPOSITORY, body });
  index.push({ ...entry, text: plainWords(body) });
  await write(`${path}.html`, built
    .replace("/*index*/", () => `window.__NOMON_PAGES__=${inScript(index)};`)
    .replace("/*js*/", () => script), Buffer.byteLength(pageCss));
}

// One text for a program that helps somebody: every page with its address, the whole way to a valid entry with the source
// of the sample, and what we claim beside what is not proven. Nothing in it is written twice.
const ENTRY = ["docs/quickstart.md", "docs/mine/build-a-codec.md", "docs/mine/test-locally.md", "docs/mine/submit.md", "docs/mine/rules.md", "docs/spec/codec-interface.md", "docs/spec/submission.md", "docs/formats.md"];
const SAMPLE = ["template/Cargo.toml", "template/src/lib.rs", "template/src/bin/pack.rs", "template/src/bin/unpack.rs", "guest/src/lib.rs", "guest/src/tree.rs", "guest/src/range.rs"];
const CLAIMS = ["docs/status.md", "docs/open.md"];
const pages = sections.flatMap((section) => section.pages).filter((page) => page.there);
const whole = (files) => Promise.all(files.map(async (file) => plain({ ...pages.find((page) => page.file === file), path: "llms.txt" }, await readFile(ROOT + file, "utf8"), sections, REPOSITORY)));
await write("llms.txt", [
  "# Nomon", "> A Bittensor subnet for lossless delta compression: miners submit codecs, and validators pay for the smallest exact updates.",
  "## Pages", index.map(({ title, path, defines }) => `- [${title}](${path}): ${defines.split("?")[0]}?`).join("\n"),
  "# How to build a valid entry", ...await whole(ENTRY),
  "# Source of the sample codec", ...await Promise.all(SAMPLE.map(async (file) => `## codecs/${file}\n\n\`\`\`\n${await readFile(`${ROOT}codecs/${file}`, "utf8")}\`\`\``)),
  "# What we claim, and what is not proven", ...await whole(CLAIMS),
  "",
].join("\n\n"));

// Only the private channel of SECURITY.md stands here. The day is the review of that page (RFC 9116 asks for one).
await write(".well-known/security.txt", [
  `Contact: ${REPOSITORY}/security/advisories/new`,
  "Expires: 2027-06-30T00:00:00Z",
  "Preferred-Languages: en",
  `Policy: ${REPOSITORY}/blob/main/SECURITY.md`,
  "",
].join("\n"));
