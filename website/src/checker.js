// Runs checker/, the second implementation of the rules, inside a page. build.mjs compiles it to WebAssembly and packs
// it with this file into dist/checker.js, which a page reads only when somebody asks for a calculation. In front of it
// stands NOMON with `data`, from vectors/browser.py, and `wasm`, the program in gzip and base64.
import "wasm_exec";

const failure = (code) => Object.assign(new Error(code), { code });

// The three files that the program knows: the rules, the schema, and its standard input.
function files(input, data, print) {
  const encode = (text) => new TextEncoder().encode(text);
  const kept = { "/rules.toml": encode(data.toml), "/schema.json": encode(JSON.stringify(data.schema)) };
  const open = new Map([[0, { bytes: encode(input), at: 0 }]]);
  const decoder = new TextDecoder();
  const size = (bytes) => ({ size: bytes.length, mode: 0o100444, dev: 0, ino: 0, nlink: 1, uid: 0, gid: 0, rdev: 0, blksize: 4096, blocks: 0, atimeMs: 0, mtimeMs: 0, ctimeMs: 0, isDirectory: () => false });
  const write = (fd, bytes) => {
    if (fd === 1) print(decoder.decode(bytes, { stream: true }));
    return bytes.length;
  };
  return {
    constants: { O_WRONLY: 1, O_RDWR: 2, O_CREAT: 64, O_TRUNC: 512, O_APPEND: 1024, O_EXCL: 128, O_DIRECTORY: 65536 },
    writeSync: write,
    write: (fd, bytes, offset, length, position, done) => done(null, write(fd, bytes.subarray(offset, offset + length))),
    open(path, flags, mode, done) {
      if (!kept[path]) return done(failure("ENOENT"));
      const fd = open.size + 10;
      open.set(fd, { bytes: kept[path], at: 0 });
      done(null, fd);
    },
    fstat: (fd, done) => done(null, size(open.get(fd).bytes)),
    read(fd, into, offset, length, position, done) {
      const file = open.get(fd), piece = file.bytes.subarray(file.at, file.at + length);
      into.set(piece, offset);
      file.at += piece.length;
      done(null, piece.length);
    },
    close: (fd, done) => done(null),
    fsync: (fd, done) => done(null),
  };
}

async function compiled(packed) {
  const bytes = Uint8Array.from(atob(packed), (letter) => letter.charCodeAt(0));
  const wasm = new Response(new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip")));
  return WebAssembly.compile(await wasm.arrayBuffer());
}

let program;
// Answers a list of [name of the rule, input] in their order. A refusal comes back as { error }.
async function answer(questions) {
  program ??= compiled(globalThis.NOMON.wasm);
  const lines = questions.map(([fn, given], id) => JSON.stringify({ fn, id: `${id}`, in: given, v: 1 })).join("\n");
  let printed = "";
  const before = globalThis.fs;
  globalThis.fs = files(`${lines}\n`, globalThis.NOMON.data, (text) => { printed += text; });
  const go = new globalThis.Go();
  go.argv = ["checker", "/rules.toml"];
  try {
    await go.run(await WebAssembly.instantiate(await program, go.importObject));
  } finally {
    globalThis.fs = before;
    // Go leaves timers behind when it ends, and each would wake a program that is gone.
    for (const timer of go._scheduledTimeouts.values()) clearTimeout(timer);
  }
  return printed.trim().split("\n").map((line) => JSON.parse(line)).map(({ out, error }) => (error ? { error } : { out }));
}

// One at a time, because the program finds its files under a global name.
let last = Promise.resolve();
globalThis.NOMON.ask = (questions) => (last = last.catch(() => {}).then(() => answer(questions)));
