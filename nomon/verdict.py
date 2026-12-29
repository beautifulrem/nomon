"""What a command that checks others may say: match, mismatch, or not checked. Only the first is a pass."""

import sqlite3
from collections.abc import Callable

import bittensor as bt

from spec.codes import Refused

from .chain import Unavailable
from .jail import JailRefused
from .job import CannotStart
from .store import SchemaVersionError


class NotChecked(Exception):
    """Nobody is shown to be wrong, but something that the answer needs could not be had."""


UNCHECKED = (
    CannotStart,
    JailRefused,
    NotChecked,
    SchemaVersionError,
    Unavailable,
    bt.BittensorError,
    OSError,
    sqlite3.Error,
)


def verdict(question: Callable[[], dict]) -> dict:
    """The answer, or why there is none: a thing that could not be had blames nobody. What is neither is a fault of the
    program. It is raised, because it says nothing about others."""
    try:
        return question()
    except UNCHECKED as error:
        return {"status": "not checked", "reason": str(error)}
    except ValueError as error:
        silent = isinstance(error, Refused) and error.code == "F_UNREACHABLE"
        return {"status": "not checked" if silent else "mismatch", "reason": str(error)}
