import concurrent.futures
import hashlib
import os
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

from nomon import bundle as command
from nomon.bundle import IMAGE, NO_ADDRESS, address, bundle
from spec.codes import Refused
from spec.formats import load

HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
ROOT = Path(__file__).parent.parent
SAMPLE = ROOT / "codecs/template"
# Step 3 of the sample's README, word for word.
COPY = [
    "cp -r codecs/template codecs/mine",
    r"perl -pi -e 's/\btemplate\b/mine/g' codecs/mine/Cargo.toml codecs/mine/src/bin/*.rs codecs/mine/tests/*.rs",
]


def git(fork: Path, *command: str) -> None:
    identity = ["-c", "user.name=A miner", "-c", "user.email=miner@example.org", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *identity, *command], cwd=fork, check=True, capture_output=True)


def cargo(fork: Path, *command: str) -> str:
    done = subprocess.run(["cargo", *command], cwd=fork / "codecs", check=False, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout[-2000:] + done.stderr[-2000:]
    return done.stderr


@pytest.fixture(scope="module")
def fork(tmp_path_factory) -> Path:
    """What a miner's clone holds of the codecs: committed, and without an address yet."""
    fork = tmp_path_factory.mktemp("fork")
    # A clone has the tracked sources and none of the SDKs or build outputs.
    paths = subprocess.check_output(["git", "ls-files", "-z", "--", "codecs"], cwd=ROOT, text=True)
    for name in (*paths.rstrip("\0").split("\0"), "LICENSE", "rust-toolchain.toml"):
        (fork / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, fork / name)
    git(fork, "init", "--quiet")
    git(fork, "add", "--all")
    git(fork, "commit", "--quiet", "--message", "the sample")
    return fork


def files(out: Path) -> tuple[dict, dict[str, bytes]]:
    contents = {path.name: path.read_bytes() for path in out.iterdir()}
    return load("manifest", contents.pop("manifest.json"), 65_536), contents


def test_the_sample_becomes_a_bundle(fork):
    manifest, contents = files(bundle(fork / "codecs/template", "nw", HOTKEY))
    sums = {name: {"sha256": hashlib.sha256(c).hexdigest(), "size": len(c)} for name, c in contents.items()}
    assert manifest["files"] == sums
    assert {contents[name][:4] for name in ("pack.wasm", "unpack.wasm")} == {b"\0asm"}
    assert (manifest["name"], manifest["licence"], manifest["domains"]) == ("template", "Apache-2.0", "nw")


def test_a_manifest_that_nobody_would_accept_is_not_written(fork):
    out = bundle(fork / "codecs/template", "nw", HOTKEY)
    with pytest.raises(ValueError, match="domains"):
        bundle(fork / "codecs/template", "wn", HOTKEY)
    # Nor does the bundle of the call before stay, as if it were the answer.
    assert not out.exists()


def test_the_build_command_can_be_replayed_from_a_folder_with_a_space(fork, monkeypatch):
    sample, spaced = fork / "codecs/template", fork / "codecs/my codec"
    known, modules = command.package(sample), command.build(sample, command.WASM)
    # Only the path is new, so the modules of the sample stand in for those of a codec in that folder.
    monkeypatch.setattr(command, "package", lambda _: known)
    monkeypatch.setattr(command, "build", lambda *_: modules)
    spaced.mkdir()
    try:
        manifest, _ = files(bundle(spaced, "w", HOTKEY))
        assert shlex.split(manifest["build"]["command"]) == command.build_command(spaced, "--target", command.WASM)
    finally:
        spaced.rmdir()


def test_a_licence_outside_of_the_repository_is_not_the_licence_of_the_codec(fork):
    inside, outside = fork / "LICENSE", fork.parent / "LICENSE"
    inside.rename(outside)
    try:
        with pytest.raises(ValueError, match="LICENSE"):
            bundle(fork / "codecs/template", "w", HOTKEY, dirty=True)
    finally:
        outside.rename(inside)


def test_the_image_has_the_compiler_of_the_repository():
    toolchain = tomllib.loads((ROOT / "rust-toolchain.toml").read_text())
    assert f"/rust:{toolchain['toolchain']['channel']}@" in IMAGE


@pytest.mark.parametrize(
    ("remote", "expected"),
    [
        ("git@github.com:me/codec.git", "https://github.com/me/codec.git"),
        ("ssh://git@github.com/me/codec.git", "https://github.com/me/codec.git"),
        ("ssh://git@github.com:22/me/codec.git", "https://github.com/me/codec.git"),
        ("https://github.com/me/codec", "https://github.com/me/codec"),
        ("https://github.com:443/me/codec/", "https://github.com/me/codec"),
        ("https://me:a-token@github.com/me/codec.git", "https://github.com/me/codec.git"),
        ("ssh://deploy@git.example.org:2222/repos/codec.git", "https://git.example.org/repos/codec.git"),
        (
            "https://oauth2:secret@gitlab.example.org:8443/group/sub/codec.git",
            "https://gitlab.example.org:8443/group/sub/codec.git",
        ),
        ("git@git.sr.ht:~me/codec", "https://git.sr.ht/~me/codec"),
    ],
)
def test_the_source_has_a_public_address(remote, expected):
    assert address(remote) == expected


@pytest.mark.parametrize(
    "remote",
    [
        "",
        "/home/me/codec",
        "file:///home/me/codec",
        "http://github.com/me/codec",
        "git://github.com/me/codec.git",
        "https://example.invalid/path.git?token=mock",
        "https://github.com/me/codec.git?",
        "https://github.com/me/codec.git#secret",
        "https://github.com/me/codec.git#",
        "ssh://git@github.com/me/codec.git?token=mock",
        "git@github.com:me/codec.git?token=mock",
        "https://localhost/me/codec.git",
        "https://127.0.0.1/me/codec.git",
        "https://[::1]/me/codec.git",
        "https://intranet/me/codec.git",
        "https://source.invalid/me/codec.git",
        "https://github.com/",
        "https://github.com/me/../codec.git",
    ],
)
def test_a_source_that_nobody_can_reach_is_called_so(remote):
    assert address(remote) == NO_ADDRESS


def test_the_manifest_names_the_address_of_the_clone_or_says_that_it_has_none(fork, capsys):
    sample = fork / "codecs/template"
    assert files(bundle(sample, "w", HOTKEY))[0]["source"]["url"] == NO_ADDRESS
    command.main(str(sample), "w", HOTKEY)
    assert "no public address" in capsys.readouterr().out
    git(fork, "remote", "add", "origin", "git@github.com:me/codec.git")
    try:
        origin = "https://github.com/me/codec.git"
        assert files(bundle(sample, "w", HOTKEY))[0]["source"]["url"] == origin
        weights = fork / command.START_PATHS["weights"]
        assert files(bundle(weights, "w", command.START_HOTKEY))[0]["source"]["url"] == origin
        git(fork, "remote", "set-url", "origin", command.START_SOURCE.removesuffix(".git"))
        assert files(bundle(weights, "w", command.START_HOTKEY))[0]["source"]["url"] == command.START_SOURCE
    finally:
        git(fork, "remote", "remove", "origin")


def test_the_address_of_the_guide_is_refused_before_anything_is_built(monkeypatch):
    monkeypatch.setattr(command, "bundle", lambda *_, **__: pytest.fail("built"))
    with pytest.raises(ValueError, match="This is not an SS58 address: 5YourHotkey"):
        command.main("codecs/mine", "n", "5YourHotkey")


def test_what_is_not_committed_is_refused_unless_it_is_a_trial(fork):
    sample, note = fork / "codecs/template", fork / "codecs/template/note"
    note.write_text("not committed")
    try:
        with pytest.raises(ValueError, match="codecs/template/note"):
            bundle(sample, "w", HOTKEY)
        manifest, _ = files(bundle(sample, "w", HOTKEY, dirty=True))
        assert manifest["name"] == "template"
    finally:
        note.unlink()
    bundle(sample, "w", HOTKEY)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda patch: patch.setitem(command.LIMITS, "max_unpacker_bytes", 1000), "B_SIZE"),
        (lambda patch: patch.setitem(command.LIMITS, "max_packer_bytes", 1000), "B_SIZE"),
        (lambda patch: patch.setattr("spec.entries.LICENCES", ["MIT"]), "B_LICENCE"),
    ],
    ids=["large unpacker", "large packer", "licence not on the list"],
)
def test_a_bundle_over_a_limit_is_refused_and_not_left_behind(fork, monkeypatch, change, code):
    out = bundle(fork / "codecs/template", "w", HOTKEY)
    change(monkeypatch)
    with pytest.raises(Refused) as refused:
        bundle(fork / "codecs/template", "w", HOTKEY)
    assert refused.value.code == code
    assert not out.exists()


def test_a_copy_of_the_sample_is_a_codec_of_its_own(fork):
    readme = (SAMPLE / "README.md").read_text()
    for step in COPY:
        assert step in readme
        subprocess.run(step, shell=True, cwd=fork, check=True)
    source = fork / "codecs/mine/src/lib.rs"
    changed = source.read_text().replace("const BLOCK: usize = 16;", "const BLOCK: usize = 32;")
    assert changed != source.read_text()
    source.write_text(changed)

    # The tests of all codecs, the check of the finished modules among them. This also adds the copy to Cargo.lock.
    cargo(fork, "test", "--workspace")
    cargo(fork, "fmt", "--all", "--check")
    git(fork, "add", "--all")
    git(fork, "commit", "--quiet", "--message", "my codec")
    assert "collision" not in cargo(fork, "build", "--release", "--locked", "--target", command.WASM)
    built = fork / "codecs/target" / command.WASM / "release"

    manifest, contents = files(bundle(fork / "codecs/mine", "w", HOTKEY))
    assert manifest["name"] == "mine"
    for side in ("pack", "unpack"):
        assert contents[f"{side}.wasm"] == (built / f"mine-{side}.wasm").read_bytes()
    # The constant belongs to the packer, so that is the module which must differ from the sample's.
    assert contents["pack.wasm"] != (built / "template-pack.wasm").read_bytes()


def test_changes_during_the_build_do_not_enter_a_clean_bundle(tmp_path, fork, monkeypatch):
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "--quiet", "--shared", str(fork), str(clone)], check=True)
    expected_licence = (clone / "LICENSE").read_bytes()
    real_build = command.build
    expected_pack = real_build(clone / "codecs/template", command.WASM)[0].read_bytes()

    def edit_while_building(path: Path, target: str = "") -> tuple[Path, Path]:
        (clone / "LICENSE").write_bytes(expected_licence + b"\nAdded while the build ran.\n")
        lib = clone / "codecs/template/src/lib.rs"
        lib.write_text(lib.read_text().replace("const BLOCK: usize = 16;", "const BLOCK: usize = 32;"))
        return real_build(path, target)

    monkeypatch.setattr(command, "build", edit_while_building)
    manifest, contents = files(bundle(clone / "codecs/template", "w", HOTKEY))
    committed = subprocess.check_output(["git", "show", f"{manifest['source']['commit']}:LICENSE"], cwd=clone)
    assert contents["LICENSE"] == committed == expected_licence
    assert contents["pack.wasm"] == expected_pack


def test_a_failed_write_leaves_neither_partial_bundle_nor_staging_files(fork, monkeypatch):
    sample = fork / "codecs/template"
    out = bundle(sample, "w", HOTKEY)
    real_write = Path.write_bytes

    def fail_on_manifest(self: Path, data: bytes) -> int:
        if self.name == "manifest.json":
            raise OSError("disk full")
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", fail_on_manifest)
    with pytest.raises(OSError, match="disk full"):
        bundle(sample, "w", HOTKEY)
    assert not out.exists()
    leftovers = [p.name for p in out.parent.iterdir() if "template" in p.name and not p.name.endswith(".lock")]
    assert leftovers == []


def test_concurrent_calls_do_not_corrupt_each_others_bundle(tmp_path, fork):
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "--quiet", "--shared", str(fork), str(clone)], check=True)
    sample = clone / "codecs/template"
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(bundle, sample, "w", HOTKEY)
        second = pool.submit(bundle, sample, "nw", HOTKEY)
        out1, out2 = first.result(), second.result()
    assert out1 == out2
    manifest, contents = files(out1)
    assert manifest["domains"] in ("w", "nw")
    assert set(contents) == {"LICENSE", "pack.wasm", "unpack.wasm"}


def test_a_symbolic_link_is_refused_for_licence_and_modules(tmp_path, fork, monkeypatch):
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "--quiet", "--shared", str(fork), str(clone)], check=True)
    sample, licence = clone / "codecs/template", clone / "LICENSE"
    original = licence.read_bytes()

    licence.unlink()
    licence.symlink_to("rust-toolchain.toml")
    git(clone, "add", "LICENSE")
    git(clone, "commit", "--quiet", "--message", "symlinked licence")
    with pytest.raises(ValueError, match="LICENSE"):
        bundle(sample, "w", HOTKEY)

    outside = tmp_path / "outside-licence"
    outside.write_bytes(original)
    licence.unlink()
    licence.symlink_to(outside)
    with pytest.raises(ValueError, match="LICENSE"):
        bundle(sample, "w", HOTKEY, dirty=True)

    licence.unlink()
    licence.write_bytes(original)
    git(clone, "add", "LICENSE")
    git(clone, "commit", "--quiet", "--message", "restore regular licence")
    pack, unpack = command.build(sample, command.WASM)
    linked_pack = tmp_path / "linked-pack.wasm"
    linked_pack.symlink_to(pack)
    with pytest.raises(ValueError, match="regular|symbolic"), monkeypatch.context() as m:
        m.setattr(command, "build", lambda *_: (linked_pack, unpack))
        bundle(sample, "w", HOTKEY, dirty=True)

    outside_target = tmp_path / "outside-target"
    shutil.move(clone / "codecs/target", outside_target)
    (clone / "codecs/target").symlink_to(outside_target)
    with pytest.raises(ValueError, match="regular|symbolic|outside"):
        bundle(sample, "w", HOTKEY, dirty=True)

    (clone / "codecs/target").unlink()
    shutil.move(outside_target, clone / "codecs/target")
    with monkeypatch.context() as m:
        m.setenv("CARGO_BUILD_TARGET_DIR", str(tmp_path / "override-target"))
        assert files(bundle(sample, "w", HOTKEY))[0]["name"] == "template"

    licence.unlink()
    os.mkfifo(licence)
    with pytest.raises(ValueError, match="regular"):
        bundle(sample, "w", HOTKEY, dirty=True)


def test_oversized_files_stop_reading_at_the_limit_before_hashing(tmp_path, fork, monkeypatch):
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "--quiet", "--shared", str(fork), str(clone)], check=True)
    sample = clone / "codecs/template"
    _, unpack = command.build(sample, command.WASM)

    big_pack = tmp_path / "big-pack.wasm"
    big_pack.write_bytes(b"\0asm" + b"\0" * (2 << 20))
    big_inode = big_pack.stat().st_ino
    real_read = os.read
    read_bytes = 0

    def counted_read(fd: int, length: int) -> bytes:
        nonlocal read_bytes
        chunk = real_read(fd, length)
        if os.fstat(fd).st_ino == big_inode:
            read_bytes += len(chunk)
        return chunk

    monkeypatch.setattr(os, "read", counted_read)
    monkeypatch.setitem(command.LIMITS, "max_packer_bytes", 1000)
    monkeypatch.setattr(command, "build", lambda *_: (big_pack, unpack))
    with pytest.raises(Refused) as refused:
        bundle(sample, "w", HOTKEY)
    assert refused.value.code == "B_SIZE"
    assert 1000 < read_bytes <= 1001

    monkeypatch.setitem(command.LIMITS, "max_manifest_bytes", 100)
    with pytest.raises(Refused) as refused:
        bundle(sample, "w", HOTKEY)
    assert refused.value.code == "F_SIZE"


MIT = """\
MIT License

Copyright (c) 2027 A Miner

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
BSD_3 = """\
BSD 3-Clause License

Copyright (c) 2027, A Miner

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

1. Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

2. Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

3. Neither the name of the copyright holder nor the names of its
   contributors may be used to endorse or promote products derived from
   this software without specific prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""


def test_makefile_licence_needs_the_whole_terms():
    apache, end = (ROOT / "LICENSE").read_text(), "END OF TERMS AND CONDITIONS"
    third = BSD_3[BSD_3.index("3. Neither") : BSD_3.index("THIS SOFTWARE")]
    bsd_2 = BSD_3.replace("3-Clause", "2-Clause").replace(third, "")
    known = {
        "Apache-2.0": (apache, apache[: apache.index(end) + len(end)], apache + "\nCopyright 2027 A Miner\n"),
        "MIT": (MIT, MIT.replace("MIT License", "The MIT License (MIT)"), " ".join(MIT.splitlines()[4:]) + "\n"),
        "BSD-2-Clause": (bsd_2, bsd_2.replace("BSD 2-Clause License\n", "")),
        "BSD-3-Clause": (BSD_3, BSD_3.replace("A Miner\n", "A Miner\nAll rights reserved.\n")),
    }
    for name, texts in known.items():
        for text in texts:
            assert command._detect_licence(text.encode(), Path("LICENSE")) == name
    advertising = "3. All advertising materials must display this acknowledgement.\n\n"
    for other in (
        "NOT under the MIT License\n",
        "MIT License\n",
        MIT.replace("free of charge", "for non-commercial use only, free of charge"),
        MIT + "\nThe Software may not be sold.\n",
        "GNU AFFERO GENERAL PUBLIC LICENSE\n\nOne part comes under this text:\n\n" + MIT,
        BSD_3.replace(third, advertising + third),
        apache.replace("royalty-free", "paid"),
        apache + "\nFor non-commercial use only.\n",
        "",
    ):
        with pytest.raises(ValueError, match="SPDX"):
            command._detect_licence(other.encode(), Path("LICENSE"))


@pytest.mark.parametrize("domain", ["android", "native"])
def test_a_clean_start_bundle_does_not_inherit_unpackaged_dependencies(tmp_path, monkeypatch, domain):
    codec = tmp_path / command.START_PATHS[domain]
    codec.mkdir(parents=True)
    shutil.copy(ROOT / "LICENSE", tmp_path)
    (codec / "Makefile").touch()
    (codec / ".gitignore").write_text("deps/\nbuild/\n")
    git(tmp_path, "init", "--quiet")
    git(tmp_path, "add", "LICENSE", "codecs")
    git(tmp_path, "commit", "--quiet", "-m", "codec")
    (codec / "deps").mkdir()
    run = command.run

    def inspect(*args, cwd):
        if args[0] == "make":
            assert cwd != tmp_path and not (cwd / command.START_PATHS[domain] / "deps").exists()
            assert tuple(command.build_command(codec)) == args
            raise RuntimeError("checked snapshot")
        return run(*args, cwd=cwd)

    monkeypatch.setattr(command, "run", inspect)
    with pytest.raises(RuntimeError, match="checked snapshot"):
        bundle(codec, domain[0], HOTKEY)


def test_the_android_start_line_becomes_a_bundle():
    folder = ROOT / command.START_PATHS["android"]
    manifest, contents = files(bundle(folder, "a", HOTKEY, dirty=True))
    assert (manifest["name"], manifest["domains"], manifest["licence"]) == ("android", "a", "Apache-2.0")
    assert manifest["build"]["command"].startswith("make -C codecs/start/android ")
    pinned = dict(line.split()[::-1] for line in (folder / "MODULES.sha256").read_text().splitlines())
    assert {name: hashlib.sha256(contents[name]).hexdigest() for name in pinned} == pinned
    assert contents["LICENSE"] == (ROOT / "LICENSE").read_bytes() + (folder / "NOTICES").read_bytes()


def test_public_build_supports_makefile_codec_and_commit_flag_checks_ancestry(tmp_path, fork, monkeypatch):
    orig_run = command.run
    monkeypatch.setattr(command, "run", lambda *args, **kw: "" if args[0] == "make" else orig_run(*args, **kw))
    pack, unpack = command.build(ROOT / "codecs/start/native", command.WASM)
    assert pack.name == "pack.wasm" and unpack.name == "unpack.wasm"
    native_pack, native_unpack = command.build(ROOT / "codecs/start/native")
    assert native_pack.name == "pack" and native_unpack.name == "unpack"
    monkeypatch.undo()

    # Unknown Makefile folder outside codecs/start/native is not silently treated as Apache-2.0.
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "--quiet", "--shared", str(fork), str(clone)], check=True)
    rogue = clone / "codecs/rogue"
    rogue.mkdir()
    (rogue / "Makefile").write_text("all:\n\t@true\n")
    with pytest.raises((subprocess.CalledProcessError, FileNotFoundError, ValueError)):
        command.package(rogue)
    shutil.rmtree(rogue)

    first = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=clone, text=True).strip()
    (clone / "README-extra.md").write_text("unrelated change\n")
    git(clone, "add", "README-extra.md")
    git(clone, "commit", "--quiet", "--message", "unrelated doc")
    manifest, _ = files(bundle(clone / "codecs/template", "w", HOTKEY, commit=first))
    assert manifest["source"]["commit"] == first

    # Editing the codec after `first` makes `--commit first` fail closed.
    readme = clone / "codecs/template/README.md"
    readme.write_text(readme.read_text() + "\nchanged\n")
    git(clone, "add", "codecs/template/README.md")
    git(clone, "commit", "--quiet", "--message", "edit template")
    with pytest.raises(ValueError, match="differs"):
        bundle(clone / "codecs/template", "w", HOTKEY, commit=first)
    with pytest.raises(ValueError, match="Unknown commit"):
        bundle(clone / "codecs/template", "w", HOTKEY, commit="0" * 40)
