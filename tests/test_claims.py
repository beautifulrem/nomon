"""Every claim of claims.toml has one proof, or says "not yet" with a day that has not passed (DOC-08).

`deploy/check.sh claims` runs the proofs, and `deploy/check.sh links` opens the addresses.
"""

import ast
import http.client
import json
import re
import sys
import tomllib
from datetime import date
from pathlib import Path

import pytest

from deploy import claims
from deploy.pages import PART
from tests.test_links import ROOT, SKIP, today

FILE = tomllib.loads((ROOT / "claims.toml").read_text())
CLAIMS = {claim["id"]: claim for claim in FILE["claim"]}
CRITERIA = {key: entry for key, entry in FILE["criteria"].items() if isinstance(entry, dict)}
PROOFS = {"command", "url", "receipt", "not_yet"}
KEYS = PROOFS | {
    "id",
    "claim",
    "criterion",
    "quotes",
    "link",
    "gap",
    "absent",
    "fails",
    "package",
    "see",
    "recorded",
    "contains",
}
# Pages whose numbers are claims.
PAGES = ["README.md", "docs/judges.md", "website/src/index.html"]
PAPER = sorted(page.relative_to(ROOT).as_posix() for page in (ROOT / "paper/text").glob("*.typ"))
# The paper names a number by its key and a table by its name, and so does a quote from it. The claim `constants` proves
# each constant of the rules ("p."). A day ("due.") is that of the claim whose id follows.
RESULT = re.compile(r'\bn\("(?!p\.|due\.)[^"]+"\)|\bdata\.(?:tables|plots)(?:\.at\("[^"]+"\)|\.\w+)')
NUMBERS = json.loads((ROOT / "paper/numbers.json").read_text())
# What the paper may type: names that hold a digit, sizes and keys. A formula may use 0, 1 and 2.
NAMED = r"SHA-256|x86-64|arm64|\b[AEX]\d{1,2}\b"
LAYOUT = r"\([\d.]+fr[^)]*\)|(?:size|height|gap): [\d.]+pt|numbers: \([\d, ]+\)|x: 14mm|depth: 1|counter\(heading\)\.update\(0\)"
CODE = r'#?n\("[^"]*"\)|data\.[\w.]+(?:at\("[^"]*"\))?|#(?:import|include) "[^"]*"|`[^`]*`|"A\.1"|@[\w-]+|<[\w-]+>'
# What looks like a number on a page and claims nothing: the clock of the home page.
NO_CLAIM = ["05:40"]
NUMBER = re.compile(r"(?<![\w.#/-])\d+(?:[.,]\d+)*")
# Where digits say nothing about us: generated parts, comments, blocks of code, targets of links, tags, addresses.
# A number between two backticks is read like any other, or `41%` would be a claim that nothing covers.
NO_TEXT = re.compile(rf"{PART.pattern}|<!--.*?-->|```.*?```|\]\([^)]*\)|</?[a-zA-Z][^>]*>|https?://\S+", re.DOTALL)


# A test that is marked to fail, or skipped whatever the machine, says that something is not done. A skip that begins
# with "not checked: " says something else, and deploy/check.sh does not let it pass. A skip under a condition depends
# on the machine or on the copy of the repository, and is not read here. The name is always `pytest.`: ruff refuses
# another one (PT013 in pyproject.toml).
def _compare_const(op: ast.cmpop, left: object, right: object) -> bool | None:
    if isinstance(op, ast.Eq):
        return left == right
    if isinstance(op, ast.NotEq):
        return left != right
    if isinstance(op, ast.Is):
        return left is right
    if isinstance(op, ast.IsNot):
        return left is not right
    if isinstance(left, int | float) and isinstance(right, int | float):
        if isinstance(op, ast.Lt):
            return left < right
        if isinstance(op, ast.LtE):
            return left <= right
        if isinstance(op, ast.Gt):
            return left > right
        if isinstance(op, ast.GtE):
            return left >= right
    return None


def _const_bool(node: ast.AST) -> bool | None:
    """Boolean value of an expression when every run reaches the same answer, or None when it depends on the machine."""
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, ast.Tuple | ast.List | ast.Set):
        return bool(node.elts)
    if isinstance(node, ast.Dict):
        return bool(node.keys)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return None if (inner := _const_bool(node.operand)) is None else not inner
    if isinstance(node, ast.BoolOp):
        parts = [_const_bool(value) for value in node.values]
        if isinstance(node.op, ast.Or):
            return True if any(p is True for p in parts) else False if all(p is False for p in parts) else None
        return False if any(p is False for p in parts) else True if all(p is True for p in parts) else None
    if isinstance(node, ast.Compare) and len(node.ops) == 1 and len(node.comparators) == 1:
        op, left, right = node.ops[0], node.left, node.comparators[0]
        if isinstance(left, ast.Constant) and isinstance(right, ast.Constant):
            return _compare_const(op, left.value, right.value)
    return None


def _mark_name(node: ast.AST) -> str | None:
    text = ast.unparse(node)
    return (
        text
        if text in {"pytest.skip", "pytest.xfail", "pytest.mark.skip", "pytest.mark.xfail", "pytest.mark.skipif"}
        else None
    )


def _is_not_checked(call: ast.Call) -> bool:
    reasons = [*call.args[:1], *(kw.value for kw in call.keywords if kw.arg == "reason")]
    return any(
        isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.startswith("not checked: ")
        for arg in reasons
    )


def _skipif_always_true(call: ast.Call) -> bool:
    conds = [*call.args, *(kw.value for kw in call.keywords if kw.arg == "condition")]
    if not conds:
        return True
    for cond in conds:
        if isinstance(cond, ast.Constant) and isinstance(cond.value, str):
            try:
                parsed = ast.parse(cond.value, mode="eval").body
            except SyntaxError:
                return True
            if _const_bool(parsed) is True:
                return True
        elif _const_bool(cond) is True:
            return True
    return False


def _has_mark(node: ast.AST) -> bool:
    called = {child.func for child in ast.walk(node) if isinstance(child, ast.Call)}
    for child in ast.walk(node):
        if (
            isinstance(child, ast.Attribute)
            and child not in called
            and _mark_name(child) in {"pytest.mark.skip", "pytest.mark.xfail"}
        ):
            return True
        if isinstance(child, ast.Call) and (kind := _mark_name(child.func)):
            if kind == "pytest.mark.skipif":
                if _skipif_always_true(child):
                    return True
            elif kind in {"pytest.skip", "pytest.mark.skip"}:
                if not _is_not_checked(child):
                    return True
            elif kind == "pytest.xfail":
                return True
            else:
                conds = [*child.args[:1], *(kw.value for kw in child.keywords if kw.arg == "condition")]
                if not (conds and _const_bool(conds[0]) is False):
                    return True
    return False


class Outside(ast.NodeTransformer):
    """A file without its functions: what is left marks the file or a class."""

    def visit_FunctionDef(self, node: ast.AST) -> None:
        return None

    visit_AsyncFunctionDef = visit_FunctionDef


def always(test: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.AST]:
    """What every run of a test reaches: its decorators and the calls that stand in its body under no condition."""
    reached: list[ast.AST] = [*test.decorator_list]
    lines = list(test.body)
    for line in lines:  # grows while it is read: a `with`, a `try` or a constant `if` hides no call
        if isinstance(line, ast.With | ast.AsyncWith | ast.Try):
            lines += [*line.body, *getattr(line, "finalbody", [])]
        elif isinstance(line, ast.If) and (branch := _const_bool(line.test)) is not None:
            lines += line.body if branch else line.orelse
        elif isinstance(line, ast.Expr):
            reached.append(line.value)
    return reached


def marked(root: Path) -> set[str]:
    """Every test under `root` that is marked so, and every file that is marked outside its tests."""
    found = set()
    for page in sorted(page for page in root.rglob("test_*.py") if not SKIP & set(page.parts)):
        tree, name = ast.parse(page.read_text()), page.relative_to(root)
        tests = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)]
        found |= {f"{name}::{test.name}" for test in tests if any(_has_mark(part) for part in always(test))}
        outside = Outside().visit(tree)
        found |= {str(name)} if outside is not None and _has_mark(outside) else set()
    return found


MARKED = marked(ROOT)


def wrong(claim: dict, today: date) -> list[str]:
    """What is wrong with the form of one claim."""
    waits, texts = "not_yet" in claim, {"claim", "gap"} | {"see", "command"} & claim.keys()
    needs_contains = bool({"receipt", "url", "recorded"} & claim.keys())
    contains = claim.get("contains")
    valid_contains = (
        isinstance(contains, list)
        and bool(contains)
        and all(isinstance(item, str) and bool(item.strip()) and "\n" not in item for item in contains)
    )
    found = {
        f"unknown keys: {sorted(claim.keys() - KEYS)}": claim.keys() - KEYS,
        "needs one of command, url, receipt and not_yet, and only one": len(PROOFS & claim.keys()) != 1,
        f"no criterion is called {claim.get('criterion')}": claim.get("criterion", "mechanism") not in CRITERIA,
        f"was due on {claim.get('not_yet')}: give it its proof, or a new day and the reason in gap": (
            waits and claim["not_yet"] < today
        ),
        "a claim that waits names the package that closes it": (
            waits and not re.fullmatch(r"WP-\d\d", claim.get("package", ""))
        ),
        "package, absent and fails belong only to a claim that waits": (
            not waits and bool({"package", "absent", "fails"} & claim.keys())
        ),
        "url must begin with https://": not claim.get("url", "https://").startswith("https://"),
        "needs non-empty contains for receipt, url or recorded": needs_contains and not valid_contains,
        "contains belongs only to receipt, url or recorded": "contains" in claim and not needs_contains,
    }
    if {"see", "command"} <= claim.keys() or "recorded" in claim:
        kept = ROOT / claim.get("recorded", "nothing")
        header = f"$ {claim.get('command')}\n"
        body = kept.read_text().removeprefix(header) if kept.is_file() and kept.read_text().startswith(header) else ""
        found["a step keeps what its command printed: uv run deploy/claims.py --record"] = bool(
            not body.strip() or (valid_contains and claims.missing_content(body, contains))
        )
    if "receipt" in claim:
        path = ROOT / claim["receipt"]
        body = path.read_text() if path.is_file() else ""
        found["receipt does not hold its asserted text"] = bool(
            not body.strip() or (valid_contains and claims.missing_content(body, contains))
        )
    found |= {
        f"{key} must be one line of text without a bar": not re.fullmatch(r"[^|\n]*[^|\s][^|\n]*", claim.get(key, ""))
        for key in texts
    }
    found |= {
        f"{path} exists now: give the claim its proof, or say what is missing": (ROOT / path).exists()
        for path in claim.get("absent", [])
    }
    found |= {
        f"{test} is not marked to fail any more: give the claim its proof, or say what is missing": test not in MARKED
        for test in claim.get("fails", [])
    }
    found |= {
        f"{path} is not in this repository": not path.startswith("https://") and not (ROOT / path).exists()
        for path in [claim.get("receipt", "LICENSE"), claim.get("link", "LICENSE")]
    }
    return [message for message, bad in found.items() if bad]


def test_every_claim_is_well_formed():
    assert len(CLAIMS) == len(FILE["claim"]), "two claims have the same id"
    assert {claim["id"]: wrong(claim, today()) for claim in CLAIMS.values() if wrong(claim, today())} == {}
    assert [entry["points"] for entry in CRITERIA.values()] == [30, 25, 15, 10, 10, 10]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"url": "https://example.org"}, "needs one of command, url, receipt and not_yet, and only one"),
        ({"command": None}, "needs one of command, url, receipt and not_yet, and only one"),
        ({"gap": " "}, "gap must be one line of text without a bar"),
        ({"claim": "a | b"}, "claim must be one line of text without a bar"),
        ({"criterion": "beauty"}, "no criterion is called beauty"),
        ({"proves": "much"}, "unknown keys: ['proves']"),
        ({"link": "spec/gone.py"}, "spec/gone.py is not in this repository"),
        ({"absent": ["spec"]}, "spec exists now: give the claim its proof, or say what is missing"),
        (
            {"fails": ["tests/test_spec.py::test_wealth_is_a_fair_game"]},
            "tests/test_spec.py::test_wealth_is_a_fair_game is",
        ),
        ({"command": None, "not_yet": date(2026, 12, 24)}, "was due on 2026-12-24: give it its proof"),
        ({"see": "It says ok."}, "a step keeps what its command printed"),
        ({"see": "It says ok.", "recorded": "LICENSE"}, "a step keeps what its command printed"),
        ({"command": None, "not_yet": date(2026, 12, 26), "recorded": "LICENSE"}, "a step keeps what its command"),
        ({"command": None, "not_yet": date(2026, 12, 26)}, "a claim that waits names the package that closes it"),
    ],
)
def test_a_wrong_claim_is_found(change, reason):
    claim = {key: value for key, value in (CLAIMS["seal"] | change).items() if value is not None}
    assert wrong(CLAIMS["seal"], date(2026, 12, 25)) == []
    assert [found for found in wrong(claim, date(2026, 12, 25)) if found.startswith(reason)] != []


@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("verify", "nomon/cli.py"),  # comes with `nomon submit`
        ("cheaters", "runner/src/main.rs"),  # comes with the runner before any season has run
        ("engine", "nomon/round.py"),  # comes after the first update has gone the whole way
    ],
)
def test_a_claim_does_not_wait_for_a_file_that_something_else_brings(tmp_path, monkeypatch, name, path):
    (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / path).touch()
    (tmp_path / "LICENSE").touch()
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    assert wrong(CLAIMS[name], date(2026, 12, 25)) == []


def test_every_test_that_is_marked_to_fail_belongs_to_a_claim():
    """The list of what is not done is compared with the code here: what the tests call not done is on it."""
    named = {test for claim in CLAIMS.values() for test in claim.get("fails", [])}
    assert sorted(MARKED - named) == [], "name it under `fails` in the claim of claims.toml that waits for it"


def test_a_test_that_is_marked_to_fail_is_found(tmp_path):
    def write(name: str, text: str) -> None:  # written with P, or this test would be found itself
        (tmp_path / name).write_text(text.replace("P.", "pytest."))

    (tmp_path / "deep").mkdir()
    write(
        "deep/test_a.py",
        "import pytest\n\n\n"
        "@P.mark.xfail(strict=True, reason='later')\ndef test_one():\n    assert False\n\n\n"
        "@P.mark.skip\ndef test_two():\n    pass\n\n\n"
        "def test_three():\n    P.skip('too slow')\n\n\n"
        "class TestMore:\n    def test_four(self):\n        P.xfail('later')\n\n\n"
        "@P.mark.skipif(True, reason='unconditional constant skip')\ndef test_five():\n    pass\n\n\n"
        "def test_six():\n    P.skip('not checked: no network')\n\n\n"
        "def test_seven(tmp_path):\n    if not tmp_path.exists():\n        P.skip('no such folder in this copy')\n\n\n"
        # Every run reaches what stands in a `with`, a `try` or a constant-true `if`, not a machine check.
        "def test_ten(tmp_path):\n    with open(tmp_path / 'x', 'w'):\n        P.skip('later')\n\n\n"
        "def test_eleven():\n    try:\n        P.xfail('later')\n    finally:\n        pass\n\n\n"
        "def test_twelve():\n    try:\n        open('x')\n    except OSError:\n        P.skip('no such file here')\n\n\n"
        "@P.mark.skipif(not Path('/nonexistent').exists(), reason='machine check')\n"
        "def test_thirteen():\n    pass\n\n\n"
        "@P.mark.skipif('1 == 1', reason='string constant skip')\ndef test_fourteen():\n    pass\n\n\n"
        "def test_fifteen():\n    if True:\n        P.skip('hidden unconditional skip')\n\n\n"
        "@P.mark.skipif(False, reason='disabled')\ndef test_sixteen():\n    pass\n\n\n"
        "def test_seventeen():\n    P.xfail('')\n\n\n"
        "def test_eighteen():\n    if object() is object():\n        P.skip('not constant')\n",
    )
    write("test_b.py", "import pytest\n\npytestmark = P.mark.skipif(True, reason='not ready')\n")
    # A mark on the file or on a class stops more than the one test that has its own.
    write("test_c.py", "import pytest\n\npytestmark = P.mark.skip\n\n\n@P.mark.xfail\ndef test_eight():\n    pass\n")
    write("test_d.py", "import pytest\n\n\n@P.mark.skip\nclass TestAll:\n    def test_nine(self):\n        P.xfail()\n")
    assert marked(tmp_path) == {
        "deep/test_a.py::test_one",
        "deep/test_a.py::test_two",
        "deep/test_a.py::test_three",
        "deep/test_a.py::test_four",
        "deep/test_a.py::test_five",
        "deep/test_a.py::test_ten",
        "deep/test_a.py::test_eleven",
        "deep/test_a.py::test_fourteen",
        "deep/test_a.py::test_fifteen",
        "deep/test_a.py::test_seventeen",
        "test_b.py",
        "test_c.py",
        "test_c.py::test_eight",
        "test_d.py",
        "test_d.py::test_nine",
    }


def test_a_proof_holds_is_broken_or_was_not_checked(monkeypatch, capsys):
    def code(number: int) -> dict:
        return {"command": f"{sys.executable} -c 'print(1 + 1); raise SystemExit({number})'"}

    assert [claims.verdict(code(number)) for number in (0, 1, 75)] == [
        ("ok", ""),
        ("BROKEN", "2"),
        ("not checked", "2"),
    ]
    assert claims.verdict({"receipt": "LICENSE"}) == ("ok", "")
    assert (
        claims.verdict({"receipt": "spec"}) == claims.verdict({"receipt": "gone"}) == ("BROKEN", "the file is missing")
    )
    monkeypatch.setattr(claims, "fetch_text", lambda url: (200, "Example Domain"))
    assert claims.verdict({"not_yet": date(2027, 1, 1)}) == ("waits", "")
    assert claims.verdict({"url": "https://example.org"}) == ("ok", "")
    monkeypatch.setattr(claims, "BOUND_SECONDS", 0.1)
    assert claims.verdict({"command": "sleep 5"}) == ("BROKEN", "no end after 0.1 seconds")

    monkeypatch.undo()
    monkeypatch.setattr(claims, "fetch_text", lambda url: (200, "Example Domain"))

    # What was not checked is no pass, and one broken proof decides.
    assert claims.run({"a": code(0), "b": {"url": "https://example.org"}, "c": {"not_yet": date(2027, 1, 1)}}) == 0
    assert claims.run({"a": code(0), "b": code(75)}) == 75
    assert claims.run({"a": code(75), "b": code(1), "c": code(0)}) == 1
    assert capsys.readouterr().out.endswith(
        f"not checked a: {code(75)['command']}\n2\nBROKEN      b: {code(1)['command']}\n2\nok          c: {code(0)['command']}\n"
    )


@pytest.mark.parametrize(
    ("code", "said"),
    [(1, "sum: the proof does not hold, so nothing is kept\n3\n"), (75, "sum: not checked, so nothing is kept\n3\n")],
)
def test_a_step_keeps_what_its_command_printed(tmp_path, monkeypatch, capsys, code, said):
    monkeypatch.setattr(claims, "ROOT", tmp_path)
    step = {"id": "sum", "command": f"{sys.executable} -c 'print(1 + 1)'", "recorded": "kept.txt"}
    claims.record(step)
    assert (tmp_path / "kept.txt").read_text() == f"$ {step['command']}\n2\n"
    # A proof that does not hold, or was not checked, leaves the copy as it was and ends with its own exit code.
    with pytest.raises(SystemExit) as end:
        claims.record(step | {"command": f"{sys.executable} -c 'print(3); raise SystemExit({code})'"})
    assert (end.value.code, capsys.readouterr().err) == (code, said)
    assert (tmp_path / "kept.txt").read_text() == f"$ {step['command']}\n2\n"


def test_receipt_recorded_and_url_contents_are_checked(tmp_path, monkeypatch):
    """Truncated recordings, unsupported receipts and pages lacking expected text fail."""
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    monkeypatch.setattr(claims, "ROOT", tmp_path)
    (tmp_path / "LICENSE").write_text("Apache License\nVersion 2.0, January 2004\n")
    (tmp_path / "spec").mkdir()

    # 1. Truncating a recorded proof output to its command header fails both form check and verdict.
    cmd = f"{sys.executable} -c 'print(42)'"
    (tmp_path / "kept.txt").write_text(f"$ {cmd}\n")
    step = {
        "id": "step",
        "claim": "Prints 42.",
        "gap": "None.",
        "see": "42.",
        "command": cmd,
        "recorded": "kept.txt",
        "contains": ["42"],
    }
    assert wrong(step, date(2026, 12, 25)) != []
    assert claims.verdict(step)[0] == "BROKEN"
    (tmp_path / "kept.txt").write_text(f"$ {cmd}\n42\n")
    assert wrong(step, date(2026, 12, 25)) == []
    assert claims.verdict(step) == ("ok", "")

    # 2. A receipt file without its asserted text fails both form check and verdict.
    (tmp_path / "note.txt").write_text("Something unrelated\n")
    rec = {"id": "rec", "claim": "Apache 2.0.", "gap": "None.", "receipt": "note.txt", "contains": ["Apache License"]}
    assert wrong(rec, date(2026, 12, 25)) != []
    assert claims.verdict(rec)[0] == "BROKEN"
    (tmp_path / "note.txt").write_text("Apache License 2.0\n")
    assert wrong(rec, date(2026, 12, 25)) == []
    assert claims.verdict(rec) == ("ok", "")

    # 3. URL proofs validate content when reachable and report not checked offline.
    monkeypatch.setattr(claims, "fetch_text", lambda url: (200, "Basic $34 Professional $291 Robust delta updates"))
    url_claim = {
        "id": "web",
        "claim": "Mender lists plans.",
        "gap": "No buyer.",
        "url": "https://example.org/plans",
        "contains": ["Professional", "Robust delta updates"],
    }
    assert wrong(url_claim, date(2026, 12, 25)) == []
    assert claims.verdict(url_claim) == ("ok", "")
    assert claims.verdict(url_claim | {"contains": [" Purchase receipt "]})[0] == "BROKEN"
    monkeypatch.setattr(claims, "fetch_text", lambda url: (404, "Not Found"))
    assert claims.verdict(url_claim)[0] == "BROKEN"
    monkeypatch.setattr(claims, "fetch_text", lambda url: (None, "no route to host"))
    assert claims.verdict(url_claim)[0] == "not checked"
    monkeypatch.undo()

    def truncated(*_, **__):
        raise http.client.IncompleteRead(b"part", 100)

    monkeypatch.setattr(claims.urllib.request, "urlopen", truncated)
    assert claims.verdict(url_claim)[0] == "not checked"


def test_every_quote_stands_on_its_page():
    missing = [
        f"{name}: {page} does not say: {quote}"
        for name, claim in CLAIMS.items()
        for page, quotes in claim.get("quotes", {}).items()
        for quote in quotes
        if page not in PAGES + PAPER or quote not in (ROOT / page).read_text()
    ]
    assert not missing


def test_no_proof_is_an_address_that_is_never_opened():
    """`deploy/check.sh links` leaves out what lychee.toml excludes, so such an address would prove nothing."""
    kept = tomllib.loads((ROOT / "lychee.toml").read_text())["exclude"]
    unopened = [name for name, claim in CLAIMS.items() if any(re.search(dead, claim.get("url", "")) for dead in kept)]
    assert unopened == [], "open the address again, or let the claim say not yet"


def uncovered(text: str, quotes: list[str], number: re.Pattern = NUMBER) -> list[str]:
    """Numbers in the text of a page that stand in none of the quotes."""
    spans = [found.span() for quote in [*quotes, *NO_CLAIM] for found in re.finditer(re.escape(quote), text)]
    spans += [found.span() for found in NO_TEXT.finditer(text)]
    return [
        found[0]
        for found in number.finditer(text)
        if not any(start <= found.start() and found.end() <= end for start, end in spans)
    ]


def typed(text: str) -> list[str]:
    """Digits that somebody wrote into the text instead of a key of numbers.json."""
    text = re.sub(f"{CODE}|{LAYOUT}|{NAMED}", "", text)
    formulas = "".join(re.findall(r"\$[^$]*\$", text))
    return re.findall(r"\d+", re.sub(r"\$[^$]*\$", "", text)) + re.findall(r"\b(?:[3-9]|\d{2,})\b", formulas)


def without_claim(page: str, text: str) -> list[str]:
    """Numbers on a page that belong to no claim. In the paper a digit that somebody typed belongs to none either."""
    quotes = [quote for claim in CLAIMS.values() for quote in claim.get("quotes", {}).get(page, [])]
    return uncovered(text, quotes, RESULT) + typed(text) if page in PAPER else uncovered(text, quotes)


@pytest.mark.parametrize("page", PAGES + PAPER)
def test_every_number_on_a_page_belongs_to_a_claim(page):
    text = (ROOT / page).read_text()
    assert without_claim(page, text) == []
    assert without_claim(page, f"{text}\n999 validators have paid.") == ["999"]


def without_source(claim: dict) -> list[str]:
    """Numbers in the sentence of a proven claim that stand neither on a page that it quotes nor in its receipt."""
    quotes = [quote for page in claim.get("quotes", {}).values() for quote in page]
    shown = [NUMBERS["values"][key] for quote in quotes for key in re.findall(r'\bn\("([^"]+)"\)', quote)]
    tables = [
        NUMBERS["tables"][name] for quote in quotes for name in re.findall(r'data\.tables\.(?:at\(")?([\w.]+)', quote)
    ]
    known = NUMBER.findall(" ".join([*quotes, *shown, *claim.get("contains", []), json.dumps(tables)]))
    return [number for number in NUMBER.findall(claim["claim"]) if number not in known]


def test_every_number_of_a_proven_claim_stands_in_its_source():
    proven = {name: claim for name, claim in CLAIMS.items() if "not_yet" not in claim}
    assert {name: left for name, claim in proven.items() if (left := without_source(claim))} == {}
    changed = CLAIMS["proofs"]["claim"].replace("5%", "2%")
    assert changed != CLAIMS["proofs"]["claim"] and without_source(CLAIMS["proofs"] | {"claim": changed}) == ["2"]


def test_a_number_without_a_claim_is_found():
    text = (
        "Patches are 41% smaller on 3,000 files. See `rules.toml`, [the 2 rules](docs/rule-7.md), x86-64, "
        'SmolLM2-135M and <b class="n4">twice</b> as fast as 1.5 others.\n<!-- begin state -->9 keys<!-- end state -->'
        "\nA patch stays < 100 MB and saves > 20%. It saves `35%` more.\n"
        '<!-- revision 2026 --> <B WIDTH="7">bold</B>\n```sh\nhead -c 64 file\n```\n'
    )
    assert uncovered(text, ["41% smaller"]) == ["3,000", "2", "1.5", "100", "20", "35"]


def test_a_result_of_the_paper_without_a_claim_is_found():
    text = 'It needed #n("start.patch") less on #n("start.pairs") pairs, by #n("due.rounds"), #n("p.bets"), data.tables.at("false"), #power-plot(data.plots.power, 1)'
    left = ['n("start.pairs")', 'data.tables.at("false")', "data.plots.power"]
    assert uncovered(text, ['needed #n("start.patch") less'], RESULT) == left


def test_the_main_numbers_come_from_their_claims():
    for row in FILE["number"]:
        assert row["claimed"] in CLAIMS[row["claim"]]["claim"], row["what"]
        late = [key for key in ("measured", "recomputed") if isinstance(row[key], date) and row[key] < today()]
        assert not late, f"{row['what']}: {late} was due. Give it its value, or a new day"
