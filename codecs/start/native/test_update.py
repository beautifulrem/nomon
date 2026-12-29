"""The start line as a bundle, on a real update of a Debian package, through `nomon score`."""

import os
import subprocess
from pathlib import Path

from nomon import cli
from nomon.bundle import bundle
from spec.formats import load

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PAIR = [ROOT / f"tests/recorded/debian/sniproxy_0.7.0-{n}_arm64.deb" for n in (2, 4)]
HOTKEY = "5FEcjV2ajPK2aeBy6xmQAWqViMX3sD7xixqS46yP8c7L8pHZ"


def test_a_package_comes_back_and_its_patch_is_small(monkeypatch, capsys):
    if "NOMON_RUNNER" not in os.environ:  # as in test_codec.py
        subprocess.run(["cargo", "build", "--locked", "--manifest-path", ROOT / "runner/Cargo.toml"], check=True)
        monkeypatch.setenv("NOMON_RUNNER", str(ROOT / "runner/target/debug/nomon-runner"))
    folder = bundle(HERE, "n", HOTKEY, dirty=True)
    assert {path.name for path in folder.iterdir()} == {"LICENSE", "manifest.json", "pack.wasm", "unpack.wasm"}
    capsys.readouterr()
    monkeypatch.setattr(cli.sys, "argv", ["nomon", "score", str(folder), *map(str, PAIR), "--json"])
    # Without --without-jail: the modules are known as ours by MODULES.sha256.
    assert cli.main() == 0
    row = load("score", capsys.readouterr().out.removesuffix("\n").encode(), 65_536)
    assert (row["domain"], row["output_sha256"]) == ("native", row["new_tree_sha256"])
    # The two packages, two builds of one source, have 41 KB each.
    assert row["patch_bytes"] < 4_000
