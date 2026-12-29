"""deploy/check.sh refuses a broken branch and says why (REL-01)."""

import os
import subprocess
import uuid
from pathlib import Path

import pytest

# {what is wrong: (the check that must see it, a file, what is added to its end, part of the message)}
BROKEN = {
    "failing test": ("pytest", "tests/test_spec.py", "\n\ndef test_broken():\n    assert PPM == 1\n", "test_broken"),
    "float in a rule": ("pytest", "spec/rewards.py", "\n\nHALF = 0.5\n", "'rewards': ['0.5']"),
    "constant in a rule": ("pytest", "spec/rewards.py", "\n\nLIMIT = 24\n", "'rewards.LIMIT': [24]"),
    "changed rules without version increase": ("pytest", "rules.toml", "\n# changed\n", "uv run rules/freeze.py"),
    "lint": ("ruff", "spec/rewards.py", "\n\nimport os\n", "F401"),
    # tests/test_claims.py finds a test that is marked to fail by the name `pytest.`, so no file may give it another.
    "another name for pytest": ("ruff", "tests/test_spec.py", "\n\nfrom pytest import mark\n", "PT013"),
    # A day has to pass at the same moment here and in CI, so no file may ask the clock of its machine for it.
    "day by the clock of this machine": (
        "ruff",
        "tests/test_spec.py",
        "\n\nimport datetime\n\nTODAY = datetime.date.today()\n",
        "DTZ011",
    ),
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
    "state of the subnet, typed by hand": ("pytest", "SECURITY.md", "\nNomon is subnet 772.\n", "the NetUID: 772"),
    "state of the subnet, typed into another page": (
        "pytest",
        "docs/formats.md",
        "\nIt is live, and 3 validators set weights.\n",
        "docs/formats.md: weights: set weights, a count: 3 validators, running: live",
    ),
    # No rule of wording finds this sentence. The digest of the page does: somebody has to read what is new.
    "state of the subnet, in words that no rule knows": (
        "pytest",
        "SECURITY.md",
        "\nThe validators have a permit.\n",
        '"SECURITY.md" = "',  # the line that the test prints for [read] in claims.toml
    ),
    "image that is built with sudo": ("containers", "deploy/Containerfile", "\nRUN sudo ls\n", "DL3004"),
    "claim whose proof is broken": (
        "claims",
        "claims.toml",
        '\n[[claim]]\nid = "broken"\nclaim = "One is two."\ncommand = "false"\ngap = "None."\n',
        "BROKEN      broken: false",
    ),
    "address that is dead": (
        "links",
        "README.md",
        "\n[gone](https://github.com/beautifulrem/nomon/blob/gone/no/such/page.md)\n",
        "[404] https://github.com/beautifulrem/nomon/blob/gone/no/such/page.md",
    ),
    "address over http that is dead, beside a live https one": (
        "links",
        "README.md",
        (
            "\n[live](https://github.com/beautifulrem/nomon) "
            "[gone](http://github.com/beautifulrem/nomon/blob/gone/no/such/http.md)\n"
        ),
        "[404] http://github.com/beautifulrem/nomon/blob/gone/no/such/http.md",
    ),
    # The README gives the address to clone from in a block of code, so an address there is opened as well.
    "address that is dead, in a block of code": (
        "links",
        "README.md",
        "\n```sh\ngit clone https://github.com/beautifulrem/nomon/blob/gone/no/such/code.md\n```\n",
        "[404] https://github.com/beautifulrem/nomon/blob/gone/no/such/code.md",
    ),
    # The build of the site turns a link to a file into an address of the public repository. Git does not keep dist/.
    # A file is looked for in this checkout, because on GitHub it stands only after the push.
    "address of a file that this checkout does not have, in a built page of the site": (
        "links",
        "website/dist/judges.html",
        '<a href="https://github.com/beautifulrem/nomon/blob/main/no/such/file.toml">gone</a>\n',
        "/no/such/file.toml",
    ),
}


# What fails among these fails among all tests as well. All of them, once for each case, would take hours.
FILES = "tests/test_spec.py tests/test_spec_source.py tests/test_rules.py tests/test_pages.py"
NAMES = "test_broken or test_spec_source or test_rules or by_hand or changed_since_it_was_read"
CATCHERS = {"PYTEST_ADDOPTS": f"{FILES} -k '{NAMES}'"}


@pytest.mark.parametrize(("check", "file", "added", "message"), BROKEN.values(), ids=BROKEN)
def test_a_broken_branch_is_refused(copy, git, check, file, added, message):
    (copy / file).parent.mkdir(parents=True, exist_ok=True)  # the public repository has no website/ for the built page
    with (copy / file).open("a") as page:
        page.write(added)
    git("add", "--all")
    git("commit", "--quiet", "--allow-empty", "--message", "feat: break something")
    env = os.environ | CATCHERS
    done = subprocess.run(["deploy/check.sh", check], check=False, cwd=copy, capture_output=True, text=True, env=env)
    if done.returncode == 75 and check == "links":
        pytest.skip("not checked: without a network no address is dead or alive")  # check.sh reads this and says so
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


def test_a_test_that_could_not_check_is_no_pass(copy):
    """A test that skips with "not checked: " ends its check with 75, also among the tests of the rules."""
    runner = Path(__file__).resolve().parent.parent / "runner" / "target" / "debug" / "nomon-runner"
    if (copy / "runner").is_dir() and runner.is_file():
        target = copy / "runner" / "target" / "debug" / "nomon-runner"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(runner)
    checks = ["rust", "pytest"] if (copy / "runner").is_dir() and not runner.is_file() else ["pytest"]
    # A name that no branch can have. A fixed one took the place of a file that another branch brought.
    planted = f"tests/test_{uuid.uuid4().hex}.py"
    (copy / planted).write_text(
        'import pytest\n\n\ndef test_planted():\n    pytest.skip("not checked: no network here")\n'
    )
    env = os.environ | {"PYTEST_ADDOPTS": f"{planted} tests/test_rules.py"}
    done = subprocess.run(["deploy/check.sh", *checks], check=False, cwd=copy, capture_output=True, text=True, env=env)
    assert done.returncode == 75, done.stdout + done.stderr
    assert f"SKIPPED [1] {planted}:5: not checked: no network here" in done.stdout
    assert done.stdout.endswith("Not checked: pytest. Nothing was refused.\n")


PASSES = "#!/bin/sh\n"


def links(folder: Path, log: Path, failures: int, failing: str) -> subprocess.CompletedProcess:
    """`deploy/check.sh links` with programs of our own. One of them fails so many times, and writes down each call."""
    programs = dict.fromkeys(("curl", "lychee", "sleep"), PASSES)
    counts = f'#!/bin/sh\necho again >>"{log}"\n[ "$(wc -l <"{log}")" -gt {failures} ]'
    programs[failing] = f'{counts} || {{ echo "[503] https://example.com" && exit 2; }}\n'
    for name, text in programs.items():
        (folder / name).write_text(text)
        (folder / name).chmod(0o755)
    env = os.environ | {"NOMON_PINNED": "1", "PATH": f"{folder}:{os.environ['PATH']}"}
    root = Path(__file__).resolve().parent.parent
    return subprocess.run(["deploy/check.sh", "links"], check=False, cwd=root, capture_output=True, text=True, env=env)


@pytest.mark.parametrize(("misses", "code", "asked"), [(1, 0, 2), (2, 0, 3), (3, 75, 3)])
def test_one_miss_does_not_mean_that_there_is_no_network(tmp_path, misses, code, asked):
    """`links` asks for one address before it calls any other dead. Here that answer fails some times, then comes."""
    log = tmp_path / "asked"
    done = links(tmp_path, log, misses, "curl")
    assert (done.returncode, len(log.read_text().splitlines())) == (code, asked), done.stdout
    assert ("not checked: https://github.com does not answer" in done.stdout) == (code == 75)


@pytest.mark.parametrize(("errors", "code", "runs"), [(1, 0, 2), (2, 0, 3), (3, 1, 3)])
def test_one_error_of_a_server_does_not_make_an_address_dead(tmp_path, errors, code, runs):
    """lychee does not ask again after a 5xx, and GitHub answers 503 now and then. Here lychee refuses, then passes."""
    log = tmp_path / "ran"
    done = links(tmp_path, log, errors, "lychee")
    assert (done.returncode, len(log.read_text().splitlines())) == (code, runs), done.stdout
    # A run that failed is shown also when a later one passed: requirement TST-14 allows no silent retry.
    assert done.stdout.count("[503] https://example.com") == errors, done.stdout
    assert done.stdout.count("asked again: run") == runs - 1, done.stdout


def test_the_check_of_machine_b_is_absent_while_it_does_not_run(copy, tmp_path):
    """The tests of deploy/validator2 look into a virtual machine of ours. Nowhere else is it there."""
    colima = tmp_path / "colima"
    colima.write_text("#!/bin/sh\nexit 1\n")  # what `colima status` says of a machine that is stopped or unknown
    colima.chmod(0o755)
    path = {"PATH": f"{tmp_path}:{os.environ['PATH']}"}
    done = subprocess.run(
        ["deploy/check.sh", "machine"], check=False, cwd=copy, env=os.environ | path, capture_output=True
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert b"\nmachine       absent        77" in done.stdout
