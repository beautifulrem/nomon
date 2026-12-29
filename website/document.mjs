// Turns one Markdown document of the repository into a page of the site, with the list of all pages beside it.
import { Marked } from "marked";
import { statSync } from "node:fs";
import { posix } from "node:path";

const escape = (text) => text.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
const to = (from, target) => posix.relative(posix.dirname(from), target);

// The names that GitHub gives to headings, as in tests/test_links.py: a link works in both places.
const slugs = () => {
  const seen = new Map();
  return (heading) => {
    const slug = heading.toLowerCase().replace(/[^\p{L}\p{N}_\- ]/gu, "").replaceAll(" ", "-");
    const count = seen.get(slug) ?? 0;
    seen.set(slug, count + 1);
    return count ? `${slug}-${count}` : slug;
  };
};

// Nomon publishes the site on next. Other repositories use their default main branch.
export const REPOSITORY = "https://github.com/beautifulrem/nomon";
function sourceLink(repository, file) {
  const folder = file.endsWith("/") || statSync(new URL(`../${file}`, import.meta.url), { throwIfNoEntry: false })?.isDirectory();
  const branch = repository === REPOSITORY ? "next" : "main";
  return `${repository}/${folder ? "tree" : "blob"}/${branch}/${file}`;
}

// A link to another page of the site stays inside the site. Every other file is shown where the repository is.
const linked = (page, sections, repository) => {
  // The page of a round is made from a folder, and its links are written from inside that folder.
  const folder = page.file.endsWith("/") ? page.file : posix.dirname(page.file);
  const paths = new Map(sections.flatMap((section) => section.pages).filter((p) => p.there).map((p) => [p.file, p.path]));
  for (const name of ["try", "calculate", "check-round"]) paths.set(`website/src/${name}.html`, name);
  return (href) => {
    if (/^(#|[a-z]+:)/.test(href)) return href;
    const [file, anchor] = href.split("#");
    const target = posix.join(folder, file);
    const local = paths.get(target);
    return (local ? to(page.path, `${local}.html`) : sourceLink(repository, target)) + (anchor ? `#${anchor}` : "");
  };
};

// The same page as Markdown, for programs that read it. Its links lead where those of the page do.
export const plain = (page, text, sections, repository) => {
  const link = linked(page, sections, repository);
  return text.replace(/\]\(([^)\s]+)\)/g, (_, href) => `](${link(href)})`);
};

const markdown = (page, sections, repository, headings) => {
  const link = linked(page, sections, repository);
  const slug = slugs();
  let part = page.label;
  const named = new Map(); // a second table or text of a part gets a number, so that a list of them can be told apart
  const name = (kind) => {
    const words = `${kind}: ${part}`, count = (named.get(words) ?? 0) + 1;
    named.set(words, count);
    return count > 1 ? `${words}, ${count}` : words;
  };
  return new Marked({
    walkTokens(token) {
      if (token.type === "link") token.href = link(token.href);
    },
    renderer: {
      heading({ tokens, depth, text }) {
        const id = slug(text);
        const inner = this.parser.parseInline(tokens);
        part = inner.replace(/<[^>]*>/g, "");
        headings.push({ depth, id, text: part });
        return `<h${depth} id="${id}">${inner}</h${depth}>\n`;
      },
      // What scrolls sideways on a small screen can be reached and named without a mouse.
      table(token) {
        // The first cell says what its row is about, and a screen reader repeats it before each other cell.
        const line = (cells) => cells.map((cell, at) => {
          const inner = this.parser.parseInline(cell.tokens);
          return at || !inner ? `<td>${inner || "&nbsp;"}</td>` : `<th scope="row">${inner}</th>`;
        }).join("");
        const head = token.header.map((cell) => {
          const inner = this.parser.parseInline(cell.tokens);
          return inner ? `<th scope="col">${inner}</th>` : "<td></td>";
        }).join("");
        const body = token.rows.map((row) => `<tr>${line(row)}</tr>`).join("\n");
        return `<div class="wide" role="group" tabindex="0" aria-label="${name("Table")}"><table>
<thead><tr>${head}</tr></thead>
<tbody>${body}</tbody>
</table></div>\n`;
      },
      code({ text, lang }) {
        return `<pre tabindex="0" role="group" aria-label="${name(lang === "sh" ? "Commands" : "Text")}"><code>${escape(text)}</code></pre>\n`;
      },
      html({ text }) {
        return text.replace(/<!--.*?-->\n?/gs, "");
      },
    },
  });
};

const menu = (page, sections) => sections.map(({ name, pages }) => {
  const items = pages.map((other) => {
    if (!other.there) return `<li>${escape(other.label)} <small>not yet</small></li>`;
    const here = other === page ? ' aria-current="page"' : "";
    return `<li><a href="${to(page.path, `${other.path}.html`)}"${here}>${escape(other.label)}</a></li>`;
  }).join("\n");
  return `<details${pages.includes(page) ? " open" : ""}><summary>${escape(name)}</summary><ul>\n${items}\n</ul></details>`;
}).join("\n");

const contents = (headings) => {
  const parts = headings.filter(({ depth }) => depth === 2);
  if (parts.length < 3) return "";
  const items = parts.map(({ id, text }) => `<li><a href="#${id}">${text}</a></li>`).join("");
  return `<nav class="contents" aria-label="On this page"><p>On this page</p><ul>${items}</ul></nav>`;
};

const neighbours = (page, sections) => {
  const all = sections.flatMap((section) => section.pages).filter((other) => other.there);
  const at = all.indexOf(page);
  const link = (other, word, rel) =>
    other ? `<a rel="${rel}" href="${to(page.path, `${other.path}.html`)}">${word}: ${escape(other.label)}</a>` : "";
  return at < 0 ? "" : `<nav class="neighbours" aria-label="Next and previous page">${link(all[at - 1], "Previous", "prev")}${link(all[at + 1], "Next", "next")}</nav>`;
};

// What of a page worked at the last run of deploy/commands.py. A block that nobody may run, or that has changed since, is
// not claimed. A newer rules version makes the line say so.
// Data for a script in a page. No value may hold a "<", or a `</script>` in it would end the script.
export const inScript = (data) => JSON.stringify(data).replaceAll("<", "\\u003c");

export function stamp(text, ran, rules) {
  const shown = [...text.matchAll(/^```sh\n(.*?)^```$/gms)].map(([, commands]) => commands);
  const worked = shown.filter((commands) => ran?.worked.includes(commands));
  if (!worked.length) return "";
  const begins = worked.map((commands) => `the one that begins with <code>${escape(commands.split("\n")[0])}</code>`).join(", ");
  const what = worked.length === shown.length ? "all commands of this page worked." : `these blocks of commands worked: ${begins}. The others were not run.`;
  const old = ran.rules === rules ? "" : ` The rules are at version ${rules} now, so check them again.`;
  return `<p>On ${ran.day}, with rules version ${ran.rules} and runtime ${ran.runtime} of the chain, ${what}${old}</p>`;
}

// `known` has every page that a link can lead to, also those that the menu leaves out.
export function render({ page, text, sections, known = sections, frame, repository, body, checked }) {
  const headings = [];
  // A file with another home, such as SECURITY.md, keeps the line that names its reader in pages.json.
  const whole = page.about ? text.replace(/^# .+\n/m, (line) => `${line}\n${page.about}\n`) : text;
  let content = markdown(page, known, repository, headings).parse(whole);
  const title = headings[0].text;
  // The list of parts stands behind the title and the line that names the reader.
  content = content.replace("<p><strong>Reader:</strong>", '<p class="about"><strong>Reader:</strong>');
  const start = content.indexOf("<h2");
  if (start > 0) content = content.slice(0, start) + contents(headings) + content.slice(start);
  const source = sourceLink(repository, page.file);
  const report = `${repository}/issues/new?title=${encodeURIComponent(`Page ${page.id || page.label}: `)}`;
  const { ran, rules, today } = checked ?? {};
  const review = whole.match(/\*\*Review:\*\* (\d{4}-\d\d-\d\d)/)?.[1];
  const late = review < today ? `<p>This page was due for a review on ${review}.</p>` : "";
  const fill = {
    title, text: content + (body ?? ""), menu: menu(page, sections), neighbours: neighbours(page, sections),
    footer: `${stamp(text, ran, rules)}${late}<p>${page.id ? `Page ${page.id}. ` : ""}<a href="${source}">Source of this page</a>. <a href="${report}">Report a problem with it</a>.</p>`,
    root: to(page.path, "x").slice(0, -1),
  };
  const html = frame.replace(/<!--(\w+)-->|%(root)%/g, (whole, a, b) => fill[a ?? b] ?? whole);
  // The search needs to know which words stand on a page, not how often, and that keeps its page small.
  const plain = [...new Set(content.replace(/<[^>]*>/g, " ").toLowerCase().match(/[\p{L}\p{N}_]{3,}/gu))].join(" ");
  // What a row of a table begins with, such as a reason code or a parameter, is explained there, and so are the
  // questions that the page names. The search counts both like a heading.
  const terms = [...content.matchAll(/<th scope="row"><code>([^<]*)<\/code>/g)].map((found) => found[1]);
  const asked = whole.match(/\*\*Questions:\*\* (.+?\?)/)?.[1] ?? "";
  const entry = { id: page.id, title, path: `${page.path}.html`, parts: headings.slice(1).map(({ id, text }) => [id, text]), defines: `${asked} ${terms.join(" ")}`, text: plain };
  return { html, entry };
}
