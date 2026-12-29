let ready;
// checker.js beside the page, read once and only when it is needed. A script tag works from a disk, a fetch does not.
export function checker() {
  ready ??= new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = "checker.js";
    script.onload = () => resolve(globalThis.NOMON);
    script.onerror = () => { ready = undefined; reject(new Error("checker.js is not beside this page")); };
    document.head.append(script);
  });
  return ready;
}

// A table row by row. A cell is text, never markup, because it may come from a file of somebody else.
export function fill(body, rows) {
  body.replaceChildren(...rows.map(([head, ...cells]) => {
    const row = document.createElement("tr"), first = document.createElement("th");
    first.scope = "row";
    first.textContent = head;
    row.append(first, ...cells.map((text) => Object.assign(document.createElement("td"), { textContent: text })));
    return row;
  }));
}
