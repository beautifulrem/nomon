// Finds pages by the words of the question. Everything is in this page: nothing is fetched and nothing is sent.
const words = (text) => text.toLowerCase().match(/[\p{L}\p{N}_]+/gu) ?? [];
const COMMON = new Set("a an and are can do does for from have how i in is it mean my of on or the to what when where which who why with".split(" "));

// A word in the title counts most, then in a heading, then in the text. Every word that is missing costs a page its place
// behind all pages that have more of them.
export function find(pages, question) {
  const asked = [...new Set(words(question))];
  if (!asked.length) return [];
  const wanted = asked.filter((word) => !COMMON.has(word));
  const stems = (wanted.length ? wanted : asked).map((word) => (word.length > 4 ? word.replace(/(ing|ed|es|s)$/, "") : word));
  const matches = (list, stem) => list.some((word) => word.startsWith(stem));
  return pages
    .map((page) => {
      const title = words(`${page.id} ${page.title}`), heads = words(`${page.parts.map(([, text]) => text).join(" ")} ${page.defines}`), text = words(page.text);
      let hits = 0, score = 0;
      for (const stem of stems) {
        let sections = 0;
        for (const word of heads) {
          if (word.startsWith(stem)) sections++;
          if (sections === 2) break;
        }
        const own = 12 * matches(title, stem) + 4 * sections + Number(matches(text, stem));
        if (own) hits += 1;
        score += own;
      }
      return { page, score, hits };
    })
    .filter(({ hits }) => hits)
    .sort((a, b) => b.hits - a.hits || b.score - a.score)
    .slice(0, 12)
    .map(({ page }) => {
      const part = page.parts.find(([, head]) => words(head).some((word) => stems.some((stem) => word.startsWith(stem))));
      return { page, part };
    });
}

function show() {
  const question = new URLSearchParams(location.search).get("q")?.trim() ?? "";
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
