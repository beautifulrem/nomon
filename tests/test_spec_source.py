"""The rules in spec/ are exact, and every constant that could change stands in rules.toml (SPEC-01, SPEC-02).

These tests read the syntax tree, so they see neither comments nor a number inside a text, such as the limit in a regular
expression.
"""

import ast
import re
from collections import defaultdict

import pytest

from spec.params import load
from tests.test_links import ROOT, SKIP

SPEC = {page.stem: ast.parse(page.read_text()) for page in sorted((ROOT / "spec").glob("*.py"))}

# All that the rules may import. Nothing here reads a clock, draws at random or rounds.
IMPORTS = {
    "collections",
    "dataclasses",
    "fractions",
    "hashlib",
    "itertools",
    "json",
    "pathlib",
    "re",
    "tomllib",
    "typing",
}
# Built-in functions that can round, or that answer differently in every run.
NOT_EXACT = {"complex", "float", "hash", "id", "pow"}

# Every number in spec/ but 0, 1 and positions such as the 2 in `match[2]`, by the function or name that it belongs to.
# Only a fact that no vote about the rules could change may stand here. Everything else belongs in rules.toml.
FACTS = {
    "entries.DRAND_START, DRAND_SECONDS": ([3, 1_692_803_367], "the public clock of the drand network quicknet"),
    "formats.ADDRESS_BYTES": ([300], "format: longest base address of a bundle"),
    "formats.FILES": ([2, 3], "format: weights of two mechanisms, stake read at three blocks"),
    "formats.MAX_INTEGER": ([2, 53], "the largest integer that every JSON reader keeps exactly"),
    "formats.PATH_BYTES": ([1024], "format: longest path in a tree"),
    "formats._check_meaning": ([2], "format: a job that packs or unpacks reads two files"),
    "formats.read_text": ([2], "format: length of the n1 before every text"),
    "formats.tree_head": ([80], "length of a path in a message"),
    "params.PPM": ([1_000_000], "unit: parts per million"),
    "records.ONE": ([64], "unit: wealth counts in steps of 2**-64"),
    "rewards.credit": ([2, 60], "a series for savings up to one half; what comes after 59 terms is below 2**-60"),
    "rewards.live": ([1_000_000_000], "unit: parts per billion"),
    "rewards.shares": ([1_000_000_000], "unit: parts per billion"),
    "steering.snapshot_blocks": ([2, 3], "format: stake is read at three blocks"),
    "tasks.DAY": ([86_400], "unit: seconds in a day"),
    "tasks.sample_offset": ([4, 16], "a piece starts between two numbers of 4 bytes; a hash is written in base 16"),
}


def inexact(tree: ast.AST) -> list[str]:
    """What could give another machine, or the next run, another result."""
    found = []
    for node in ast.walk(tree):
        match node:
            case ast.Constant(value=float() | complex()):
                bad = True
            case ast.BinOp(op=ast.Div()) | ast.AugAssign(op=ast.Div()):
                bad = True
            case ast.BinOp(op=ast.Pow(), right=power) | ast.AugAssign(op=ast.Pow(), value=power):
                bad = not isinstance(power, ast.Constant)  # a negative one gives a float
            case ast.Name(id=name):
                bad = name in NOT_EXACT
            case ast.Import(names=names):
                bad = any(alias.name not in IMPORTS for alias in names)
            case ast.ImportFrom(module=module, level=level):
                bad = module not in IMPORTS if level == 0 else level > 1
            case _:
                bad = False
        if bad:
            found.append(ast.unparse(node))
    return found


def numbers(tree: ast.Module) -> dict[str, list[int]]:
    """{function, class or name: the integers in it}, without 0, 1 and positions."""
    found = defaultdict(set)
    for part in tree.body:
        name = getattr(part, "name", None) or re.split(" = |: ", ast.unparse(part))[0].strip("()")
        positions = {id(node.slice) for node in ast.walk(part) if isinstance(node, ast.Subscript)}
        for node in ast.walk(part):
            if isinstance(node, ast.Constant) and type(node.value) is int and id(node) not in positions:
                found[name].add(node.value)
    return {name: sorted(values - {0, 1}) for name, values in found.items() if values - {0, 1}}


def set_by_hand(tree: ast.AST) -> list[str]:
    """Constants of rules.toml that get a number here: as a variable, field, key, argument or default."""
    names = "|".join(load("mainnet"))
    sign = r"(?::[\w\[\], |.]+=| ?=|:)"  # `x: int = 5`, `x = 5` or `f(x=5)`, `{"x": 5}`
    return re.findall(rf"\b(?:{names})\b['\"\]]*{sign} ?[-(\[]*\d", ast.unparse(tree), re.IGNORECASE)


def test_the_rules_are_exact():
    assert {name: found for name, tree in SPEC.items() if (found := inexact(tree))} == {}


def test_every_number_in_the_rules_is_a_known_fact():
    found = {f"{name}.{place}": values for name, tree in SPEC.items() for place, values in numbers(tree).items()}
    found.pop("records.Evidence", None)  # the known exception, below
    assert found == {place: values for place, (values, _) in FACTS.items()}, "move it to rules.toml, or explain it here"


@pytest.mark.xfail(strict=True, reason="the bets stand in records.py until experiment X15 has chosen them")
def test_the_bets_stand_in_rules_toml():
    assert "Evidence" not in numbers(SPEC["records"])


def test_no_other_code_sets_a_constant_of_the_rules():
    apart = SKIP | {"research", "tests", "vectors", "website"}
    pages = [page for page in ROOT.rglob("*.py") if not apart & set(page.relative_to(ROOT).parts)]
    assert {page: found for page in pages if (found := set_by_hand(ast.parse(page.read_text())))} == {}


@pytest.mark.parametrize(
    "line",
    [
        "0.5",
        "2j",
        "a / 2",
        "a /= 2",
        "10 ** (-a)",
        "a **= b",
        "float",
        "pow",
        "hash",
        "import math",
        "import json, random",
        "import os.path",
        "from time import time",
        "from .. import secrets",
    ],
)
def test_inexact_code_is_found(line):
    code = f"if a:\n    # 1.0\n    'a / 2'\n    a // 2\n    a ** 2\n    from .params import PPM\n    {line}"
    assert inexact(ast.parse(code)) == [line]


def test_every_number_is_found():
    code = "A = 24\nB: list = [0, -5]\ndef f(a, b=7):\n    return a[2] + a[:3] + True + 1 + int('9')\nC = 'a{1,8}', A"
    assert numbers(ast.parse(code)) == {"A": [24], "B": [5], "f": [3, 7]}


@pytest.mark.parametrize(
    "line",
    [
        "TASKS_PER_ROUND = 24",
        "p['tasks_per_round'] = 24",
        "self.tasks_per_round: int = 24",
        "f(tasks_per_round=24)",
        "p = {'tasks_per_round': 24}",
        "def f(tasks_per_round: int=24):\n    pass",
        "tasks_per_round = [24, 12]",
    ],
)
def test_a_constant_set_by_hand_is_found(line):
    assert len(set_by_hand(ast.parse(line))) == 1


def test_a_constant_that_is_only_read_is_no_finding():
    code = "tasks_per_round = p['tasks_per_round']\nif tasks_per_round == 24:\n    f(tasks_per_round, source_max=a[2])"
    assert set_by_hand(ast.parse(code)) == []
