// Says how old the reading of the chain is, and when it is too old to be called the state of the subnet (DSH-03). The page
// was made at one moment. So a validator that stops, or a site that nobody builds any more, turns it old by itself.
const HOUR = 3_600_000;

export function tell(node, now) {
  // A clock before the reading is wrong, and a time that is no number compares as false. Neither can show that it is new.
  const read = Number(node.dataset.read) * 1000, sure = now >= read, stale = !(sure && now <= Number(node.dataset.due) * 1000);
  const hours = Math.floor((now - read) / HOUR), ago = hours < 1 ? "less than an hour ago" : hours < 48 ? `${hours} h ago` : `${Math.floor(hours / 24)} days ago`;
  node.textContent = !sure
    ? "Stale. There is no good reading of the chain yet, or its time does not fit your clock. These values may be wrong now."
    : stale
    ? `Stale. The chain was last read ${ago}. These values were true then, and may be wrong now.`
    : `The chain was read ${ago}.`;
  node.classList.toggle("stale", stale);
}

for (const node of globalThis.document?.querySelectorAll("[data-due]") ?? []) {
  tell(node, Date.now());
  setInterval(() => tell(node, Date.now()), 60_000);
}
