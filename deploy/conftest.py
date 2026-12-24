"""Each of these tests breaks something in a copy of this repository."""

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    """The last commit, in a folder of its own."""
    name = ["--config", "user.name=test", "--config", "user.email=test@example.org"]
    subprocess.run(["git", "clone", "--quiet", "--shared", *name, ROOT, tmp_path / "copy"], check=True)
    return tmp_path / "copy"


@pytest.fixture
def git(copy: Path) -> Callable[..., str]:
    """Runs Git in the copy."""

    def run(*args: str) -> str:
        return subprocess.run(["git", "-C", copy, *args], check=True, capture_output=True, text=True).stdout.strip()

    return run
