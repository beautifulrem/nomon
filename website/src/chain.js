// Reads registered hotkeys and weights from a node of the chain, over its public interface. It never signs.
const PALLET = "0x658faa385070e074c85bf6b568cf0555"; // twox128("SubtensorModule"), as are the names below
const HELD = "9f99a2ce711f3a31b2fc05604c93f179"; // twox128("Keys"): the account behind each UID
const WEIGHTS = "a1e7036061f484bc3048a64b64e35ec4", OWNER = "68b7553499633fe05caf4d8a51aefe5c"; // "Weights", "SubnetOwnerHotkey"
const MECHANISM = 4096; // the weights of mechanism m of subnet n stand under m * 4096 + n
const LETTERS = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz";
const WAIT_MS = 20_000;

const u16 = (value) => [value & 255, value >> 8].map((byte) => byte.toString(16).padStart(2, "0")).join("");
const pair = (hex, at) => parseInt(hex.slice(at + 2, at + 4) + hex.slice(at, at + 2), 16);

// The 32 bytes of an account, in hex. Its last two bytes are a checksum that the rules have checked already.
export function publicKey(address) {
  let value = 0n;
  for (const letter of address) value = value * 58n + BigInt(LETTERS.indexOf(letter));
  return value.toString(16).padStart(70, "0").slice(2, 66);
}

// A list of (UID, weight): its length as a compact number, then two bytes each, low byte first.
export function weightsOf(hex) {
  if (!hex) return {};
  const first = parseInt(hex.slice(2, 4), 16), wide = first & 3;
  const length = wide === 0 ? first >> 2 : pair(hex, 2) >> 2, rows = {};
  if (wide > 1) throw new Error("a list of weights is longer than any that we know");
  for (let at = wide ? 6 : 4, row = 0; row < length; row += 1, at += 8) rows[pair(hex, at)] = pair(hex, at + 4);
  return rows;
}

function connect(url, Socket) {
  const socket = new Socket(url), waiting = new Map();
  let last = 0;
  const opened = new Promise((resolve, reject) => {
    socket.onopen = resolve;
    socket.onerror = socket.onclose = () => {
      const error = new Error("The node of the chain does not answer.");
      reject(error);
      for (const [, fail] of waiting.values()) fail(error);
    };
    setTimeout(() => socket.onerror(), WAIT_MS);
  });
  socket.onmessage = ({ data }) => {
    const { id, result, error } = JSON.parse(data), [done, fail] = waiting.get(id) ?? [];
    waiting.delete(id);
    if (error) fail?.(new Error(`The node refuses: ${error.message}`));
    else done?.(result);
  };
  const call = async (method, ...params) => {
    await opened;
    return new Promise((done, fail) => {
      waiting.set(last += 1, [done, fail]);
      socket.send(JSON.stringify({ id: last, jsonrpc: "2.0", method, params }));
    });
  };
  return { call, close: () => socket.close() };
}

// What the chain says about a round. `hotkeys` are all accounts that the files name; the chain knows only their bytes.
export async function ask(network, head, rows, hotkeys, Socket = WebSocket) {
  const node = connect(network.endpoints[0], Socket), netuid = u16(network.netuid);
  try {
    const names = new Map(hotkeys.map((hotkey) => [`0x${publicKey(hotkey)}`, hotkey]));
    const at = async (block) => {
      const hash = await node.call("chain_getBlockHash", block);
      if (!hash) throw new Error(`The node does not know block ${block}.`);
      const keys = await node.call("state_getKeysPaged", PALLET + HELD + netuid, 1000, null, hash);
      const held = await Promise.all(keys.map((key) => node.call("state_getStorage", key, hash)));
      const uids = keys.map((key) => pair(key, key.length - 4));
      // In the order of the UIDs, as Chain.hotkeys has it.
      return { hash, held: held.map((account, row) => ({ uid: uids[row], hotkey: names.get(account) ?? account })).sort((a, b) => a.uid - b.uid) };
    };
    const plan = await at(head.plan_block);
    const account = await node.call("state_getStorage", PALLET + OWNER + netuid, plan.hash);
    const owner = names.get(account) ?? account;
    // Each mechanism at the block in which its weights were read back, with the accounts of that block.
    const weights = {}, sent = {};
    for (const [mechanism, block] of Object.entries(Object.fromEntries((rows ?? []).map((row) => [row.mechanism, row.block])))) {
      const now = await at(block), sender = now.held.find(({ hotkey }) => hotkey === network.validators[0]);
      const key = PALLET + WEIGHTS + u16(mechanism * MECHANISM + network.netuid) + u16(sender?.uid ?? 65535);
      const found = weightsOf(await node.call("state_getStorage", key, now.hash));
      weights[mechanism] = Object.fromEntries(now.held.filter(({ uid }) => found[uid]).map(({ uid, hotkey }) => [hotkey, found[uid]]));
      sent[mechanism] = now.held.map(({ hotkey }) => hotkey);
    }
    return { hotkeys: plan.held.map(({ hotkey }) => hotkey), owner, sent, weights };
  } finally {
    node.close();
  }
}
