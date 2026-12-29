// Finds pages by the words of the question. Everything is in this page: nothing is fetched and nothing is sent.
const words = (text) => text.toLowerCase().match(/[\p{L}\p{N}_]+/gu) ?? [];
const COMMON = new Set("a an and are can do does for from have how i in is it mean my of on or the to what when where which who why with".split(" "));

// A word in the title counts most, then in a heading, then in the text. Every word that is missing costs a page its place
// behind all pages that have more of them.
export function find(pages, question) {
  const asked = words(question);
  const wanted = asked.filter((word) => !COMMON.has(word));
  const stems = (wanted.length ? wanted : asked).map((word) => (word.length > 4 ? word.replace(/(ing|ed|es|s)$/, "") : word));
  const count = (list, stem) => list.filter((word) => word.startsWith(stem)).length;
  return pages
    .map((page) => {
      const title = words(`${page.id} ${page.title}`), heads = words(`${page.parts.map(([, text]) => text).join(" ")} ${page.defines}`), text = words(page.text);
      let hits = 0, score = 0;
      for (const stem of stems) {
        const own = 12 * Math.min(1, count(title, stem)) + 4 * Math.min(2, count(heads, stem)) + Math.min(1, count(text, stem));
        if (own) hits += 1;
        score += own;
      }
      const part = page.parts.find(([, head]) => stems.some((stem) => count(words(head), stem)));
      return { page, part, rank: hits * 100 + score, hits };
    })
    .filter(({ hits }) => hits)
    .sort((a, b) => b.rank - a.rank)
    .slice(0, 12);
}

function show() {
  const question = new URLSearchParams(location.search).get("q") ?? "";
  document.querySelector("#q").value = question;
  if (!question) return;
  const found = find(window.__NOMON_PAGES__, question);
  document.querySelector("#count").textContent = `${found.length || "No"} page${found.length === 1 ? "" : "s"} for “${question}”.`;
  document.querySelector("#found").replaceChildren(...found.map(({ page, part }) => {
    const item = document.createElement("li"), link = document.createElement("a");
    link.href = page.path;
    link.textContent = page.title;
    item.append(link);
    if (part) {
      const deeper = document.createElement("a");
      deeper.href = `${page.path}#${part[0]}`;
      deeper.textContent = part[1];
      item.append(", part ", deeper);
    }
    return item;
  }));
}

if (typeof document !== "undefined") show();
