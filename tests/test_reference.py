"""The generated reference has everything that the code has, and nothing else (DOC-02, DOC-12)."""

import json
import re
import shutil
import tomllib

import pytest

from deploy import reference
from deploy.reference import ROOT
from nomon.cli import parser_of
from nomon.metrics import METRICS
from spec.codes import CODES
from spec.formats import FILES, PATTERNS, RANGES

RULES = tomllib.loads((ROOT / "rules.toml").read_text())
NETWORKS = tomllib.loads((ROOT / "networks.toml").read_text())


def page(name: str) -> str:
    return (ROOT / "docs/reference" / f"{name}.md").read_text()


def first_cells(text: str) -> list[str]:
    return re.findall(r"^\| `([^`]+)` \|", text, re.MULTILINE)


def test_every_parameter_and_list_has_one_entry():
    assert first_cells(page("parameters")) == [*RULES["param"], *RULES["list"]]


def test_a_value_of_one_network_stands_beside_the_common_one():
    assert reference.by_network({"value": 30, "testnet": 3}) == "30 (3 on testnet)"
    assert reference.by_network({"value": 1_000}) == "1,000"


def test_every_reason_code_has_one_entry_with_what_to_do():
    assert list(reference.FIXES) == list(CODES)
    assert first_cells(page("errors")) == list(CODES)


def test_every_command_and_option_has_one_entry():
    text = page("cli")
    (chosen,) = [action for action in parser_of(NETWORKS)._actions if action.dest == "command"]
    assert re.findall(r"^## nomon (\w+)$", text, re.MULTILINE) == list(chosen.choices)  # ty: ignore[invalid-argument-type]
    for name, parser in chosen.choices.items():  # ty: ignore[missing-attribute]
        part = text.split(f"## nomon {name}\n")[1].split("\n## ")[0]
        shown = {word for cell in first_cells(part) for word in cell.split(", ")}
        wanted = {
            word
            for action in parser._actions
            if action.dest != "help"
            for word in action.option_strings or [action.metavar or action.dest]
        }
        assert shown == wanted, name


def test_every_metric_has_one_entry():
    text = (ROOT / "docs/monitoring.md").read_text().split("<!-- begin metrics -->")[1].split("<!-- end metrics -->")[0]
    recorders = set(re.findall(r"nomon_\w+", (ROOT / "nomon/sources/watch.py").read_text()))
    assert len(recorders) == 3
    assert first_cells(text) == [*METRICS, *reference.RECORDERS]
    assert set(reference.RECORDERS) == recorders


def test_every_file_type_and_key_has_one_entry():
    text = page("schemas")
    assert re.findall(r"^## (\w[\w ]*)$", text, re.MULTILINE)[1:-1] == list(FILES)
    assert set(first_cells(text)) >= RANGES.keys() | PATTERNS.keys()
    for name, kind in FILES.items():
        inner = kind[0] if isinstance(kind, list) and len(kind) == 1 else kind
        if isinstance(inner, dict):
            part = text.split(f"## {name}\n")[1].split("\n## ")[0]
            assert first_cells(part) == list(inner), name


def test_data_in_a_script_cannot_end_it():
    """The same rule as inScript in website/document.mjs; tests/test_browser.py runs that one."""
    name = "</script><p>INJECTED</p><!--<script>"
    text = reference.calculator(RULES | {"domain": {name: {"weight_ppm": 1}}})
    data = text.split('id="numbers">')[1].removesuffix("</script>")
    assert "<" not in data and json.loads(data)["weights"] == {name: 1}


def test_every_group_names_parameters_of_the_rules():
    for names in reference.GROUPS.values():
        assert set(names.split()) <= RULES["param"].keys()


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("weights", '"burned"', '"miner"'),
        ("results", '"role":"start"', '"role":"entry"'),
        ("chain", '"returned":65535', '"returned":1'),
    ],
)
def test_the_page_of_the_trial_round_asks_whether_all_weight_was_burned(name, old, new, tmp_path, monkeypatch):
    """One place is enough: in the weights the row of the other mechanism still says that all was burned."""
    folder = tmp_path / "research/thin-line/round-1"
    shutil.copytree(ROOT / "research/thin-line/round-1", folder)
    monkeypatch.setattr(reference, "ROOT", tmp_path)
    assert "All weight was burned" in reference.trial()
    path = folder / f"{name}.json"
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))
    with pytest.raises(ValueError, match="all weight was burned"):
        reference.trial()
