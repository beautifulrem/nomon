"""The log of the steps that a person took."""

import json

import pytest

from deploy import steps


def test_a_step_that_comes_again_is_named(tmp_path):
    assert steps.add(tmp_path, "review-bundle", 3, 6, "read the source of one bundle", 100) == []
    assert steps.add(tmp_path, "restart-engine", 4, 1, "new release", 200) == []
    assert steps.add(tmp_path, "review-bundle", 5, 4, "read the source of one bundle", 300) == [3]
    first = json.loads((tmp_path / "steps.jsonl").read_text().splitlines()[0])
    assert first == {
        "at": 100,
        "minutes": 6,
        "round": 3,
        "step": "review-bundle",
        "text": "read the source of one bundle",
        "v": 1,
    }
    assert steps.summary(steps.read(tmp_path)) == (
        "restart-engine: 1 times, 1 minutes\nreview-bundle: 2 times, 10 minutes"
    )


@pytest.mark.parametrize(
    ("step", "text"),
    [
        ("Review", "a"),
        ("copy", "from 203.0.113.7"),
        ("copy", "from 2001:db8:0:1::7"),
        ("copy", "from /home/somebody"),
        ("copy", ""),
        ("copy", "two\nlines"),
    ],
)
def test_a_private_or_broken_line_is_refused(tmp_path, step, text):
    with pytest.raises(ValueError):
        steps.add(tmp_path, step, 1, 1, text, 100)
    assert steps.read(tmp_path) == []
    assert steps.summary([]) == "no step by hand so far"
