// Offline browser demo for the real start-line weights unpack.wasm.
// Implements the five-function `nomon` host ABI (docs/engine.md section 2).
// Note: the browser is NOT the validator sandbox; this page exists only to show hash rejection.

const K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

const rotr = (x, n) => (x >>> n) | (x << (32 - n));

// Pure-JS SHA-256 so the page works offline even from file:// without SubtleCrypto.
export function sha256Hex(bytes) {
  const len = bytes.length;
  const bitLen = len * 8;
  const paddedLen = Math.ceil((len + 9) / 64) * 64;
  const buf = new Uint8Array(paddedLen);
  buf.set(bytes);
  buf[len] = 0x80;
  const view = new DataView(buf.buffer);
  view.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false);
  view.setUint32(paddedLen - 4, bitLen >>> 0, false);

  let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
  let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
  const w = new Uint32Array(64);
  for (let i = 0; i < paddedLen; i += 64) {
    for (let j = 0; j < 16; j++) w[j] = view.getUint32(i + j * 4, false);
    for (let j = 16; j < 64; j++) {
      const s0 = rotr(w[j - 15], 7) ^ rotr(w[j - 15], 18) ^ (w[j - 15] >>> 3);
      const s1 = rotr(w[j - 2], 17) ^ rotr(w[j - 2], 19) ^ (w[j - 2] >>> 10);
      w[j] = (w[j - 16] + s0 + w[j - 7] + s1) >>> 0;
    }
    let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
    for (let j = 0; j < 64; j++) {
      const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      const ch = (e & f) ^ (~e & g);
      const t1 = (h + S1 + ch + K[j] + w[j]) >>> 0;
      const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const t2 = (S0 + maj) >>> 0;
      h = g; g = f; f = e; e = (d + t1) >>> 0;
      d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
    h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
  }
  return [h0, h1, h2, h3, h4, h5, h6, h7].map((v) => v.toString(16).padStart(8, "0")).join("");
}

export function fromBase64(text) {
  const raw = atob(text);
  const out = new Uint8Array(raw.length);
  for (let i = 0; i < raw.length; i++) out[i] = raw.charCodeAt(i);
  return out;
}

export function flipPatchByte(patch, index) {
  const copy = new Uint8Array(patch);
  const at = Math.max(0, Math.min(copy.length - 1, index));
  copy[at] ^= 0xff;
  return copy;
}

export function toHexLines(bytes, flippedAt = null) {
  const parts = [];
  for (let i = 0; i < bytes.length; i++) {
    const hex = bytes[i].toString(16).padStart(2, "0");
    parts.push(i === flippedAt ? `[${hex}]` : hex);
  }
  return parts.join(" ");
}

export async function runUnpack(wasmBytes, oldBytes, patchBytes) {
  const inputs = [oldBytes, patchBytes];
  const outputLimit = oldBytes.length + 1024;
  let out = new Uint8Array(0);
  let memory = null;
  const checkMem = (ptr, len) => {
    if (!memory || ptr < 0 || len < 0 || ptr + len > memory.buffer.byteLength) {
      throw new Error("X_BAD_CALL: memory range out of bounds");
    }
  };
  const imports = {
    nomon: {
      input_len: (which) => {
        if (which !== 0 && which !== 1) throw new Error("X_BAD_CALL: invalid input");
        return BigInt(inputs[which].length);
      },
      read: (which, offsetBig, ptr, len) => {
        if (which !== 0 && which !== 1) throw new Error("X_BAD_CALL: invalid input");
        const offset = Number(offsetBig);
        if (offset < 0 || len < 0) throw new Error("X_BAD_CALL: negative offset or length");
        checkMem(ptr, len);
        const src = inputs[which];
        const count = Math.max(0, Math.min(len, src.length - offset));
        if (count > 0) new Uint8Array(memory.buffer, ptr, count).set(src.subarray(offset, offset + count));
        return count;
      },
      write: (ptr, len) => {
        if (len < 0) throw new Error("X_BAD_CALL: negative write length");
        checkMem(ptr, len);
        if (out.length + len > outputLimit) throw new Error("X_OUTPUT: output exceeds limit");
        const next = new Uint8Array(out.length + len);
        next.set(out);
        next.set(new Uint8Array(memory.buffer, ptr, len), out.length);
        out = next;
      },
      output_len: () => BigInt(out.length),
      read_output: (offsetBig, ptr, len) => {
        const offset = Number(offsetBig);
        if (offset < 0 || len < 0) throw new Error("X_BAD_CALL: negative offset or length");
        checkMem(ptr, len);
        const count = Math.max(0, Math.min(len, out.length - offset));
        if (count > 0) new Uint8Array(memory.buffer, ptr, count).set(out.subarray(offset, offset + count));
        return count;
      },
    },
  };
  try {
    const { instance } = await WebAssembly.instantiate(wasmBytes, imports);
    memory = instance.exports.memory;
    const rc = instance.exports.nomon_run();
    if (rc !== 0) {
      return { ok: false, code: "X_TRAP", rc, output: new Uint8Array(0), sha256: null, error: `nomon_run returned ${rc}` };
    }
    return { ok: true, code: "ok", rc: 0, output: out, sha256: sha256Hex(out), error: null };
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    const code = msg.startsWith("X_") ? msg.split(":")[0] : "X_TRAP";
    return { ok: false, code, rc: -1, output: new Uint8Array(0), sha256: null, error: msg };
  }
}

export function mountDemo(doc, data, wasmBytes) {
  const oldBytes = fromBase64(data.old_tree_b64);
  const originalPatch = fromBase64(data.patch_b64);
  let activePatch = new Uint8Array(originalPatch);
  let flippedIndex = null;

  const offsetInput = doc.getElementById("byte-offset");
  const flipBtn = doc.getElementById("flip-btn");
  const resetBtn = doc.getElementById("reset-btn");
  const unpackBtn = doc.getElementById("unpack-btn");
  const patchHex = doc.getElementById("patch-hex");
  const verdictEl = doc.getElementById("verdict");
  const rcEl = doc.getElementById("out-rc");
  const expectedEl = doc.getElementById("out-expected");
  const actualEl = doc.getElementById("out-actual");
  const metaEl = doc.getElementById("out-meta");
  const noteEl = doc.getElementById("out-note");
  verdictEl.setAttribute("role", "status");

  offsetInput.required = true;
  offsetInput.max = String(originalPatch.length - 1);
  expectedEl.textContent = data.new_tree_sha256;
  metaEl.textContent = `${data.label} | old ${oldBytes.length} B | patch ${originalPatch.length} B | unpack.wasm ${wasmBytes.length} B (${data.unpack_wasm_sha256.slice(0, 12)})`;

  const renderPatch = () => {
    const hex = toHexLines(activePatch, flippedIndex);
    if (flippedIndex === null) {
      patchHex.textContent = hex;
      patchHex.scrollTop = 0;
      return;
    }
    const at = hex.indexOf("["), mark = doc.createElement("mark");
    mark.textContent = hex.slice(at, at + 4);
    patchHex.replaceChildren(hex.slice(0, at), mark, hex.slice(at + 4));
    patchHex.scrollTop = mark.offsetTop - patchHex.clientHeight / 2;
  };

  let turn = 0;
  const evaluate = async () => {
    const mine = ++turn;
    const res = await runUnpack(wasmBytes, oldBytes, activePatch);
    if (mine !== turn) return;
    const matched = res.ok && res.sha256 === data.new_tree_sha256;
    rcEl.textContent = `${res.rc} (${res.ok && !matched ? "X_HASH" : res.code})`;
    actualEl.textContent = res.sha256 ?? "none (unpacker refused the patch)";
    if (matched) {
      verdictEl.textContent = "MATCH: SHA-256 equals the expected new tree.";
      verdictEl.className = "verdict ok";
      noteEl.textContent = flippedIndex === null
        ? `Restored ${res.output.length} bytes byte for byte.`
        : `Changing byte ${flippedIndex} left the output unchanged. Try offset 324.`;
    } else {
      const reason = res.ok ? "X_HASH (SHA-256 mismatch)" : res.error;
      verdictEl.textContent = `REJECTED: ${reason}`;
      verdictEl.className = "verdict fail";
      noteEl.textContent = flippedIndex === null
        ? "Patch failed verification."
        : `Flipped byte at offset ${flippedIndex}. The output must match the expected hash to pass.`;
    }
  };

  flipBtn.addEventListener("click", async () => {
    if (!offsetInput.reportValidity()) return;
    const idx = offsetInput.valueAsNumber;
    flippedIndex = idx;
    activePatch = flipPatchByte(originalPatch, idx);
    renderPatch();
    await evaluate();
  });

  resetBtn.addEventListener("click", async () => {
    flippedIndex = null;
    activePatch = new Uint8Array(originalPatch);
    renderPatch();
    await evaluate();
  });

  unpackBtn.addEventListener("click", evaluate);

  renderPatch();
  void evaluate();
}

if (typeof window !== "undefined" && window.__NOMON_TRY_DATA__) {
  const bytes = fromBase64(window.__NOMON_TRY_WASM_B64__);
  mountDemo(document, window.__NOMON_TRY_DATA__, bytes);
}
