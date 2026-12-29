# Website

Build and check the site from the repository root with the Node version in `mise.toml`. The first build downloads the packages pinned in `website/package-lock.json`.

```sh
mise exec -- deploy/check.sh website
```

Open `website/dist/index.html` in a browser. For the offline demo, open `website/dist/try.html` and wait for the two hashes to match. Select **Flip byte** to see the mismatch, then **Restore original patch** to recover the original result. The page contains the decoder, the old bytes and the patch. You can take it offline as a single file.

`pages.json` lists every document with its section, its file in this repository and its address on the site. Each becomes an HTML page without a script, and its Markdown stands beside it. A page that is not written names the work package that it waits for, and the menu says "not yet".

`rounds/<network>/<round>.html` is the permanent page of a round. `deploy/round_page.py` makes it from the folder `rounds/<network>/<round>/` of this repository, and a folder that does not match its signature stops the build. To see such pages before there is a round, build with the recorded rounds of a local chain: `NOMON_ROUNDS=tests/rounds npm run build`. `rounds/index.json` lists every round with its hash for programs.

`calculate.html` and `check-round.html` run `checker/`, the Go implementation of the rules, as WebAssembly. The build compiles it, so it needs Go and uv beside Node, in the versions of `mise.toml`. The program and its data are in `dist/checker.js`, about 2.4 MB, and a page reads that file only when somebody asks for a calculation. `tests/test_browser.py` compares it with the published vectors.

`dist/llms.txt` is one text for a coding assistant: the pages, the whole way to a valid entry with the source of the sample, and what we claim beside what is not proven.

`check.mjs` opens every built page and stops at a fault for people who use a keyboard or a screen reader, a dead link, a page without its content policy, a request to another host, a cookie, or a first view over 300 KB. `deploy/pages.py` writes the generated parts: the state of the chain, the claims and the reference. `deploy/commands.py` runs the commands that the pages show.

That check cannot see everything. On 2026-12-28 every page was also opened in Chrome, 1,280, 360 and 320 pixels wide, with axe 4.14.1, and walked through with the Tab key. Repaired since: rows of tables without a header, parts with the same name, a field without a visible focus, links of the home page that the keyboard could not reach before one scrolled to them, and a dial whose name left out the hour that it shows. Whoever asks the system for less motion gets the home page without the moving scene.

axe cannot measure words above the scene of the home page, so their contrast was measured in pictures at 25 places of the scroll, and closer together around dusk, on 2026-12-29. With the scene and without it, all words reach 4.5 to 1, or 3 to 1 where they are large; the worst 2% of the ground around a word were left out. The links in the header, the hour and the captions of the stones have a soft piece of plain ground behind them for that, because at dusk neither ink can be read on the ground alone. Words that fade in or out are weaker while they do. Nobody has listened to the pages with a screen reader yet; only the tree that it reads was looked at.

| Path | What it is |
|---|---|
| `src/day.js` | The whole page as one day: sun, camera and stones per scroll position |
| `src/render.js`, `src/scenes.js` | WebGL2 renderer and what stands on the ground |
| `src/hand.js`, `src/react.js` | How the stones answer the pointer |
| `src/relief.json` | The three relief maps from the measurements below |
| `src/age.js` | Says how old the reading of the chain is, and when it is stale |
| `src/search.js` | The search. The index is inside the page, and nothing is sent |
| `src/checker.js`, `src/load.js` | The Go checker inside a page |
| `src/calculate.js` | The calculators for miners and stakers |
| `src/check-round.js`, `src/round.js`, `src/chain.js` | The check of a round, and what it reads from the chain after a click |
| `src/page.html`, `src/page.css` | The frame for a document of the repository: stone ground, ink text |
| `logo/` | Mark for light and dark ground, one-colour mark, wordmark, avatar |

**The rule of the design:** flat is what did not change, raised is what changed, and the shadow is what it costs. Colours follow the height of the sun. The four fixed ones are ink `#11152B`, stone `#F6F4F2`, shadow `#8EA3DC` and night `#4A5B87`.

## Where the numbers come from

- **Bars.** The [SmolLM2-135M comparison](../research/domain-study/bars.json) uses BF16 weights and zstd level 3. The Instruct release takes 269,060,689 bytes uncompressed, 210,438,407 with zstd, 153,096,713 with the BitX method and 140,702,329 with ordered differences. Check these sizes with `uv run --locked python research/paper_numbers.py bars`.
- **Reliefs.** ripgrep 15.0.0 to 15.1.0 for Linux x86-64: 12.1% of the bytes lie in no 16-byte window of the old version. AntennaPod 3.12.3 to 3.13.0, unpacked: 32.3%. A 512 KiB slice of SmolLM2-135M against Instruct: 23.0% of the bits flipped. These describe the change, not the size of a patch.

## Reproduce the offline example

The two files are `model.safetensors` from [Qwen3-0.6B](https://huggingface.co/Qwen/Qwen3-0.6B/tree/c1899de289a04d12100db370d81485cdf75e47ca) and [its fine-tune](https://huggingface.co/ambuj1/medical-paper-sorter-0.6b-frugl/tree/da6ac54ae7f66404c926b758933dc0dae14016da). Both releases use the [Apache License 2.0](../LICENSE). We extracted 1,024 bytes from each, starting at byte 1,408,992,808 of the first and 1,060,090,544 of the second, counting from zero. Each slice gets the tree header `bf16\0` followed by `1024\n`. The [sample](src/try-data.json) stores the old tree and the patch produced by the weights start line. It also gives the SHA-256 of both trees, the patch and the unpacker. This small example demonstrates exact restoration only.

## Licences

The font Special Gothic is under the OFL (`src/OFL.txt`). GSAP comes from npm under its own free licence, not an open-source one; Lenis is MIT. `wasm_exec.js` comes from the Go installation of the build (BSD-3-Clause). Only the build uses esbuild and marked, both MIT. Only the check uses axe-core (MPL-2.0) and jsdom (MIT).
