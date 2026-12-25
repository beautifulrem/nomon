import pytest

from vectors.make import CASES, HERE, lines


@pytest.mark.parametrize("fn", CASES)
def test_the_rules_still_give_the_published_answers(fn):
    assert (HERE / f"{fn}.jsonl").read_bytes().splitlines() == lines(fn), "run vectors/make.py and explain the change"


def test_no_file_is_left_over():
    assert {p.stem for p in HERE.glob("*.jsonl")} == set(CASES)


def test_every_code_that_these_rules_give_has_a_vector():
    text = "".join(p.read_text() for p in HERE.glob("*.jsonl"))
    codes = [
        "C_FORMAT",
        "C_VERSION",
        "B_MANIFEST",
        "B_LICENCE",
        "T_EARLY",
        "T_PROJECT",
        "T_TERMS",
        "T_SIZE",
        "T_FORMAT",
        "P_FORMAT",
        "P_DOMAIN",
        "P_SHARES",
    ]
    assert [code for code in codes if f'"{code}"' not in text] == []
