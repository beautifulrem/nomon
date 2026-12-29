"""Contest prose in the public tree and in the artifacts built from it (DOC-06)."""

import hashlib
import html
import importlib
import re
import subprocess
import tomllib
import unicodedata
from pathlib import Path
from zipfile import ZipFile

from pypdf import PdfReader

from tests.test_links import ROOT
from tests.test_pages import stated


def built(root: Path) -> set[Path]:
    # Build outputs can be ignored by Git, including nested pages and captions.
    return {
        path
        for folder in (root / "website" / "dist", root / "paper", root / "media")
        for path in folder.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def artifacts(root: Path) -> set[Path]:
    listed = ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    names = subprocess.check_output(listed, text=True).split("\0")
    public = {name for name in names if name and (root / name).exists()}
    manifest = root / "deploy" / "public.toml"
    if manifest.exists():
        # The public checkout has neither the private selector nor a manifest. There every file counts.
        choose = importlib.import_module("deploy.export").choose
        settings = tomllib.loads(manifest.read_text())
        tree = {name: "100644 " if (root / name).is_file(follow_symlinks=False) else "" for name in public}
        public, wrong = choose(tree, settings["files"])
        held, gone = choose(tree, settings.get("held_back", []))
        assert not wrong + gone, wrong + gone
        public -= held
    return {root / name for name in public | stated(root).keys()} | built(root) | {root / "README.md"}


def content(path: Path) -> str:
    if path.name == "special-gothic.woff2":
        assert (
            hashlib.sha256(path.read_bytes()).hexdigest()
            == "40bb499e2c9d30582eab1c080b0dd54e539247c8a429f2a6f3a561cb78fe559e"
        )
        return (path.parent / "OFL.txt").read_text(encoding="utf-8")
    if path.suffix.lower() in {".deb", ".wasm"}:
        return ""
    if path.suffix.lower() == ".pdf":
        text = "\n".join(page.extract_text() for page in PdfReader(path).pages)
        assert text.strip(), f"{path}: no extractable text"
        return text
    if path.suffix.lower() == ".pptx":
        with ZipFile(path) as deck:
            slides = [name for name in deck.namelist() if name.endswith(".xml")]
            assert any(name.startswith("ppt/slides/") for name in slides), f"{path}: no slides"
            return "\n".join(deck.read(name).decode() for name in slides)
    return path.read_text(encoding="utf-8")


def problems(root: Path, path: Path) -> list[str]:
    name = path.relative_to(root).as_posix()
    # The byte-format tests and vectors use isolated non-ASCII filenames and JSON keys.
    fixtures = name in {"tests/test_formats.py", "tests/test_tree.py"} or name.startswith("vectors/")
    wrong = []
    for number, line in enumerate(content(path).splitlines(), 1):
        if path.suffix.lower() in {".html", ".js", ".json"}:
            line = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), line)
        line = html.unescape(line)
        if line.isascii():
            continue
        if fixtures:
            line = re.sub(r"(?<!\w)[\u00e9\u00fc](?!\w)", "", line)
        if path.suffix.lower() == ".pdf":  # the letters of a formula have code points of their own
            line = re.sub(r"[\u210e\U0001d400-\U0001d7ff]", "", line)
        if any(op in line for op in "$=+-×≤≥"):
            line = re.sub(r"(?<!\w)[\u0391-\u03a9\u03b1-\u03c9](?!\w)", "", line)
        for char in line:
            if not char.isascii() and unicodedata.category(char)[0] in "LM":
                wrong.append(f"{name}:{number}: U+{ord(char):04X} {unicodedata.name(char, 'unknown')}")
                break
    return wrong


def test_contest_text_is_english():
    wrong = [issue for path in sorted(artifacts(ROOT)) for issue in problems(ROOT, path)]
    assert not wrong, "\n".join(wrong)


def test_non_english_text_is_refused(tmp_path):
    for folder, name in [
        ("website", "dist/nested/page.html"),
        ("paper", "section.tex"),
        ("media", "slides/deck.md"),
        ("media", "demo.srt"),
        ("media", "pitch.vtt"),
    ]:
        path = tmp_path / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("An update — 2 × 3 ≤ 6. $α + β$\n")
        assert path in built(tmp_path)
        assert not problems(tmp_path, path)
        for word in (chr(20013), "\u0414", "\u05d0", "\u0644", "\u0915", "\ud55c", "fran\u00e7ais", "\x26#20013;"):
            path.write_text("An update\n" + word)
            assert problems(tmp_path, path)[0].startswith(f"{folder}/{name}:2:")


def test_a_pdf_may_hold_formulas_but_no_other_language(tmp_path, monkeypatch):
    path = tmp_path / "paper.pdf"
    monkeypatch.setitem(problems.__globals__, "content", lambda _: "a gain \U0001d454 of \U0001d6fe\nfran\u00e7ais")
    assert problems(tmp_path, path) == ["paper.pdf:2: U+00E7 LATIN SMALL LETTER C WITH CEDILLA"]
    assert problems(tmp_path, tmp_path / "page.md")[0].startswith("page.md:1: U+1D454")


def test_selection_follows_the_export_and_includes_new_files(tmp_path):
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    (tmp_path / "guide").mkdir()
    (tmp_path / "guide" / "private.txt").touch()
    (tmp_path / "notes.md").touch()
    page = tmp_path / "guide" / "new.txt"
    page.write_text(chr(20013))
    expected = {page, tmp_path / "README.md"}
    assert artifacts(tmp_path) == expected | {tmp_path / "notes.md", tmp_path / "guide" / "private.txt"}
    if (ROOT / "deploy" / "public.toml").exists():
        (tmp_path / "deploy").mkdir()
        (tmp_path / "deploy" / "public.toml").write_text('files = ["guide/"]\nheld_back = ["guide/private.txt"]')
        assert artifacts(tmp_path) == expected
    assert problems(tmp_path, page)[0].startswith("guide/new.txt:1:")
