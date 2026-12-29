"""A source is asked only after its terms were read and written down (LAW-01)."""

import ast
import re
from importlib import import_module
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from nomon.sources import record
from nomon.sources.package import in_origins
from nomon.sources.web import Failed
from spec.params import aliases, names, sources, subnet
from tests.test_spec_source import numbers

LISTED = {source: domain for domain, names in sources().items() for source in names}
WRITTEN = {path.stem for path in record.SOURCES.glob("*.toml")}
PLANNED = {"firefox", "containers"}

# One change to the terms of Debian: what to replace, and by what. Each leaves a file that must not start anything.
BROKEN = {
    "no day of reading": (r"read_on = .*\n", ""),
    "a day that has not come": (r"read_on = .*", "read_on = 2999-01-01"),
    "a day as text": (r"read_on = (.*)", r'read_on = "\1"'),
    "no limits": (r"\[ask\]\n(.+\n)+", ""),
    "one limit less": (r"most_bytes = .*\n", ""),
    "a limit that is no number": (r"pause_ms = \d+", 'pause_ms = "short"'),
    "a limit below zero": (r"most_requests = ", "most_requests = -"),
    "no address to ask": (r"origins = .*", "origins = []"),
    "an address without https": (r'origins = \["https:', 'origins = ["http:'),
    "no terms": (r"\[\[terms\]\](.|\n)*", ""),
    "terms without what they say": (r"says = .*\n", ""),
    "terms without their address": (r"\naddress = .*", ""),
    "a placeholder among the terms": (r'says = "[^"]*"', 'says = "TO CHECK"'),
    "an empty text": (r'says = "[^"]*"', 'says = " "'),
    "a placeholder elsewhere": (r'why = "[^"]*"', 'why = "TODO: ask a lawyer"'),
    "nothing about storing": (r"store = .*\n", ""),
    "nothing about passing on": (r"pass_on = .*\n", ""),
    "a domain that does not list it": (r'domain = "native"', 'domain = "android"'),
    "no domain": (r"domain = .*\n", ""),
}


@pytest.mark.parametrize("source", sorted((LISTED.keys() | WRITTEN) - PLANNED))
def test_every_source_has_complete_terms_and_an_adapter(source):
    """Walks the terms files and the sources of rules.toml: neither may name a source that the other does not know."""
    terms = record.terms_of(source)
    assert terms["domain"] == LISTED[source]
    assert callable(import_module(f"nomon.sources.{source}").list)


@pytest.mark.parametrize("source", sorted(PLANNED))
def test_planned_source_terms_are_complete_but_the_recorder_refuses_them(source, tmp_path):
    terms = record.terms_of(source, planned=True)
    assert terms["domain"] == "native"
    assert terms["files"]["store"] is True and terms["files"]["pass_on"] is False
    assert source not in LISTED and source in WRITTEN
    assert callable(import_module(f"nomon.sources.{source}").list)
    with pytest.raises(ValueError, match="LAW-01"):
        record.run(source, tmp_path, fetch=never)
    assert not list(tmp_path.iterdir())


def never(*_, **__):
    pytest.fail("the source was asked")


def down(url, **_):
    raise Failed(f"{url}: down")


@pytest.fixture
def copy(tmp_path, monkeypatch):
    """Write the terms of Debian into an empty folder of terms, with one change, and say what the recorder then does."""
    good = (record.SOURCES / "debian.toml").read_text()
    monkeypatch.setattr(record, "SOURCES", tmp_path / "sources")

    def start(pattern: str = "$^", replacement: str = "", fetch=never) -> int:
        changed, times = re.subn(pattern, replacement, good, count=1)
        assert times == (pattern != "$^")
        (tmp_path / "sources").mkdir()
        (tmp_path / "sources" / "debian.toml").write_text(changed)
        return record.run("debian", tmp_path / "records", fetch=fetch)

    return start


@pytest.mark.parametrize("change", BROKEN)
def test_a_source_without_complete_terms_does_not_start(copy, tmp_path, change):
    with pytest.raises(ValueError, match="LAW-01"):
        copy(*BROKEN[change])
    assert not (tmp_path / "records").exists()


def test_complete_terms_let_a_source_start(copy, tmp_path):
    assert copy(fetch=down) == 1  # it asked, and nobody answered
    assert (tmp_path / "records" / "state" / "debian.sqlite3").exists()


def test_a_source_without_a_terms_file_does_not_start(tmp_path):
    with pytest.raises(FileNotFoundError):
        record.run("nowhere", tmp_path, fetch=never)
    for name in ("../sources/debian", "record"):
        with pytest.raises((FileNotFoundError, ValueError)):
            record.run(name, tmp_path, fetch=never)
    assert not list(tmp_path.iterdir())


# Every number in the code of the recorders but 0, 1 and positions, by the function or name that it belongs to. None of
# them limits what we ask of a source or keep of it: such a number stands in the terms file of the source, or in
# rules.toml if it holds for all of them.
FACTS = {
    "containers._authorise": ([200], "successful HTTP token response"),
    "containers._layer": ([2], "OCI and Docker image manifest schema version"),
    "debian._paragraphs": ([2], "the two sides of a line that is split at its colon"),
    "fdroid._apps": ([1000], "unit: milliseconds"),
    "fdroid.list": ([1000], "unit: milliseconds"),
    "huggingface.QUERY": ([1000], "the question: models on one page of the list"),
    "memory.DAY": ([86_400], "unit: seconds in a day"),
    "memory.EARLY": ([30], "a timer starts a turn some seconds before or after its time"),
    "memory.why": ([300], "format: longest reason in a line of a run"),
    "memory.Memory": ([9, 60, 200, 304, 401, 404, 410, 429, 1000], "level of zstd; units; states of HTTP"),
    "package.github_kind": ([257, 265], "format: where the magic bytes stand in a tar header"),
    "package.MAX_NAME": ([240], "format: letters of a file name, the same for every validator"),
    "pypi._licence": ([200], "format: longest licence in a line of a candidate"),
    "record.size_of": ([512], "unit: bytes in a block of the file system"),
    "record._full": ([100], "unit: percent"),
    "record.run": ([60], "unit: seconds in a minute"),
    "snapshot._ask": ([200, 1000], "state of HTTP; unit: milliseconds"),
    "sn127.SLOT": ([12], "the chain: seconds between two blocks"),
    "sn127._read": ([2, 8, 12, 13, 129], "the chain: how a commitment is stored"),
    "sn127._commitments": ([2, 1000], "the chain: `0x` before a value; unit: milliseconds"),
    "sn127._accepted": ([60], "unit: seconds in a minute"),
    "tasks.CHANGE_PAIR_LEN": ([2], "format: chain storage [key, value] pair"),
    "tasks.HTTP_OK": ([200], "state of HTTP: OK"),
    "tasks.judge_candidate": ([200], "format: longest reason of a refused row"),
    "tasks._check_file_origins": ([4], "format: number of fields in a file entry [url, size, sha256, how]"),
    "tasks._read_bounded_regular": ([65_536], "unit: file read chunk size in bytes"),
    "watch.warning": ([3600], "unit: seconds in an hour"),
    "weights.ALIGN_BYTES": ([4], "format: sample offset alignment in bytes (spec/tasks.py)"),
    "weights.F32_BYTES": ([4], "format: bytes per F32 value"),
    "weights.F64_BYTES": ([8], "format: bytes per 64-bit safetensors value"),
    "weights.HALF_BYTES": ([2], "format: bytes per BF16 or F16 value"),
    "weights.HEADER_LEN_BYTES": ([8], "format: safetensors little-endian uint64 header length"),
    "weights._spans": ([2], "tuple slice index of (url, data_start)"),
    "weights.fetch_sample": ([2], "format: the header of a file takes two requests, its length and then itself"),
    "weights.select_window": ([2], "tuple index of byte_len in TensorInfo"),
    "weights.verify_sample": ([4], "format: number of fields in a file entry [url, size, sha256, how]"),
}


CODE = {page.stem: ast.parse(page.read_text()) for page in sorted(Path(record.__file__).parent.glob("*.py"))}


def test_no_limit_stands_in_the_code_of_the_recorders():
    found = {f"{page}.{place}": values for page, code in CODE.items() for place, values in numbers(code).items()}
    assert found == {place: values for place, (values, _) in FACTS.items()}, "move it to the terms, or explain it here"


@pytest.mark.parametrize("source", ["debian", "fdroid", "github", "huggingface", "pypi"])
def test_every_host_of_the_files_has_two_canaries(source):
    """Without one, a file that never comes cannot be told from a host that is down, and its owner stops the draw.

    One alone may be deleted by its owner.
    """
    files = record.terms_of(source)["files"]
    hosts = [urlsplit(origin).hostname for origin in files["origins"]]
    assert sorted(urlsplit(address).hostname for address in set(files["canaries"])) == sorted(hosts * 2)
    assert all(in_origins(address, files["origins"]) for address in files["canaries"]) and files["waits_seconds"]


def test_no_name_of_the_rules_is_copied_into_the_recorders():
    """The open licences and the parents of a subnet are read from rules.toml, where a change of them is announced."""
    ruled = {
        *names("weights_licences"),
        *names("task_licences"),
        *names("task_exceptions"),
        *names("task_closed_words"),
        *(name for parent in subnet("sn127")["parents"].values() for name in parent),
    }
    written = {(page, n.value) for page, code in CODE.items() for n in ast.walk(code) if isinstance(n, ast.Constant)}
    assert not [(page, name) for page, name in written if name in ruled]
    assert set(aliases("task_licences").values()) <= set(names("task_licences"))
    assert set(aliases("task_texts").values()) <= set(names("task_licences"))
    assert set(aliases("task_exceptions").values()) <= set(names("task_exceptions"))
