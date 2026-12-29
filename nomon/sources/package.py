"""Shared file streaming, verification, unpacking and licence reading for task source adapters."""

import hashlib
import os
import re
import shutil
import time
from collections.abc import Callable, Iterable, Sequence
from email.parser import HeaderParser
from http.client import HTTPS_PORT
from itertools import accumulate
from pathlib import Path
from tempfile import mkdtemp
from urllib.parse import unquote, urlsplit

from nomon import tree
from nomon.fetch import CHUNK, download, network_ok
from nomon.foreign import MAX_BRACKETS
from nomon.tree import BLOCK, BZ2, GZ, KINDS, XZ, ZST
from nomon.tree import END as ZIP_END
from spec.codes import Refused
from spec.formats import HASH
from spec.params import aliases, names

from . import record
from .memory import P

LICENCE_MAP = {name.lower(): name for name in names("task_licences")} | aliases("task_licences")
EXCEPTION_MAP = {name.lower(): name for name in names("task_exceptions")} | aliases("task_exceptions")
TEXT_MAP = aliases("task_texts")
CLOSED_WORDS = tuple(names("task_closed_words"))
CLOSED_RE = re.compile(r"\b(?:" + "|".join(re.escape(word) for word in CLOSED_WORDS) + r")\b")
MAX_NAME = 240  # bytes of a file name on our disk. Most disks take 255, and we put `.` before it or `.tree` behind it
UNSTATED_HEADER = {"", "unknown", "noassertion"}
ZIP_EOCD = b"PK\x05\x06"
ELF_HEAD = b"\x7fELF"
APK_LICENCE_PATHS = {"containers": "lib/apk/db/installed"}


def may_store(terms: dict) -> bool:
    choice = terms["files"]["store"]
    return choice if isinstance(choice, bool) else not re.match(r"\s*no\b", choice, re.IGNORECASE)


def may_pass_on(terms: dict) -> bool:
    choice = terms["files"]["pass_on"]
    return choice if isinstance(choice, bool) else bool(re.match(r"\s*yes\b", choice, re.IGNORECASE))


def in_origins(url: object, origins: Sequence[str]) -> bool:
    """True when `url` is an HTTPS address without userinfo under one of `origins` (exact host, port and path prefix)."""
    if not isinstance(url, str) or not url:
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or not parts.hostname or parts.username is not None or parts.password is not None:
        return False
    if "@" in parts.netloc or not parts.path.startswith("/") or len(parts.path) <= 1 or parts.fragment:
        return False
    if ".." in unquote(parts.path).split("/"):
        return False
    eff_port = HTTPS_PORT if port is None else port
    for origin in origins:
        try:
            allowed = urlsplit(origin)
            allowed_port = HTTPS_PORT if allowed.port is None else allowed.port
        except ValueError:
            continue
        if allowed.scheme != "https" or parts.hostname != allowed.hostname or eff_port != allowed_port:
            continue
        prefix = allowed.path.rstrip("/")
        if not prefix or parts.path.startswith(f"{prefix}/") or (not origin.endswith("/") and parts.path == prefix):
            return True
    return False


class GoneFile(Refused):
    """A listed file vanished or changed on the upstream server, or did not come in time (`T_GONE`).

    `answered` is False if the host was busy or silent to the end. Another validator may then have the file.
    """

    def __init__(self, detail: str, found_sha256: str | None = None, answered: bool = True):
        super().__init__("T_GONE", detail)
        self.found_sha256, self.answered = found_sha256, answered


def _gone(detail: str, found_sha256: str | None = None) -> GoneFile:
    return GoneFile(detail, found_sha256)


def fetch_file(
    get: Callable, files: dict, url: str, path: Path, size: int, deadline: float, p: dict[str, int], **headers: dict
) -> None:
    """Fetch one file of a candidate, or say whose fault it is that it did not come. `files` are the terms for files.

    A host that is busy or silent is asked again after each of `waits_seconds`, as long as the deadline allows. Only a
    clear "not here" makes a file gone at once. After anything else, a refusal of us among it, the host is asked for a
    canary. If none comes, nothing is decided yet, and F_UNREACHABLE names the host and what it said. If one comes, the
    host may just have recovered, so the file is asked for once more. Then the fault is this file's, which is gone: its
    owner cannot hold up the draw. A planned source has no canary.
    """
    host = urlsplit(url).hostname
    canaries = [one for one in files.get("canaries", ()) if urlsplit(one).hostname == host]
    waits = iter(files.get("waits_seconds", ()))
    last = not canaries
    while True:
        try:
            get(url, path, size, deadline, p, **headers)
            return
        except Refused as refused:
            if refused.code == "F_SIZE":
                raise
            found = re.search(r"status (\d+)", str(refused))
            status = found[1] if found else ""
            busy = refused.code == "F_UNREACHABLE" and (status in ("", "429") or status.startswith("5"))
            if busy and (wait := next(waits, None)) is not None and time.monotonic() + wait < deadline:
                time.sleep(wait)
                continue
            if last or status in ("404", "410"):
                raise GoneFile(f"{url}: {refused}", answered=not busy) from None
            if not network_ok(canaries, p, get):
                raise Refused("F_UNREACHABLE", f"{host}: {refused}") from None
            last, waits = True, iter(())


def _safe_name(url: str, fallback: str) -> str:
    raw = urlsplit(url).path.rsplit("/", 1)[-1]
    clean = re.sub(r"[^A-Za-z0-9._+-]", "_", raw).lstrip(".")
    return clean[:MAX_NAME] or fallback


def fetch_directory(parent: Path) -> Path:
    """Own a fresh directory so retries never replace or clean up another fetch."""
    parent.mkdir(parents=True, exist_ok=True)
    return Path(mkdtemp(dir=parent))


def fetch_pair(
    source: str,
    candidate: dict,
    folder: Path,
    *,
    p: dict[str, int] = P,
    get: Callable = download,
    planned: bool = False,
) -> dict:
    """Stream old and new files of a candidate to `folder` under the size limits of the source and rules."""
    terms = record.terms_of(source, planned=True) if planned else record.terms_of(source)
    if not may_store(terms):
        raise Refused("T_TERMS", f"{source}: storing files is not allowed")
    origins = tuple(terms["files"].get("origins") or terms["ask"]["origins"])
    most = p["max_task_bytes"] + p["max_package_overhead_bytes"]
    for side in ("old_files", "new_files"):
        entries = candidate.get(side) or []
        if len(entries) != 1:
            raise Refused("T_FORMAT", f"{source}: {side} must name one file")
        url, stated_size = entries[0][0], entries[0][1]
        if not in_origins(url, origins):
            raise Refused("T_TERMS", f"{url}: outside allowed origins of {source}")
        if stated_size is not None and stated_size > most:
            raise Refused("T_SIZE", f"{url}: {stated_size} bytes exceeds {most}")
    both = sum(candidate[side][0][1] or 0 for side in ("old_files", "new_files"))
    if both > most + p["max_package_overhead_bytes"]:  # the unpacker would refuse them, but only after the download
        raise Refused("T_SIZE", f"{source}: {both} bytes in two packages cannot fit in one task")

    folder = fetch_directory(folder)
    deadline = time.monotonic() + p["max_bundle_seconds"]
    paths: dict[str, Path] = {}
    try:
        for side, key in (("old", "old_files"), ("new", "new_files")):
            url, stated_size, *_ = candidate[key][0]
            dest_dir = folder / side
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / _safe_name(url, side)
            limit = most if stated_size is None else stated_size
            try:
                fetch_file(get, terms["files"], url, dest, limit, deadline, p)
            except Refused as refused:
                if refused.code != "F_SIZE":
                    raise
                if stated_size is None:
                    raise Refused("T_SIZE", str(refused)) from None
                raise _gone(str(refused)) from None
            paths[side] = dest
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return {
        "source": source,
        "old": paths["old"],
        "new": paths["new"],
        "old_files": [list(candidate["old_files"][0])],
        "new_files": [list(candidate["new_files"][0])],
    }


def _digest_file(path: Path) -> tuple[int, str]:
    if not path.is_file():
        raise _gone(f"{path}: file missing")
    with path.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
        size = handle.seek(0, os.SEEK_END)
    return size, digest


def verify_pair(
    source: str,
    files: dict,
    *,
    stated_proof: str,
    allow_unhashed_old: str | None = None,
) -> dict:
    """Verify sizes and upstream hashes of fetched old and new files on disk."""
    if files.get("source") != source:
        raise Refused("T_TERMS", f"expected {source}, got {files.get('source')!r}")
    terms = record.terms_of(source, planned=True)
    origins = tuple(terms["files"].get("origins") or terms["ask"]["origins"])
    out: dict = {}
    for side, key in (("old", "old_files"), ("new", "new_files")):
        entries = files.get(key) or []
        if len(entries) != 1 or side not in files:
            raise Refused("T_FORMAT", f"{source}: {key} must name one file")
        url, stated_size, stated_sha, _ = entries[0]
        if not in_origins(url, origins):
            raise Refused("T_TERMS", f"{url}: outside allowed origins of {source}")
        if type(stated_size) is not int or stated_size < 0:
            raise Refused("T_FORMAT", f"{url}: missing stated size")
        actual_size, actual_sha = _digest_file(Path(files[side]))
        if stated_sha is not None:
            if not isinstance(stated_sha, str) or not re.fullmatch(HASH, stated_sha):
                raise Refused("T_FORMAT", f"{url}: invalid stated sha256")
            if actual_sha != stated_sha:
                raise _gone(f"{url}: sha256 {actual_sha} != {stated_sha}", actual_sha)
            if actual_size != stated_size:
                raise _gone(f"{url}: size {actual_size} != {stated_size}", actual_sha)
            out[key] = [[url, actual_size, actual_sha, "stated"]]
            out[side] = stated_proof
        elif side == "old" and allow_unhashed_old:
            if actual_size != stated_size:
                raise _gone(f"{url}: size {actual_size} != {stated_size}")
            out[key] = [[url, actual_size, actual_sha, "computed"]]
            out[side] = allow_unhashed_old
        else:
            raise Refused("T_FORMAT", f"{url}: missing upstream sha256")
    return out


def github_kind(file: Path) -> tuple[str, str]:
    """Choose the nomon.tree reader for a GitHub release asset from its format bytes."""
    with file.open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        if size >= ZIP_END.size:
            handle.seek(size - ZIP_END.size)
            if handle.read(len(ZIP_EOCD)) == ZIP_EOCD:
                return "wheel", ""
        handle.seek(0)
        head = handle.read(BLOCK)
    compressed = (GZ, XZ, BZ2, *ZST)
    if head.startswith(compressed) or (len(head) == BLOCK and any(head[257:265]) and head[257:265] in KINDS):
        return "tar", ""
    if head.startswith(ELF_HEAD):
        return "file", file.name
    return "tar", ""


def normalise_file(
    source: str,
    kind: str,
    file: Path,
    output: Path | None = None,
    *,
    limit: int | None = None,
    p: dict[str, int] = P,
    path: str = "",
    reject_closed: bool = False,
) -> dict:
    """Unpack one verified package offline into its canonical tree stream and read its embedded licence."""
    target = file.with_name(f"{file.name}.tree") if output is None else output
    target.parent.mkdir(parents=True, exist_ok=True)
    cap = p["max_task_bytes"] if limit is None else limit
    answer = tree.unpack(kind, file, target, cap, p, path)
    licence, declared = inspect_tree_licence(target, source, p)
    if reject_closed and declared and not licence:
        target.unlink()
        raise Refused("T_TERMS", f"{source}: package declares an unknown or closed licence")
    return {**answer, "licence": licence, "path": target}


# --- SPDX expressions and package licence extraction -----------------------------------------------------------------


def _tokenise_spdx(expr: str) -> list[str] | None:
    spaced = expr.replace("(", " ( ").replace(")", " ) ").replace(",", " AND ").replace(" / ", " OR ")
    words = spaced.split()
    if not words:
        return None
    tokens: list[str] = []
    at = 0
    while at < len(words):
        word = words[at]
        upper = word.upper()
        if word in ("(", ")"):
            tokens.append(word)
        elif upper in ("AND", "OR", "WITH"):
            tokens.append(upper)
        else:
            phrase = [word]
            while (
                at + 1 < len(words)
                and words[at + 1] not in ("(", ")")
                and words[at + 1].upper()
                not in (
                    "AND",
                    "OR",
                    "WITH",
                )
            ):
                at += 1
                phrase.append(words[at])
            tokens.append(" ".join(phrase))
        at += 1
    return tokens


def _has_top_level_or(expr: str) -> bool:
    depth = 0
    for idx, ch in enumerate(expr):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and expr.startswith(" OR ", idx):
            return True
    return False


def _has_closed_word(text: str) -> bool:
    return bool(CLOSED_RE.search(" ".join(text.lower().split())))


def _split_top_level_and(expr: str) -> list[str]:
    if _has_top_level_or(expr):
        return [expr]
    parts: list[str] = []
    depth = 0
    start = 0
    idx = 0
    sep = " AND "
    while idx < len(expr):
        ch = expr[idx]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and expr.startswith(sep, idx):
            parts.append(expr[start:idx])
            idx += len(sep)
            start = idx
            continue
        idx += 1
    parts.append(expr[start:])
    return parts


def _join_and(items: Iterable[str]) -> str:
    flat = [part for item in items if item for part in _split_top_level_and(item)]
    unique = list(dict.fromkeys(flat))
    if len(unique) <= 1:
        return unique[0] if unique else ""
    return " AND ".join(f"({part})" if _has_top_level_or(part) else part for part in unique)


def _eval_spdx(tokens: list[str]) -> tuple[str | None, bool]:
    pos = 0
    if max(accumulate((tok == "(") - (tok == ")") for tok in tokens)) > MAX_BRACKETS:
        return None, False

    def parse_or() -> tuple[str | None, bool]:
        nonlocal pos
        left_val, left_ok = parse_and()
        if not left_ok:
            return None, False
        chosen = [left_val] if left_val else []
        while pos < len(tokens) and tokens[pos] == "OR":
            pos += 1
            right_val, right_ok = parse_and()
            if not right_ok:
                return None, False
            if right_val and right_val not in chosen:
                chosen.append(right_val)
        return (" OR ".join(chosen) if chosen else None), True

    def parse_and() -> tuple[str | None, bool]:
        nonlocal pos
        left_val, left_ok = parse_atom()
        if not left_ok:
            return None, False
        parts = [left_val]
        while pos < len(tokens) and tokens[pos] == "AND":
            pos += 1
            right_val, right_ok = parse_atom()
            if not right_ok:
                return None, False
            parts.append(right_val)
        if any(part is None for part in parts):
            return None, True
        return _join_and([p for p in parts if p]), True

    def parse_atom() -> tuple[str | None, bool]:
        nonlocal pos
        if pos >= len(tokens):
            return None, False
        tok = tokens[pos]
        if tok == "(":
            pos += 1
            val, ok = parse_or()
            if not ok or pos >= len(tokens) or tokens[pos] != ")":
                return None, False
            pos += 1
            return val, True
        if tok in (")", "AND", "OR", "WITH"):
            return None, False
        pos += 1
        lic = LICENCE_MAP.get(tok.lower().strip("."))
        if pos < len(tokens) and tokens[pos] == "WITH":
            pos += 1
            if pos >= len(tokens) or tokens[pos] in ("(", ")", "AND", "OR", "WITH"):
                return None, False
            exc = EXCEPTION_MAP.get(tokens[pos].lower().strip("."))
            pos += 1
            return (f"{lic} WITH {exc}" if lic and exc else None), True
        return lic, True

    value, ok = parse_or()
    if not ok or pos != len(tokens) or not value:
        return None, False
    return value, True


def licence_from_text(text: str) -> str | None:
    lowered = " ".join(text.lower().split())
    if _has_closed_word(lowered):
        return None
    if "how to apply these terms" in lowered:
        lowered = lowered.partition("end of terms and conditions")[0]
    for pattern, spdx in TEXT_MAP.items():
        if all(part in lowered for part in pattern.split(" + ")):
            return spdx
    return None


def open_licence(raw: str | None) -> str | None:
    """Canonical open SPDX expression if `raw` is permitted by `list.task_licences`, otherwise None."""
    if not raw or not raw.strip():
        return None
    if _has_closed_word(raw):
        return None
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        return None
    if len(lines) > 1 and (by_text := licence_from_text(raw)):
        return by_text
    tokens = _tokenise_spdx(lines[0])
    if tokens:
        found, ok = _eval_spdx(tokens)
        if ok and found:
            return found
    return licence_from_text(raw) if len(lines) == 1 else None


def _want_licence_path(source: str, path: str) -> bool:
    parts = path.split("/")
    base = parts[-1].lower()
    if source == "debian":
        return path.startswith("usr/share/doc/") and path.endswith("/copyright")
    if source == "pypi":
        return (
            len(parts) >= 1
            and parts[0].endswith(".dist-info")
            and (
                parts[-1] == "METADATA" or any(word in base for word in ("license", "licence", "copying", "unlicense"))
            )
        )
    return len(parts) <= 1 + 1 and base.startswith(("license", "licence", "copying", "unlicense"))


def _read_licence_files(tree_path: Path, source: str, most_bytes: int) -> tuple[dict[str, str], bool]:
    """Read all licence/metadata files within `most_bytes`; return `(entries, False)` if truncated."""
    budget = most_bytes
    entries: dict[str, str] = {}
    with tree_path.open("rb") as handle:
        while True:
            start = handle.tell()
            chunk = handle.read(CHUNK)
            if not chunk:
                return entries, True
            nul = chunk.find(b"\0")
            nl = chunk.find(b"\n", nul + 1) if nul >= 0 else -1
            if nul < 0 or nl < 0:
                return {}, False
            path = chunk[:nul].decode("utf-8", "replace")
            size = int(chunk[nul + 1 : nl])
            content_at = start + nl + 1
            if path == APK_LICENCE_PATHS.get(source) or _want_licence_path(source, path):
                if size > budget:
                    return {}, False
                handle.seek(content_at)
                raw = handle.read(size)
                if len(raw) != size:
                    return {}, False
                budget -= len(raw)
                entries[path] = raw.decode("utf-8", "replace")
            handle.seek(content_at + size)


def _debian_copyright(text: str) -> str | None:
    headers = [
        line.partition(":")[2].strip()
        for line in text.splitlines()
        if line.startswith("License:") and line.partition(":")[2].strip()
    ]
    if headers:
        resolved = [open_licence(item) for item in headers]
        if any(item is None for item in resolved):
            return None
        return _join_and([item for item in resolved if item]) or None
    return licence_from_text(text)


def _unfold_header(raw: str) -> str:
    return re.sub(r"\r?\n[ \t]+\|?", " ", raw).strip()


def _wheel_metadata(text: str) -> tuple[str | None, bool]:
    headers = HeaderParser().parsestr(text)
    exprs = [
        val
        for raw in headers.get_all("License-Expression", ())
        if (val := _unfold_header(raw)).lower() not in UNSTATED_HEADER
    ]
    plains = [
        val for raw in headers.get_all("License", ()) if (val := _unfold_header(raw)).lower() not in UNSTATED_HEADER
    ]
    classifiers = [
        val.split(" :: ")[-1].strip()
        for raw in headers.get_all("Classifier", ())
        if (val := _unfold_header(raw)).startswith("License :: ")
    ]
    for group in (exprs, plains, classifiers):
        if group:
            resolved = [open_licence(item) for item in group]
            if any(item is None for item in resolved):
                return None, True
            return _join_and([item for item in resolved if item]) or None, True
    return None, False


def _all_open(bodies: Iterable[str], reader: Callable[[str], str | None] = open_licence) -> tuple[str | None, bool]:
    items = list(bodies)
    if not items:
        return None, False
    found = [reader(body) for body in items]
    if any(item is None for item in found):
        return None, True
    return _join_and([item for item in found if item]) or None, True


def _pypi_licence(entries: dict[str, str]) -> tuple[str | None, bool]:
    other = [body for path, body in entries.items() if not path.endswith("/METADATA")]
    meta_body = next((body for path, body in entries.items() if path.endswith("/METADATA")), None)
    if meta_body is not None:
        meta_lic, declared = _wheel_metadata(meta_body)
        if declared:
            closed_file = any(_has_closed_word(body) for body in other)
            return (None if closed_file else meta_lic), True
    return _all_open(other)


def _apk_licence(text: str) -> str | None:
    """Alpine records the SPDX licence of each package in its installed database."""
    found = []
    for package in text.strip().split("\n\n"):
        licences = [line.removeprefix("L:") for line in package.splitlines() if line.startswith("L:")]
        if len(licences) != 1:
            return None
        found.extend(licences)
    return _all_open(found)[0]


def _fdroid_licence(entries: dict[str, str]) -> tuple[str | None, bool]:
    """APKs carry curated SPDX metadata in `index-v2.json` and often bundle dependency notices (`META-INF/LICENSE*`,
    `LICENSE-junit.txt`). Every notice is scanned for closed phrases; only a top-level package licence file counts as
    the APK's own embedded declaration."""
    if any(_has_closed_word(body) for body in entries.values()):
        return None, True
    top_names = {"license", "licence", "copying", "unlicense"}
    top = [body for path, body in entries.items() if "/" not in path and path.lower().rsplit(".", 1)[0] in top_names]
    if not top:
        return None, False
    found = [open_licence(body) for body in top]
    if any(item is None for item in found):
        return None, False
    return _join_and([item for item in found if item]) or None, True


def inspect_tree_licence(tree_path: Path, source: str, p: dict[str, int] = P) -> tuple[str | None, bool]:
    """Return `(open_spdx, declared)` from an unpacked tree; `(None, True)` means explicitly rejected."""
    entries, complete = _read_licence_files(tree_path, source, p["max_tar_extension_bytes"])
    if not complete:
        return None, True
    if source == "debian":
        lic, _ = _all_open(entries.values(), _debian_copyright)
        return lic, True
    if source == "pypi":
        return _pypi_licence(entries)
    if (installed := entries.pop(APK_LICENCE_PATHS.get(source, ""), None)) is not None:
        apk = _apk_licence(installed)
        other, declared = _all_open(entries.values())
        return (_join_and([apk, other or ""]) if apk and (other or not declared) else None), True
    if source == "fdroid":
        return _fdroid_licence(entries)
    return _all_open(entries.values())


def tree_licence(tree_path: Path, source: str, p: dict[str, int] = P) -> str | None:
    """Extract and validate an open SPDX licence from the unpacked tree stream of a package."""
    lic, _ = inspect_tree_licence(tree_path, source, p)
    return lic
