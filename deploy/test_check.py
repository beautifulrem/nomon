"""deploy/check.sh refuses a broken branch and says why (REL-01)."""

import os
import subprocess

import pytest

# {what is wrong: (the check that must see it, a file, what is added to its end, part of the message)}
BROKEN = {
    "failing test": ("pytest", "tests/test_spec.py", "\n\ndef test_broken():\n    assert PPM == 1\n", "test_broken"),
    "float in a rule": ("pytest", "spec/rewards.py", "\n\nHALF = 0.5\n", "'rewards': ['0.5']"),
    "constant in a rule": ("pytest", "spec/rewards.py", "\n\nLIMIT = 24\n", "'rewards.LIMIT': [24]"),
    "lint": ("ruff", "spec/rewards.py", "\n\nimport os\n", "F401"),
    "format": ("format", "spec/rewards.py", "\n\nLIMIT = ( 1 )\n", "File would be reformatted"),
    "wrong type": ("types", "spec/rewards.py", '\n\nLIMIT: int = "1"\n', "invalid-assignment"),
    # Put together here, because the check of this repository would refuse the whole word as well.
    "secret": ("secrets", "README.md", "\ngh" + "p_J8kLq2ZxR7vWn4TbYc6MdPf9HsGa3EuXo5Ki\n", "github-pat"),
    "package with a known hole": (
        "dependencies",
        "uv.lock",
        '\n[[package]]\nname = "jinja2"\nversion = "2.4.1"\nsource = { registry = "https://pypi.org/simple" }\n',
        "https://osv.dev/",
    ),
    "package with an unwanted licence": (
        "dependencies",
        "uv.lock",
        '\n[[package]]\nname = "unidecode"\nversion = "1.3.8"\nsource = { registry = "https://pypi.org/simple" }\n',
        "LICENSE VIOLATION",
    ),
    "action that is not pinned": (
        "workflows",
        ".github/workflows/ci.yml",
        "\n  more:\n    runs-on: ubuntu-24.04\n    steps:\n      - uses: actions/checkout@v7\n",
        "unpinned-uses",
    ),
    "file that no check reads": ("files", "spec/rewards.bak", "", "no check knows this kind of file"),
}


@pytest.mark.parametrize(("check", "file", "added", "message"), BROKEN.values(), ids=BROKEN)
def test_a_broken_branch_is_refused(copy, git, check, file, added, message):
    with (copy / file).open("a") as page:
        page.write(added)
    git("add", "--all")
    git("commit", "--quiet", "--message", "feat: break something")
    done = subprocess.run(["deploy/check.sh", check], check=False, cwd=copy, capture_output=True, text=True)
    assert done.returncode == 1, done.stdout + done.stderr
    assert message in done.stdout
    assert done.stdout.endswith(f"Refused by: {check}\n")


@pytest.mark.parametrize(
    ("answers_from", "ends_with", "code", "calls"),
    [(2, 127, 0, 2), (3, 129, 0, 3), (4, 127, 1, 3), (4, 129, 1, 3), (2, 1, 1, 1)],
)
def test_a_scanner_that_ends_with_an_error_is_asked_three_times(copy, tmp_path, answers_from, ends_with, code, calls):
    """The scanner ends with 129 when osv.dev does not answer and with 127 for another error. Only 1 is a finding."""
    scanner = tmp_path / "bin" / "osv-scanner"
    scanner.parent.mkdir()
    ends = '[ "$(wc -l <"$CALLS")" -ge "$ANSWERS_FROM" ] || exit "$ENDS_WITH"'
    scanner.write_text(f'#!/bin/sh\necho call >>"$CALLS"\n{ends}\n')
    scanner.chmod(0o755)
    settings = {
        **os.environ,
        "NOMON_PINNED": "1",  # or the script would put the real scanner first
        "PATH": f"{scanner.parent}{os.pathsep}{os.environ['PATH']}",
        "CALLS": str(tmp_path / "calls"),
        "ANSWERS_FROM": str(answers_from),
        "ENDS_WITH": str(ends_with),
    }
    done = subprocess.run(["deploy/check.sh", "dependencies"], check=False, cwd=copy, env=settings)
    assert done.returncode == code
    assert len((tmp_path / "calls").read_text().splitlines()) == calls
