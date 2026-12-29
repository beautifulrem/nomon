"""The site: every page of website/pages.json, who runs its commands, and what a visitor needs (DOC-01, DOC-03, WEB-04)."""

import json
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from datetime import date

import pytest
import typer
from bittensor.cli import main as btcli
from typer.core import TyperGroup

from deploy import commands
from deploy.commands import blocks, differs, pages
from tests.test_links import ROOT

SITE = ROOT / "website"
SECTIONS = json.loads((SITE / "pages.json").read_text())
PAGES = {page["id"]: page for section in SECTIONS for page in section["pages"]}
FIELDS = re.compile(
    r"\*\*Reader:\*\* (?P<reader>.+?) \*\*Questions:\*\* (?P<questions>.+?\?) \*\*Owner:\*\* (?P<owner>.+?) "
    r"\*\*Source:\*\* (?P<source>.+?) \*\*Review:\*\* (?P<review>\d{4}-\d\d-\d\d)\."
)
# Files that also stand somewhere else keep the line in pages.json.
ABOUT = {page["file"]: page["about"] for page in PAGES.values() if "about" in page}


def test_every_page_says_for_whom_it_is_who_owns_it_and_where_it_comes_from():
    wrong = [name for name, text in pages().items() if not FIELDS.search(ABOUT.get(name, text))]
    assert not wrong, f"no line with Reader, Questions, Owner, Source and Review: {wrong}"
    for name, text in pages().items():
        date.fromisoformat(FIELDS.search(ABOUT.get(name, text))["review"])  # ty: ignore[not-subscriptable]
        assert len(re.findall(r"^# ", re.sub(r"```.*?```", "", text, flags=re.DOTALL), re.MULTILINE)) == 1, name


def test_every_block_of_commands_is_run_or_says_why_not():
    wrong = []
    for name, text in pages().items():
        assert text.count("```sh\n") == len(blocks(text)), name
        for block in blocks(text):
            kind, _, rest = block.how.partition(": ")
            if kind == "test":
                file, _, test = rest.partition("::")
                good = (ROOT / file).is_file() and re.search(
                    rf"^(def |){test}\(\)?", (ROOT / file).read_text(), re.MULTILINE
                )
            else:
                good = block.how in {"run", "run: network"} or (kind == "not run" and len(rest) > 20)
            if not good:
                wrong.append(f"{name}: {block.how or 'no line'} above `{block.commands.splitlines()[0]}`")
    assert not wrong, "\n".join(wrong)


def test_every_rule_of_the_specification_has_its_test():
    rules = {
        name: test
        for page, text in pages().items()
        if page.startswith("docs/spec/")
        for name, test in re.findall(r"^\| `(\w+\.\d+)` \| .+ \| `([^`]+)` \|$", text, re.MULTILINE)
    }
    assert len(rules) > 70
    missing = []
    for name, test in rules.items():
        file, _, function = test.partition("::")
        if not (ROOT / file).is_file() or not re.search(
            rf"^(def|fn) {function}\(", (ROOT / file).read_text(), re.MULTILINE
        ):
            missing.append(f"{name}: {test}")
    assert not missing


def test_the_output_on_a_page_is_the_output_of_the_command():
    assert differs("a 1\n…\nc …\n", "x\na 1\nb\nc 7\n") == ""
    assert differs("a 1\n", "a 2\n") == "a 1"
    assert differs("b\na\n", "a\nb\n") == "a"


def test_a_command_that_fails_is_found():
    planted = "from deploy.commands import blocks, run; import sys; sys.exit(len(run('x', blocks(sys.argv[1]), set())))"
    page = "<!-- run -->\n```sh\necho good\n```\n\n```text\ngood\n```\n\n<!-- run -->\n```sh\nfalse\n```\n\n<!-- run -->\n```sh\necho a\n```\n\n```text\nb\n```\n"
    done = subprocess.run([sys.executable, "-c", planted, page], check=False, cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 2, done.stdout + done.stderr


NODE = pytest.mark.skipif(
    shutil.which("node") is None or not (SITE / "node_modules").is_dir() or not (SITE / "dist").is_dir(),
    reason="the site is not built here; `deploy/check.sh website` builds it and runs this",
)


def looked_at(folder) -> subprocess.CompletedProcess:
    return subprocess.run(["node", "check.mjs", folder], check=False, cwd=SITE, capture_output=True, text=True)


@NODE
def test_a_page_that_shuts_somebody_out_is_found(tmp_path):
    shutil.copy(SITE / "dist/page.css", tmp_path)
    page = (SITE / "dist/docs/index.html").read_text().replace("../", "").replace("</main>", "PLANTED</main>")
    links = re.compile(r'(<a[^>]*href=")(?!#|https:)[^"]*"')
    whole = links.sub(r'\1index.html"', page).replace('action="search.html"', 'action="index.html"')
    faults = {
        "": "1 pages: no fault",
        '<img src="data:,">': "image-alt",
        "<button></button>": "button-name",
        '<a href="index.html" tabindex="3">x</a>': "a tabindex above 0",
        '<a href="gone.html">x</a>': "the link to gone.html leads nowhere",
        '<a href="#gone">x</a>': "index.html has no part gone",
        '<script src="https://example.org/a.js"></script>': "loads https://example.org/a.js",
        '<script>document.cookie = "a=1"</script>': "uses document.cookie",
        "<script>fetch('https:' + '//example.org')</script>": "runs a script that its policy does not name",
        '<ul class="walls"><li>x</li></ul>': "hides its lists without a script",
        f"<p>{'x' * 300_000}</p>": "the first view has",
    }
    for planted, said in faults.items():
        (tmp_path / "index.html").write_text(whole.replace("PLANTED", planted))
        done = looked_at(tmp_path)
        assert done.returncode == (1 if planted else 0), done.stdout
        assert said in done.stdout, planted
    policy = re.search(r'<meta http-equiv="Content-Security-Policy" content="([^"]+)">\n', whole)
    assert policy
    late = whole.replace(policy[0], "").replace("</head>", f"{policy[0]}</head>").replace("PLANTED", "")
    (tmp_path / "index.html").write_text(late)
    assert "index.html: has no policy, or a weaker one" in looked_at(tmp_path).stdout, (
        "it stands behind the style sheet"
    )
    weaker = {
        policy[0]: "",
        "default-src 'none'": "default-src 'self'",
        "img-src data:": "img-src *",
        "base-uri 'none'; ": "",
        "font-src data:": "font-src data:; connect-src wss://example.org",
    }
    for old, new in weaker.items():
        (tmp_path / "index.html").write_text(whole.replace("PLANTED", "").replace(old, new, 1))
        assert "index.html: has no policy, or a weaker one" in looked_at(tmp_path).stdout, old


# Questions of a newcomer in their own words, and the page that answers. RQ-19 and the checklist of the wiki report ask
# that ten find the right page among the first three.
ASKED = {
    "how do I start without a wallet": "S3",
    "why does one wrong byte fail": "C4",
    "what does X_HASH mean": "R3",
    "who can change the rules": "H1",
    "official address of the subnet": "S4",
    "when do I have to commit": "C1",
    "what is burned": "C8",
    "report a vulnerability": "O1",
    "what can I lose": "P8",
    "what is not proven": "O7",
}


@NODE
def test_the_site_links_to_the_files_and_folders_of_its_branch():
    doc = (SITE / "dist/rounds/index.html").read_text()
    assert "/blob/next/docs/rounds.md" in doc
    assert "/tree/next/checker" in doc


@NODE
def test_repeating_a_search_word_does_not_crowd_out_a_better_match():
    script = """
import { find } from "./src/search.js";
const page = { id: "", parts: [], defines: "" };
const pages = [{ ...page, title: "gain", text: "" }, { ...page, title: "rules", text: "gain cost" }];
console.log(find(pages, "cost " + "gain ".repeat(20))[0].page.title);
"""
    result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=SITE, capture_output=True, check=True)
    assert result.stdout.strip() == b"rules"


@NODE
def test_the_search_finds_the_page_that_answers():
    script = (
        'import fs from "node:fs"; import { find } from "./src/search.js";'
        'const page = fs.readFileSync("dist/search.html", "utf8");'
        "const pages = JSON.parse(page.match(/__NOMON_PAGES__=(.*?);<\\/script>/s)[1]);"
        "const asked = JSON.parse(process.argv[1]);"
        "console.log(JSON.stringify(asked.map((q) => find(pages, q).slice(0, 3).map(({ page }) => page.id))));"
    )
    done = subprocess.run(
        ["node", "--input-type=module", "-e", script, json.dumps(list(ASKED))],
        check=True,
        cwd=SITE,
        capture_output=True,
        text=True,
    )
    found = dict(zip(ASKED, json.loads(done.stdout), strict=True))
    assert not {question: ids for question, ids in found.items() if ASKED[question] not in ids}


def test_one_thing_has_one_name():
    glossary = (ROOT / "docs/concepts/glossary.md").read_text()
    refused = [
        word for row in re.findall(r"^\| ([a-z ,]+) \| [a-z]+ \|$", glossary, re.MULTILINE) for word in row.split(", ")
    ]
    assert len(refused) >= 5
    texts = {name: text for name, text in pages().items() if name != "docs/concepts/glossary.md"}
    found = [
        f"{name}: {word}"
        for name, text in texts.items()
        for word in refused
        if re.search(rf"\b{word}s?\b", text, re.IGNORECASE)
    ]
    assert not found


def test_the_runtime_can_not_be_seen_before_the_commands_have_run():
    """checked.json has a line for a page only from a run of all commands and named tests with a network."""
    seen = json.loads((SITE / "checked.json").read_text())
    ran = ("run", "test: tests/")
    assert seen.keys() <= {name for name, text in pages().items() if any(b.how.startswith(ran) for b in blocks(text))}
    assert "docs/mine/submit.md" not in seen, "nobody runs its commands"


def test_a_skipped_test_gives_a_page_no_date(tmp_path, monkeypatch, capsys):
    """pytest ends with 0 for a test that it skipped, and so nobody checked the page."""
    skipped = 'echo "1 passed, 1 skipped in 0.08s"'
    texts = {"docs/a.md": f"<!-- run -->\n```sh\n{skipped}\n```\n", "docs/b.md": "<!-- run -->\n```sh\ntrue\n```\n"}
    monkeypatch.setattr(commands, "pages", lambda: texts)
    monkeypatch.setattr(commands, "ROOT", tmp_path)
    monkeypatch.setattr(commands, "CHECKED", tmp_path / "checked.json")
    monkeypatch.setattr(commands, "versions", lambda: {"rules": 1})
    monkeypatch.setattr(sys, "argv", ["commands.py", "--network"])
    assert commands.main() == 0
    assert json.loads((tmp_path / "checked.json").read_text()) == {"docs/b.md": {"rules": 1, "worked": ["true\n"]}}
    assert "not checked: docs/a.md" in capsys.readouterr().out, "deploy/check.sh looks for these words"
    texts["docs/b.md"] += "<!-- run: network -->\n```sh\nfalse\n```\n"
    (tmp_path / "checked.json").write_text("as it was")
    assert commands.main() == 1
    assert (tmp_path / "checked.json").read_text() == "as it was", "a command failed, so no page gets a new day"


@NODE
def test_a_page_claims_only_the_commands_that_worked():
    seen = {"day": "2026-12-27", "rules": 1, "runtime": 602, "worked": ["one\nmore\n", "two <a>\n"]}
    one, two, new = (f"```sh\n{text}\n```\n" for text in ("one\nmore", "two <a>", "one\nchanged"))
    script = (
        'import { stamp } from "./document.mjs"; const [seen, texts, rules] = JSON.parse(process.argv[1]);'
        "console.log(JSON.stringify([...texts.map((text) => stamp(text, seen, 1)), stamp(texts[0], seen, 2), stamp(texts[0], undefined, 1)]));"
    )
    given = json.dumps([seen, [one + two, one + new, new, two + "text"]])
    done = subprocess.run(
        ["node", "--input-type=module", "-e", script, given], check=True, cwd=SITE, capture_output=True, text=True
    )
    whole, part, none, alone, old, never = json.loads(done.stdout)
    begin = "<p>On 2026-12-27, with rules version 1 and runtime 602 of the chain, "
    assert whole == alone == begin + "all commands of this page worked.</p>"
    assert (
        part
        == begin
        + "these blocks of commands worked: the one that begins with <code>one</code>. The others were not run.</p>"
    )
    assert none == never == ""
    assert old.endswith("The rules are at version 2 now, so check them again.</p>")


@NODE
def test_one_text_is_enough_to_build_an_entry():
    """DOC-10: llms.txt has every command of the way, the source of the sample, and every claim with every gap."""
    text = (SITE / "dist/llms.txt").read_text()
    for name in ("docs/mine/build-a-codec.md", "docs/mine/test-locally.md", "docs/mine/submit.md"):
        blocks = re.findall(r"^```sh\n(.*?)^```", (ROOT / name).read_text(), re.MULTILINE | re.DOTALL)
        assert blocks
        assert not [block for block in blocks if block not in text], name
    for name in ("template/src/lib.rs", "guest/src/lib.rs"):
        assert (ROOT / "codecs" / name).read_text() in text
    claims = tomllib.loads((ROOT / "claims.toml").read_text())["claim"]
    assert not [entry["claim"] for entry in claims if entry["claim"] not in text]
    assert "](../" not in text, "a link that leads nowhere outside the repository"


def test_btcli_knows_every_command_of_the_pages():
    """Nothing runs: only the parser of the pinned btcli reads the words. `(required)` in a help text is btcli's own."""
    root, wrong, read = typer.main.get_command(btcli.app), [], 0
    for page, text in pages().items():
        for line in re.findall(r"btcli ([^\n`]+)", text):
            command, words = root, shlex.split(line, comments=True)
            context = typer.Context(root, info_name="btcli")
            while isinstance(command, TyperGroup) and words and (found := command.get_command(context, words[0])):
                command, words = found, words[1:]
                context = typer.Context(command, parent=context)
            try:
                given, left, _ = command.make_parser(context).parse_args(list(words))
            except typer.TyperException as error:
                wrong.append((page, line, str(error)))
                continue
            asked = [p.name for p in command.params if p.required or "(required)" in (getattr(p, "help", "") or "")]
            missing = [name for name in asked if given.get(name) is None]
            if left or missing or isinstance(command, TyperGroup):
                wrong.append((page, line, left, missing))
            read += 1
    assert not wrong, wrong
    assert read > 10
