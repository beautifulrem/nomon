"""Starter codec kits in Rust, C, and freestanding Zig (CLI-06).

Each kit builds from a clean copy without other packages and gives the recorded modules, whatever compilers the machine
has. The modules import only from the module `nomon`, export `memory` and `nomon_run`, become a bundle through
`nomon.bundle`, and all three make the same patch from a real package and from weights.
"""

import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from nomon import bundle as bundle_cmd
from nomon import cli, score
from nomon.job import File, find_runner, run_job
from spec.formats import load, tree

ROOT = Path(__file__).resolve().parent.parent
KITS = ("rust", "c", "zig")
HOST_IMPORTS = {"input_len", "read", "write", "output_len", "read_output"}
HOTKEY = "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY"
DEB_PAIR = [ROOT / f"tests/recorded/debian/sniproxy_0.7.0-{n}_arm64.deb" for n in (2, 4)]
RUNNER_DIR = ROOT / "runner"
PROGRAM = RUNNER_DIR / "target/debug/nomon-runner"
ZIG = ROOT / "kits/deps/zig/zig"
NEEDS_RUNNER = pytest.mark.skipif(
    not RUNNER_DIR.is_dir() or (not PROGRAM.exists() and "NOMON_PINNED" not in os.environ),
    reason="run `cargo build` in runner/",
)


class _WasmReader:
    def __init__(self, data: bytes) -> None:
        self.data, self.at = data, 0

    def take(self, count: int) -> bytes:
        end = self.at + count
        assert end <= len(self.data), "truncated Wasm section"
        chunk = self.data[self.at : end]
        self.at = end
        return chunk

    def uleb(self) -> int:
        value = shift = 0
        while True:
            byte = self.take(1)[0]
            value |= (byte & 0x7F) << shift
            if byte < 0x80:
                return value
            shift += 7

    def name(self) -> str:
        return self.take(self.uleb()).decode("utf-8")


def _sections(wasm: bytes) -> dict[int, bytes]:
    assert wasm[:8] == b"\0asm\x01\0\0\0", "not a Wasm v1 module"
    reader, found = _WasmReader(wasm[8:]), {}
    while reader.at < len(reader.data):
        kind = reader.uleb()
        body = reader.take(reader.uleb())
        if kind != 0:
            found[kind] = body
    return found


def _imports(body: bytes) -> list[tuple[str, str, int]]:
    reader = _WasmReader(body)
    items = []
    for _ in range(reader.uleb()):
        mod, field, kind = reader.name(), reader.name(), reader.take(1)[0]
        if kind == 0:
            reader.uleb()
        items.append((mod, field, kind))
    return items


def _exports(body: bytes) -> list[str]:
    reader = _WasmReader(body)
    names = []
    for _ in range(reader.uleb()):
        names.append(reader.name())
        reader.take(1)
        reader.uleb()
    return sorted(names)


def _git(repo: Path, *args: str) -> None:
    identity = ["-c", "user.name=Kit test", "-c", "user.email=kit@example.org", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", *identity, *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture(scope="module")
def kit_bundles(tmp_path_factory) -> dict[str, Path]:
    """Commit each kit into a clean temporary repository and bundle it with `dirty=False`."""
    repo = tmp_path_factory.mktemp("kits-repo")
    for kit in KITS:
        ignore = shutil.ignore_patterns("build", "target")
        shutil.copytree(ROOT / "kits" / kit, repo / "kits" / kit, ignore=ignore)
    shutil.copy(ROOT / "kits/fetch.sh", repo / "kits/fetch.sh")
    shutil.copy(ROOT / "rust-toolchain.toml", repo / "rust-toolchain.toml")
    _git(repo, "init", "--quiet")
    _git(repo, "add", "--all")
    _git(repo, "commit", "--quiet", "--message", "starter kits")
    # Compilers that fail stand first in PATH, so a kit that takes the compiler of the machine does not build.
    fake = tmp_path_factory.mktemp("compilers")
    for name in ("clang", "wasm-ld", "zig"):
        (fake / name).write_text("#!/bin/sh\necho 'the compiler of the machine was used' >&2\nexit 1\n")
        (fake / name).chmod(0o755)
    if not ZIG.exists():  # once for all tests, and not once for each bundle
        subprocess.run([ROOT / "kits/fetch.sh", "zig", ZIG.parent], check=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PATH", f"{fake}:{os.environ['PATH']}")
        patch.setenv("ZIG", str(ZIG))
        return {kit: bundle_cmd.bundle(repo / "kits" / kit, "nw", HOTKEY) for kit in KITS}


def test_every_kit_gives_the_recorded_modules(kit_bundles):
    lines = (ROOT / "kits/MODULES.sha256").read_text().splitlines()
    names = [f"{kit}/{name}.wasm" for kit in sorted(KITS) for name in ("pack", "unpack")]
    built = {f"{kit}/{path.name}": path for kit, out in kit_bundles.items() for path in out.glob("*.wasm")}
    assert lines == [f"{hashlib.sha256(built[name].read_bytes()).hexdigest()}  {name}" for name in names]


def test_the_compiler_of_c_and_zig_is_pinned_for_every_machine_of_ci():
    """The manifest names an image without Zig, so the build command has to bring it, with a hash."""
    script = (ROOT / "kits/fetch.sh").read_text()
    for system in ("Darwin arm64", "Darwin x86_64", "Linux aarch64", "Linux x86_64"):
        assert re.search(rf'"{system}"\) platform=\S+ sha256=[0-9a-f]{{64}} ;;', script), system
    for kit in ("c", "zig"):
        assert "ZIG ?= ../deps/zig/zig\n" in (ROOT / "kits" / kit / "Makefile").read_text()


def test_the_pinned_hashes_are_those_that_the_makers_of_zig_name():
    """From https://ziglang.org/download/index.json, read on 2026-12-28."""
    script = (ROOT / "kits/fetch.sh").read_text()
    assert "https://ziglang.org/download/0.17.1/zig-$platform-0.17.1.tar.xz" in script
    assert dict(re.findall(r"platform=(\S+) sha256=([0-9a-f]{64}) ;;", script)) == {
        "aarch64-macos": "75f1bc7a1e9852f17ec9a0c1895f767c4ec56d46bc8a834920eece1d0359dd8d",
        "x86_64-macos": "9af07b20319fbd0c92ee46ad23e81d6a782b1aaea2cfb8dcbff35f1d2c7ddbb7",
        "aarch64-linux": "a1546d5646eb184437918d6635ca6b762a0e889eac09cef720ee7a1ed3fe7795",
        "x86_64-linux": "3581863e3cbcfd0fce0efc682ce7e9e93da96668a977791d356a26d2a7e9b17a",
    }


def _program(folder: Path, name: str, text: str) -> None:
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(f"#!/bin/sh\n{text}\n")
    (folder / name).chmod(0o755)


def test_the_compiler_that_was_fetched_stays_out_of_the_repository_of_a_miner(tmp_path):
    """Otherwise `git add --all` commits hundreds of megabytes, or the bundle is refused as not committed."""
    (tmp_path / "zig-0").mkdir()
    (tmp_path / "zig-0/zig").write_text("a compiler")
    subprocess.run(["tar", "-cJf", "zig.tar.xz", "zig-0"], cwd=tmp_path, check=True)
    fake, mine = tmp_path / "bin", tmp_path / "mine"
    _program(fake, "curl", f'while [ "$1" != --output ]; do shift; done; cp "{tmp_path}/zig.tar.xz" "$2"')
    system = f'"{os.uname().sysname} {os.uname().machine}"'
    line = next(x for x in (ROOT / "kits/fetch.sh").read_text().splitlines() if system in x)
    _program(fake, "shasum", f"echo '{re.findall('[0-9a-f]{64}', line)[0]}  archive'")
    mine.mkdir()
    _git(mine, "init", "--quiet")
    shutil.copy(ROOT / "kits/fetch.sh", mine)
    _git(mine, "add", "--all")
    _git(mine, "commit", "--quiet", "--message", "kit")
    path = f"{fake}:{os.environ['PATH']}"
    subprocess.run(["./fetch.sh", "zig", "deps/zig"], cwd=mine, env=os.environ | {"PATH": path}, check=True)
    assert (mine / "deps/zig/zig").read_text() == "a compiler"
    _program(fake, "shasum", f"echo '{'0' * 64}  archive'")
    changed = [str(mine / "fetch.sh"), "zig", str(tmp_path / "changed/zig")]
    done = subprocess.run(changed, env=os.environ | {"PATH": path}, capture_output=True, text=True, check=False)
    assert done.returncode == 1 and "wrong hash" in done.stderr
    assert not any((tmp_path / "changed").iterdir()), "nothing of another file may stay"
    assert subprocess.check_output(["git", "status", "--porcelain"], cwd=mine, text=True) == ""


def test_a_machine_without_shasum_hears_that_and_not_of_a_wrong_hash(tmp_path):
    fake, bash = tmp_path / "bin", shutil.which("bash")
    fake.mkdir()
    for name in ("uname", "dirname", "mkdir", "mktemp", "rm", "cut"):
        (fake / name).symlink_to(shutil.which(name) or name)
    _program(fake, "curl", "exit 0")
    done = subprocess.run(
        [str(bash), ROOT / "kits/fetch.sh", "zig", tmp_path / "zig"],
        env={"PATH": str(fake)}, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert done.returncode == 1 and done.stderr == "shasum is missing\n"


def test_the_manifest_of_a_kit_in_c_names_the_licence_of_its_text(tmp_path):
    """A Makefile names no licence, so it is read from the text, and a text that nobody knows is refused."""
    repo = tmp_path / "mine"
    (repo / "c").mkdir(parents=True)
    makefile = "build/%:\n\t@mkdir -p build\n\techo x > $@\nbuild/LICENSE: LICENSE\n\t@mkdir -p build\n\tcp $< $@\n"
    (repo / "c/Makefile").write_text(makefile)
    (repo / ".gitignore").write_text("build/\n")
    _git(repo, "init", "--quiet")
    ours = (ROOT / "LICENSE").read_text()

    def bundled(text: str) -> str:
        (repo / "c/LICENSE").write_text(text)
        _git(repo, "add", "--all")
        _git(repo, "commit", "--quiet", "--message", "kit")
        out = bundle_cmd.bundle(repo / "c", "n", HOTKEY)
        assert (out / "LICENSE").read_text() == text
        return load("manifest", (out / "manifest.json").read_bytes(), 65_536)["licence"]

    assert bundled(f"{ours}\nCopyright 2027 A Miner\n") == "Apache-2.0"
    for other in ("All rights reserved.\n", ours.replace("royalty-free", "paid"), "No Apache License, Version 2.0\n"):
        with pytest.raises(ValueError, match="Cannot identify"):
            bundled(other)


def test_the_check_of_the_repository_refuses_zig_in_another_format(tmp_path):
    shutil.copytree(ROOT / "deploy", tmp_path / "deploy", ignore=shutil.ignore_patterns("__pycache__"))
    _git(tmp_path, "init", "--quiet")
    _program(tmp_path / "kits", "fetch.sh", f'mkdir -p "$2" && ln -s "{ZIG}" "$2/zig"')
    if not ZIG.exists():
        subprocess.run([ROOT / "kits/fetch.sh", "zig", ZIG.parent], check=True)
    for text, code in (("const a = 1;\n", 0), ("const   a=1;\n", 1)):
        (tmp_path / "kits/a.zig").write_text(text)
        done = subprocess.run(["deploy/check.sh", "zig"], cwd=tmp_path, capture_output=True, text=True, check=False)
        assert done.returncode == code, done.stdout + done.stderr


def test_ci_builds_the_kits_again_in_the_image_of_their_manifests():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    assert f'--workdir /source {bundle_cmd.IMAGE} sh -c "$command"' in workflow
    # Each hash of the manifest has to be among those of the second build, and the last job needs all of this.
    asked = '''grep "^$(jq -r --arg name "$name" '.files[$name].sha256' "$manifest") " "$RUNNER_TEMP/hashes"'''
    assert f"for name in pack.wasm unpack.wasm; do\n            {asked}\n          done\n" in workflow
    gate = workflow[workflow.index("\n  gate:\n") :]
    assert "needs: [check, kit]\n    if: always()" in gate and "KITS: ${{ needs.kit.result }}\n" in gate
    assert '\n          [ "$KITS" = success ]\n' in gate


@pytest.mark.parametrize("kit", KITS)
def test_kit_modules_and_bundles_follow_the_abi(kit_bundles, kit):
    out = kit_bundles[kit]
    assert sorted(p.name for p in out.iterdir()) == ["LICENSE", "manifest.json", "pack.wasm", "unpack.wasm"]
    manifest = load("manifest", (out / "manifest.json").read_bytes(), 65_536)
    assert (manifest["licence"], manifest["domains"]) == ("Apache-2.0", "nw")
    for name in ("pack.wasm", "unpack.wasm"):
        wasm = (out / name).read_bytes()
        assert manifest["files"][name] == {"sha256": hashlib.sha256(wasm).hexdigest(), "size": len(wasm)}
        parts = _sections(wasm)
        imports = _imports(parts[2])
        assert imports, f"{kit}/{name} should import nomon host functions"
        for mod, field, kind in imports:
            assert (mod, kind) == ("nomon", 0) and field in HOST_IMPORTS, f"{kit}/{name}: unexpected {mod}.{field}"
        assert _exports(parts[7]) == ["memory", "nomon_run"]


def test_zig_and_rust_sources_stay_freestanding():
    for name in ("nomon.zig", "pack.zig", "unpack.zig"):
        assert '@import("std")' not in (ROOT / "kits/zig" / name).read_text()
    rust_lib = (ROOT / "kits/rust/src/lib.rs").read_text()
    assert "#![no_std]" in rust_lib
    c_make = (ROOT / "kits/c/Makefile").read_text()
    assert "-nostdlib" in c_make and "-ffreestanding" in c_make


@NEEDS_RUNNER
def test_kits_score_identically_on_recorded_deb_and_weights(kit_bundles, monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("NOMON_RUNNER", str(PROGRAM))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(score.tempfile, "tempdir", None)
    extra = [] if sys.platform == "linux" else ["--without-jail"]

    # Recorded Debian package pair.
    deb_rows = {}
    for kit in KITS:
        monkeypatch.setattr(
            cli.sys,
            "argv",
            ["nomon", "score", str(kit_bundles[kit]), *map(str, DEB_PAIR), "--domain", "native", "--json", *extra],
        )
        code = cli.main()
        said = capsys.readouterr()
        assert (code, said.err) == (0, ""), f"{kit}: {said.err}"
        row = load("score", said.out.removesuffix("\n").encode(), 65_536)
        assert row["code"] == "ok", f"{kit}: {row}"
        assert row["output_sha256"] == row["new_tree_sha256"] != row["old_tree_sha256"]
        assert int(row["fuel_pack"]) > 0 and int(row["fuel_unpack"]) > 0
        deb_rows[kit] = row
    assert len({r["patch_sha256"] for r in deb_rows.values()}) == 1
    assert len({r["patch_bytes"] for r in deb_rows.values()}) == 1

    # Weights-style bf16 pair with a localized edit (delta mode beats raw).
    base = bytearray(hashlib.shake_256(b"kit-weights").digest(1 << 18))
    old_file = tmp_path / "old" / "bf16"
    new_file = tmp_path / "new" / "bf16"
    old_file.parent.mkdir()
    new_file.parent.mkdir()
    old_file.write_bytes(base)
    base[100_000:100_016] = b"0123456789abcdef"
    new_file.write_bytes(base)

    weight_rows = {}
    for kit in KITS:
        monkeypatch.setattr(
            cli.sys,
            "argv",
            [
                "nomon",
                "score",
                str(kit_bundles[kit]),
                str(old_file),
                str(new_file),
                "--domain",
                "weights",
                "--json",
                *extra,
            ],
        )
        code = cli.main()
        said = capsys.readouterr()
        assert (code, said.err) == (0, ""), f"{kit}: {said.err}"
        row = load("score", said.out.removesuffix("\n").encode(), 65_536)
        assert row["code"] == "ok" and row["output_sha256"] == row["new_tree_sha256"]
        assert row["patch_bytes"] < row["new_tree_bytes"] // 100
        weight_rows[kit] = row
    assert len({r["patch_sha256"] for r in weight_rows.values()}) == 1


@NEEDS_RUNNER
@pytest.mark.parametrize("kit", KITS)
def test_kits_round_trip_edge_cases_and_reject_bad_patches(kit_bundles, monkeypatch, kit, tmp_path):
    monkeypatch.setenv("NOMON_RUNNER", str(PROGRAM))
    runner = find_runner()
    out_bundle = kit_bundles[kit]
    pack_bytes = (out_bundle / "pack.wasm").read_bytes()
    unpack_bytes = (out_bundle / "unpack.wasm").read_bytes()
    pack_file = tmp_path / f"{kit}-pack.wasm"
    unpack_file = tmp_path / f"{kit}-unpack.wasm"
    pack_file.write_bytes(pack_bytes)
    unpack_file.write_bytes(unpack_bytes)
    pack_ref = File(pack_file, len(pack_bytes), hashlib.sha256(pack_bytes).hexdigest())
    unpack_ref = File(unpack_file, len(unpack_bytes), hashlib.sha256(unpack_bytes).hexdigest())
    limits = {"compile_ms": 60_000, "fuel": str(10**11), "memory": 1 << 28, "wall_ms": 60_000}

    def run_pair(name: str, old: bytes, new: bytes) -> bytes:
        d = tmp_path / name
        d.mkdir(parents=True, exist_ok=True)
        o, n = d / "old", d / "new"
        o.write_bytes(old)
        n.write_bytes(new)
        old_ref = File(o, len(old), hashlib.sha256(old).hexdigest())
        new_ref = File(n, len(new), hashlib.sha256(new).hexdigest())
        packed = run_job(
            runner,
            "pack",
            {"module": pack_ref, "old": old_ref, "second": new_ref},
            limits | {"output": len(new) + 64},
            d / "pack",
            without_jail=True,
        )
        assert packed["code"] == "ok"
        patch_path = d / "pack/out/out"
        patch_bytes = patch_path.read_bytes()
        patch_ref = File(patch_path, len(patch_bytes), hashlib.sha256(patch_bytes).hexdigest())
        unpacked = run_job(
            runner,
            "unpack",
            {"module": unpack_ref, "old": old_ref, "second": patch_ref},
            limits | {"output": len(new)},
            d / "unpack",
            expect=new_ref.sha256,
            without_jail=True,
        )
        assert unpacked["code"] == "ok"
        assert (d / "unpack/out/out").read_bytes() == new
        return patch_bytes

    assert run_pair(f"{kit}-empty", b"", b"") == b"\x00"
    assert run_pair(f"{kit}-raw", b"abc", b"xyz") == b"\x00xyz"
    big = tree({"f": b"A" * 80_000})
    assert run_pair(f"{kit}-same", big, big)[0] == 1
    assert len((tmp_path / f"{kit}-same/pack/out/out").read_bytes()) == 17

    # Damaged patches must fail cleanly with X_TRAP.
    old_ref = File(tmp_path / f"{kit}-raw/old", 3, hashlib.sha256(b"abc").hexdigest())
    for idx, bad in enumerate((b"", b"\x02", b"\x01short", b"\x01" + (5).to_bytes(8, "little") * 2)):
        bp = tmp_path / f"{kit}-bad-{idx}"
        bp.write_bytes(bad)
        bad_ref = File(bp, len(bad), hashlib.sha256(bad).hexdigest())
        res = run_job(
            runner,
            "unpack",
            {"module": unpack_ref, "old": old_ref, "second": bad_ref},
            limits | {"output": 1024},
            tmp_path / f"{kit}-bad-run-{idx}",
            expect=old_ref.sha256,
            without_jail=True,
        )
        assert res["code"] == "X_TRAP"
