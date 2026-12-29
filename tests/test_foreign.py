"""What a stranger's JSON gives does not depend on the machine that reads it (nomon/foreign.py)."""

import json
import threading

import pytest

from nomon import patch
from nomon.foreign import MAX_BRACKETS, NO_BRACKET, loads
from nomon.sources import weights
from nomon.sources.web import Failed, Reply
from spec.codes import Refused
from spec.formats import load

STACKS = [512 << 10, 64 << 20]


def on(stack: int, call):
    """What `call` returns or raises in a thread with `stack` bytes for its own calls."""
    said = []

    def run():
        try:
            said.append(call())
        except Exception as error:  # noqa: BLE001 - the kind of error is the answer
            said.append((type(error).__name__, getattr(error, "code", None)))

    before = threading.stack_size(stack)
    try:
        thread = threading.Thread(target=run)
        thread.start()
        thread.join()
    finally:
        threading.stack_size(before)
    return said[0]


def nested(depth: int) -> str:
    return "[" * depth + "]" * depth


@pytest.mark.parametrize("depth", [MAX_BRACKETS, MAX_BRACKETS + 1, 10_000, 200_000])
def test_the_limit_is_a_number_and_not_the_stack_of_the_machine(depth):
    small, large = (on(stack, lambda: bool(loads(nested(depth)) is not None)) for stack in STACKS)
    assert small == large == (True if depth <= MAX_BRACKETS else ("ValueError", None))


@pytest.mark.parametrize(
    "text",
    ['"' + "[" * 99 + '"', '["\\"' + "[" * 99 + '"]', '{"' + "{" * 99 + '":"\\\\"}', "[" + "[]," * 99 + "[]]"],
)
def test_brackets_in_a_text_or_side_by_side_are_not_deep(text):
    assert loads(text) == loads(text.encode()) == json.loads(text)


def test_an_open_text_is_read_once_and_not_once_for_each_quote_in_it():
    """8 million of these quotes would otherwise take days."""
    assert NO_BRACKET.fullmatch('"' + '\\"[' * 1_000)


def test_a_quote_cannot_hide_a_bracket():
    for before in ('"\\\\",', '"",', '"\\"",', '"\u2222",'):
        with pytest.raises(ValueError, match="deep"):
            loads(f"[{before}{nested(MAX_BRACKETS)}]")
    with pytest.raises(ValueError, match="utf-8"):
        loads(f'["\u2222",{nested(50)}]'.encode("utf-16"))


def tensors(depth: int, at: str) -> bytes:
    entry = {"data_offsets": [0, 4], "dtype": "BF16", "shape": [2]}
    head = {"w": entry | ({"x": "HERE"} if at == "entry" else {})} | ({"x": "HERE"} if at == "top" else {})
    return json.dumps(head).replace('"HERE"', nested(depth)).encode()


@pytest.mark.parametrize("at", ["entry", "top"])
@pytest.mark.parametrize("depth", [3, 30_000])
def test_every_reader_of_a_strangers_json_says_the_same_on_every_stack(tmp_path, at, depth):
    header = tensors(depth, at)
    model = tmp_path / "model.safetensors"
    model.write_bytes(len(header).to_bytes(8, "little") + header + bytes(4))
    head = b'{"codec":"' + b"0" * 64 + b'","new":[],"old":[],"pieces":[],"v":' + nested(depth).encode() + b"}"
    hostile = tmp_path / "patch"
    hostile.write_bytes(patch.MAGIC + len(head).to_bytes(4, "little") + head)
    row = nested(depth).encode()
    for call in (
        lambda: weights._parse_header(header, "u", None),
        lambda: Reply("u", 200, {}, header, 0).json() is not None,
        lambda: patch._parse_safetensors(model, model.stat().st_size),
        lambda: patch._load_and_verify_patch(hostile, [], "0" * 64, 9),
        lambda: load("results", b'[{"cost":' + row + b"}]", 10**6),
        lambda: load("manifest", b'{"v":' + row + b"}", 10**6),
    ):
        small, large = (on(stack, call) for stack in STACKS)
        assert small == large


def test_a_reply_that_is_too_deep_is_no_usable_reply():
    with pytest.raises(Failed, match="deep"):
        Reply("u", 200, {}, nested(MAX_BRACKETS + 1).encode(), 0).json()


def test_a_tensor_has_three_keys_and_no_other():
    """833 headers of real models with 167,270 tensors have no other key. Readers that pass one over could differ."""
    good = {"data_offsets": [0, 4], "dtype": "BF16", "shape": [2]}
    assert weights._parse_header(json.dumps({"w": good}).encode(), "u", None)
    for bad in (good | {"x": 1}, {key: good[key] for key in ("dtype", "shape")}):
        with pytest.raises(Refused, match="T_FORMAT"):
            weights._parse_header(json.dumps({"w": bad}).encode(), "u", None)
