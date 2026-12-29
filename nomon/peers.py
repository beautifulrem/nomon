"""What validators read from each other: static files over HTTPS (docs/formats.md, section 9).

Each engine writes its own files into one folder, which any web server can hand out at the address that `networks.toml`
gives as `results` of this validator. Nobody has to accept a connection, and nothing here is believed: lists and results
are compared with the hash on chain, a signed round with its signature.

    <round>/<hash>.json    a list, or results, under the hash that stands on chain
    <round>/repeats.json   what the runs gave that this validator repeated, because another one had a different result
    <round>/round.json …   the round as this validator signed it

A file could still end this process by what it takes to read it, and again after each new start. So it is limited before
it is parsed, and one during which the process died is never read again. Nor is one that was refused, if a hash or a
signature says that its owner wrote it. Any other may be the error page of a host, and is asked for again after a pause.
`refused/` beside our own folder has the names.
"""

import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from spec.codes import Refused
from spec.formats import digest, dump, is_base_address, load, tagged

from .fetch import _read_regular, download
from .receipts import ROUND_FILES, ROUND_LIMIT, check_signature, load_foreign
from .round import JOB_KEY
from .store import atomic_write

PAUSE = 30  # seconds for which an answer is good, also a bad one


class StaticPeers:
    def __init__(self, network: dict, hotkey: str, folder: Path, p: dict[str, int]):
        self.addresses = {row["hotkey"]: row.get("results", "") for row in network["validators"]}
        missing = [name for name, address in self.addresses.items() if not is_base_address(address)]
        if len(self.addresses) > 1 and (missing or "mirror" not in network):
            raise Refused("F_ADDRESS", f"networks.toml lacks `mirror` or the `results` of {missing}")
        self.hotkey, self.folder, self.p = hotkey, folder, p
        self.refused = folder.with_name("refused")
        self.bundles: dict[str, Path] = {}  # RoundEngine notes here what it has published
        self.known: dict[tuple, tuple[float, Any]] = {}

    def _write(self, round_: int, name: str, data: bytes) -> None:
        path = self.folder / str(round_) / name
        atomic_write(path, data)
        path.chmod(0o644)

    def _mark(self, hotkey: str, round_: int, name: str) -> Path:
        return self.refused / str(round_) / hotkey / name

    def _read(self, hotkey: str, round_: int, name: str, deadline: float, limit: int | None = None) -> bytes:
        limit = self.p["max_round_file_bytes"] if limit is None else limit
        if hotkey == self.hotkey:
            path = self.folder / str(round_) / name
            if not path.is_file():
                raise Refused("F_UNREACHABLE", f"we have no {round_}/{name}")
            return _read_regular(path, limit, "F_SIZE")
        if self._mark(hotkey, round_, name).exists():
            raise Refused("F_HASH", f"{round_}/{name} of {hotkey} was refused before")
        with tempfile.TemporaryDirectory(prefix="nomon-peer-") as work:
            path = Path(work) / "file"
            download(f"{self.addresses[hotkey]}/{round_}/{name}", path, limit, deadline, self.p)
            return path.read_bytes()

    def _load(self, hotkey: str, round_: int, file: str, name: str, data: bytes) -> Any:
        """Parse a file. If it ends this process, the next life finds the mark."""
        if hotkey == self.hotkey:
            return load(name, data, self.p["max_round_file_bytes"])
        mark = self._mark(hotkey, round_, file)
        atomic_write(mark, b"")
        try:
            value = load_foreign(name, data, self.p["max_round_file_bytes"])
        except ValueError as error:
            if file == "repeats.json":  # nothing shows who wrote it
                mark.unlink()
            raise Refused("F_HASH", f"{file} of {hotkey}: {error}"[:200]) from error
        mark.unlink()
        return value

    def _ask(self, what: tuple, call: Callable[[float], Any]) -> Any:
        """Keep an answer for ten times as long as it took. So a slow host costs us a tenth of our time at most."""
        begun = time.monotonic()
        self.known = {key: value for key, value in self.known.items() if value[0] > begun}
        if what not in self.known:
            try:
                answer = call(begun + self.p["max_bundle_seconds"])
            except Refused as error:
                answer = error
            now = time.monotonic()
            self.known[what] = now + max(PAUSE, 10 * (now - begun)), answer
        answer = self.known[what][1]
        if isinstance(answer, Refused):
            raise answer.with_traceback(None)
        return answer

    def put_list(self, round_: int, kind: str, data: bytes) -> None:
        self._write(round_, f"{digest(kind, data)}.json", data)

    def get_list(self, round_: int, kind: str, expected_hash: str) -> bytes:
        """From the list maker, or from the signed round of anybody else."""

        def one(hotkey: str, name: str, deadline: float) -> bytes:
            data = self._read(hotkey, round_, name, deadline)
            if digest(kind, data) != expected_hash:
                raise Refused("F_HASH", f"{kind}.json of round {round_} from {hotkey}")
            self._load(hotkey, round_, name, kind, data)
            return data

        problems = []
        for name in (f"{expected_hash}.json", f"{kind}.json"):
            for hotkey in self.addresses:
                try:
                    return self._ask(
                        (hotkey, round_, kind, expected_hash, name),
                        lambda deadline, at=hotkey, file=name: one(at, file, deadline),
                    )
                except Refused as error:
                    problems.append(error)
        raise problems[0]

    def put_results(self, hotkey: str, round_: int, results_hash: str, data: bytes) -> None:
        self._write(round_, f"{tagged('seen', hotkey, results_hash)}.json", data)

    def get_results(self, hotkey: str, round_: int, seen_hash: str) -> bytes | None:
        """The results behind the hash that this validator committed, or None while it does not serve them."""

        def results(deadline: float) -> bytes:
            data = self._read(hotkey, round_, f"{seen_hash}.json", deadline)
            if tagged("seen", hotkey, digest("results", data)) != seen_hash:
                raise Refused("F_HASH", f"results of {hotkey} in round {round_}")
            self._load(hotkey, round_, f"{seen_hash}.json", "results", data)
            return data

        try:
            return self._ask((hotkey, round_, seen_hash), results)
        except Refused as error:
            if error.code == "F_UNREACHABLE":
                return None
            raise

    def put_rerun(self, hotkey: str, round_: int, key: tuple, row: dict) -> None:
        there = (self.folder / str(round_) / "repeats.json").exists()
        rows = (self._repeats(hotkey, round_, 0) if there else {}) | {key: row}
        self._write(round_, "repeats.json", dump("results", [rows[key] for key in sorted(rows)]))

    def _repeats(self, hotkey: str, round_: int, deadline: float) -> dict[tuple, dict]:
        data = self._read(hotkey, round_, "repeats.json", deadline)
        return {JOB_KEY(row): row for row in self._load(hotkey, round_, "repeats.json", "results", data)}

    def get_rerun(self, hotkey: str, round_: int, key: tuple) -> dict | None:
        return self._ask((hotkey, round_, "repeats"), lambda end: self._repeats(hotkey, round_, end)).get(key)

    def publish_round(self, hotkey: str, round_: int, folder: Path) -> None:
        for path in sorted(folder.iterdir(), key=lambda path: path.name == "round.json"):  # it names all others
            if path.is_file():
                self._write(round_, path.name, path.read_bytes())

    def get_published_round(self, hotkey: str, round_: int) -> dict[str, bytes]:
        """The files that the validator signed. Whoever calls this checks what they say."""

        def files(deadline: float) -> dict[str, bytes]:
            raw = self._read(hotkey, round_, "round.json", deadline, ROUND_LIMIT)
            signature = self._read(hotkey, round_, "round.sig", deadline, ROUND_LIMIT)
            try:
                check_signature(raw, signature, hotkey)
            except ValueError as error:
                raise Refused("F_HASH", f"round {round_} of {hotkey}: {error}") from error
            summary = self._load(hotkey, round_, "round.json", "round", raw)
            hashes = {f"{name}.json": summary["files"].get(f"{name}.json") for name in (*ROUND_FILES, "stakes")}
            found, left = {"round.json": raw, "round.sig": signature}, self.p["max_round_file_bytes"]
            for file, stated in (hashes | {"measured.json": summary["own"]}).items():
                if stated is None:
                    continue
                data = found[file] = self._read(hotkey, round_, file, deadline, left)
                left -= len(data)
                if digest(file.removesuffix(".json"), data) != stated:
                    raise Refused("F_HASH", f"{round_}/{file} of {hotkey}")
                self._load(hotkey, round_, file, file.removesuffix(".json"), data)
            return found

        return self._ask((hotkey, round_, "round"), files)
