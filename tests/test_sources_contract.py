"""Contract tests for task source adapters (docs/engine.md, section 6; TSK-01, TSK-02, TSK-04).

A new adapter (such as huggingface and sn127 in WP-16 or fdroid in WP-47) joins the contract by adding one fixture
builder to `ADAPTERS`. Every contract test runs unchanged against each listed source from recorded responses.
"""

import gzip
import io
import json
import lzma
import re
import socket
import struct
import time
import zipfile
from base64 import b64decode, b64encode
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from hashlib import sha256
from importlib import import_module
from pathlib import Path
from types import ModuleType
from urllib.parse import urlencode

import pytest

from nomon.fetch import Reply as FetchReply
from nomon.sources import containers, firefox, package, record
from nomon.sources import debian as debian_adapter
from nomon.sources import sn127 as sn127_adapter
from nomon.sources.debian import INCOMING, SID
from nomon.sources.fdroid import REPO as FDROID_REPO
from nomon.sources.github import API
from nomon.sources.huggingface import FIELDS as HF_FIELDS
from nomon.sources.huggingface import HUB
from nomon.sources.huggingface import QUERY as HF_QUERY
from nomon.sources.memory import DAY, seconds
from nomon.sources.pypi import INDEX
from nomon.sources.tasks import SOURCES, judge_candidate
from nomon.sources.web import Reply
from spec import formats
from spec.codes import Refused
from spec.params import load
from spec.tasks import project, sample_offset
from tests.conftest import Site
from tests.test_tree import END, deb, entry, item, zipped

P = load("testnet")
FOUR = {"list", "fetch", "verify", "normalise"}
SAMPLE_BLOCK_HASH = "a" * 64


@dataclass(frozen=True)
class AdapterFixture:
    source: str
    adapter: ModuleType
    candidate: dict
    blobs: dict[str, bytes]
    old_tree: bytes
    new_tree: bytes
    old_links: int
    new_links: int
    expected_licence: str | None
    hostile: dict[str, tuple[bytes, str, dict]]
    domain: str = "native"
    fetch_mode: str = "whole"
    expected_old: bytes | None = None
    expected_new: bytes | None = None
    hostile_name: str | None = None
    listed_candidate: dict | None = None


def _deb_package(
    binary: str, body: bytes, copyright_text: str, *, with_links: bool = False
) -> tuple[bytes, bytes, int]:
    files = {
        f"usr/bin/{binary}": body,
        f"usr/share/doc/{binary}/copyright": copyright_text.encode(),
    }
    tar_parts = [
        entry(b"./", kind=b"5"),
        entry(b"./usr/bin/", kind=b"5"),
        entry(f"./usr/bin/{binary}".encode(), body),
        entry(f"./usr/share/doc/{binary}/".encode(), kind=b"5"),
        entry(f"./usr/share/doc/{binary}/copyright".encode(), copyright_text.encode()),
    ]
    links = 0
    if with_links:
        tar_parts.extend(
            [
                entry(f"./usr/bin/{binary}-alias".encode(), kind=b"2"),
                entry(b"./dev/null0", kind=b"3"),
            ]
        )
        links = 2
    tar_parts.append(END)
    return deb(b"data.tar.xz", lzma.compress(b"".join(tar_parts))), formats.tree(files), links


def _wheel_package(dist: str, version: str, body: bytes, metadata_extra: str) -> tuple[bytes, bytes]:
    info = f"{dist}-{version}.dist-info"
    metadata = f"Metadata-Version: 2.4\nName: {dist}\nVersion: {version}\n{metadata_extra}\n"
    record = f"{dist}/mod.so,,\n{info}/METADATA,,\n{info}/WHEEL,,\n{info}/RECORD,,\n"
    wheel_txt = "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: false\nTag: cp313-cp313-manylinux_2_17_aarch64\n"
    files = {
        f"{dist}/mod.so": body,
        f"{info}/METADATA": metadata.encode(),
        f"{info}/WHEEL": wheel_txt.encode(),
        f"{info}/RECORD": record.encode(),
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buf.getvalue(), formats.tree(files)


def _tar_gz_package(stem: str, body: bytes, licence_text: str, *, with_links: bool = False) -> tuple[bytes, bytes, int]:
    files = {
        f"{stem}/bin": body,
        f"{stem}/LICENSE": licence_text.encode(),
    }
    tar_parts = [
        entry(f"{stem}/".encode(), kind=b"5"),
        entry(f"{stem}/bin".encode(), body),
        entry(f"{stem}/LICENSE".encode(), licence_text.encode()),
    ]
    links = 0
    if with_links:
        tar_parts.extend(
            [
                entry(f"{stem}/current".encode(), kind=b"2"),
                entry(f"{stem}/fifo".encode(), kind=b"6"),
            ]
        )
        links = 2
    tar_parts.append(END)
    return gzip.compress(b"".join(tar_parts), mtime=0), formats.tree(files), links


def _zstd_window_bomb() -> bytes:
    # Single-segment frame header asking for a 512 MiB window (above 2**max_window_log = 128 MiB).
    return b"\x28\xb5\x2f\xfd\xe0" + (512 << 20).to_bytes(8, "little") + b"\x01\x00\x00"


def _tar_hostile(
    wrap_raw: Callable[[bytes], bytes], wrap_gz: Callable[[bytes], bytes], wrap_zst: Callable[[bytes], bytes]
) -> dict:
    return {
        "oversized_tree": (wrap_gz(gzip.compress(entry(b"big", b"\0" * 32_768) + END)), "T_SIZE", {"limit": 1024}),
        "overhead_count": (
            wrap_gz(gzip.compress(entry(b"ok", b"1") + bytes(4096))),
            "T_FORMAT",
            {"p": P | {"max_package_overhead_bytes": 2048}},
        ),
        "path_traversal": (wrap_raw(entry(b"../escape", b"x") + END), "T_FORMAT", {}),
        "deep_path": (
            wrap_raw(entry(b"L", b"a/" * 520 + b"f\0", kind=b"L") + entry(b"short", b"x") + END),
            "T_FORMAT",
            {},
        ),
        "window_bomb": (wrap_zst(_zstd_window_bomb()), "T_FORMAT", {}),
    }


def _debian_fixture(site_factory: Callable[[str], Site], tmp_path: Path, monkeypatch) -> AdapterFixture:
    site = site_factory("debian")
    tmp_path.mkdir(parents=True, exist_ok=True)
    since_file = tmp_path / "debian.since.txt"
    year_ago = int(parsedate_to_datetime("Thu, 25 Dec 2025 08:15:53 UTC").timestamp())
    since_file.write_text(f"# {year_ago}\nrtl-ais\n")
    monkeypatch.setattr(debian_adapter, "SINCE", since_file)

    dep5 = (
        "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/\n"
        "Files: *\nCopyright: 2026 Example\nLicense: GPL-2+\n"
    )
    old_pkg, old_tree, old_links = _deb_package("rtl-ais", b"old-arm64-elf" * 40, dep5)
    new_pkg, new_tree, new_links = _deb_package("rtl-ais", b"new-arm64-elf" * 45, dep5, with_links=True)

    archive_txt = (site.recorded / "archive.Packages.txt").read_text()
    incoming_txt = (site.recorded / "incoming.Packages.txt").read_text()
    sources_txt = (site.recorded / "incoming.Sources.txt").read_text()

    def patch_stanza(index_text: str, version: str, blob: bytes) -> str:
        blocks = []
        for para in index_text.strip().split("\n\n"):
            if "Package: rtl-ais\n" in para and f"Version: {version}\n" in para:
                lines = []
                for line in para.splitlines():
                    if line.startswith("Size: "):
                        line = f"Size: {len(blob)}"
                    elif line.startswith("SHA256: "):
                        line = f"SHA256: {sha256(blob).hexdigest()}"
                    lines.append(line)
                para = "\n".join(lines)
            blocks.append(para)
        return "\n\n".join(blocks) + "\n"

    archive_old = patch_stanza(archive_txt, "0.3+git20240507+ds-3+b1", old_pkg)
    incoming_new = patch_stanza(incoming_txt, "0.4-1", new_pkg)

    def publish(suite: str, date_replacement: str | None = None, **indexes: str) -> None:
        name = "archive" if suite == SID else "incoming"
        release = (site.recorded / f"{name}.InRelease.txt").read_text()
        if date_replacement:
            release = release.replace(" 08:15:53 ", date_replacement).replace(" 10:50:40 ", date_replacement)
        for rel_path, key in (("main/binary-arm64/Packages.xz", "Packages"), ("main/source/Sources.xz", "Sources")):
            packed = lzma.compress(indexes.get(key, "").encode())
            digest = sha256(packed).hexdigest()
            head, _, sums = release.partition("SHA256:\n")
            lines = [f" {digest} {len(packed)} {rel_path}" if ln.endswith(rel_path) else ln for ln in sums.split("\n")]
            release = f"{head}SHA256:\n" + "\n".join(lines)
            site.pages[f"{suite}/{rel_path.rpartition('/')[0]}/by-hash/SHA256/{digest}"] = packed
        site.pages[f"{suite}/InRelease"] = release.encode()

    publish(SID, Packages=archive_old)
    publish(INCOMING)
    assert site.run() == []

    publish(INCOMING, Packages=incoming_new, Sources=sources_txt)
    assert site.run(15) == []

    merged = {p.split("\n")[0]: p for p in archive_old.strip().split("\n\n")}
    merged |= {p.split("\n")[0]: p for p in incoming_new.strip().split("\n\n") if "-dbgsym" not in p}
    publish(SID, " 14:15:00 ", Packages="\n\n".join(merged.values()) + "\n")
    rows = site.run(180)
    candidate = next(r for r in rows if r["name"] == "rtl-ais")

    hostile = _tar_hostile(
        lambda data: deb(b"data.tar", data),
        lambda data: deb(b"data.tar.gz", data),
        lambda data: deb(b"data.tar.zst", data),
    )
    blobs = {
        candidate["old_files"][0][0]: old_pkg,
        candidate["new_files"][0][0]: new_pkg,
    }
    return AdapterFixture(
        source="debian",
        adapter=import_module("nomon.sources.debian"),
        candidate=candidate,
        blobs=blobs,
        old_tree=old_tree,
        new_tree=new_tree,
        old_links=old_links,
        new_links=new_links,
        expected_licence="GPL-2.0-or-later",
        hostile=hostile,
    )


def _pypi_fixture(site_factory: Callable[[str], Site], tmp_path: Path, monkeypatch) -> AdapterFixture:
    site = site_factory("pypi")
    site.now = seconds("2026-12-24T10:36:00Z")
    replies = json.loads((site.recorded / "replies.json").read_text())
    old_pkg, old_tree = _wheel_package(
        "motrixsim_core", "1.1.0", b"old-wheel-so" * 40, "License-Expression: Apache-2.0"
    )
    new_pkg, new_tree = _wheel_package(
        "motrixsim_core", "1.1.1", b"new-wheel-so" * 45, "License-Expression: Apache-2.0"
    )

    pages = deepcopy(replies["pages"])
    for file in pages["motrixsim-core"]["files"]:
        if file["filename"] == "motrixsim_core-1.1.0-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl":
            file["size"] = len(old_pkg)
            file["hashes"]["sha256"] = sha256(old_pkg).hexdigest()
        elif file["filename"] == "motrixsim_core-1.1.1-cp313-cp313-manylinux_2_17_aarch64.manylinux2014_aarch64.whl":
            file["size"] = len(new_pkg)
            file["hashes"]["sha256"] = sha256(new_pkg).hexdigest()

    for name, page in pages.items():
        site.pages[f"{INDEX}{name}/"] = page
    for release, reply in replies["releases"].items():
        site.pages[f"https://pypi.org/pypi/{release.replace(' ', '/')}/json"] = reply
    site.pages[INDEX] = {
        "meta": {"_last-serial": replies["before"], "api-version": "1.4"},
        "projects": [{**proj, "_last-serial": 1} for proj in replies["index"]["projects"]],
    }
    assert site.run() == []
    site.pages[INDEX] = replies["index"]
    rows = site.run(80)
    candidate = next(r for r in rows if r["name"] == "motrixsim-core")

    symlink_zip = zipped(item(b"link", b"target", attributes=(0o120777 << 16)))
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("bomb.bin", b"\0" * 65_536)
    hostile = {
        "oversized_tree": (bomb_buf.getvalue(), "T_SIZE", {"limit": 1024}),
        "overhead_count": (
            zipped(*(item(f"f{i}".encode(), b"x", method=0) for i in range(40))),
            "T_FORMAT",
            {"p": P | {"max_package_overhead_bytes": 1024}},
        ),
        "path_traversal": (zipped(item(b"../escape.py", b"1", method=0)), "T_FORMAT", {}),
        "deep_path": (zipped(item((b"d/" * 520) + b"x.py", b"1", method=0)), "T_FORMAT", {}),
        "symlink_refused": (symlink_zip, "T_FORMAT", {}),
    }
    blobs = {
        candidate["old_files"][0][0]: old_pkg,
        candidate["new_files"][0][0]: new_pkg,
    }
    return AdapterFixture(
        source="pypi",
        adapter=import_module("nomon.sources.pypi"),
        candidate=candidate,
        blobs=blobs,
        old_tree=old_tree,
        new_tree=new_tree,
        old_links=0,
        new_links=0,
        expected_licence="Apache-2.0",
        hostile=hostile,
    )


def _github_fixture(site_factory: Callable[[str], Site], tmp_path: Path, monkeypatch) -> AdapterFixture:
    site = site_factory("github")
    replies = deepcopy(json.loads((site.recorded / "replies.json").read_text()))
    apache_text = "Apache License\nVersion 2.0, January 2004\nhttp://www.apache.org/licenses/\n"
    old_pkg, old_tree, old_links = _tar_gz_package("prometheus-3.16.0.linux-arm64", b"prom-old" * 50, apache_text)
    new_pkg, new_tree, new_links = _tar_gz_package(
        "prometheus-3.17.0.linux-arm64", b"prom-new" * 55, apache_text, with_links=True
    )

    by_tag = {rel["tag_name"]: rel for rel in replies["prometheus/prometheus"]["releases"]}
    for tag, blob in (("v3.16.0", old_pkg), ("v3.17.0", new_pkg)):
        asset = next(a for a in by_tag[tag]["assets"] if "linux-arm64" in a["name"])
        asset["size"] = len(blob)
        asset["digest"] = f"sha256:{sha256(blob).hexdigest()}"

    for repo, data in replies.items():
        site.pages[f"{API}/{repo}"] = data["repository"]
        site.pages[f"{API}/{repo}/releases?per_page=15"] = []
    site.pages[f"{API}/prometheus/prometheus/releases?per_page=15"] = [by_tag["v3.16.0"]]
    assert site.run() == []
    site.pages[f"{API}/prometheus/prometheus/releases?per_page=15"] = [by_tag["v3.17.0"], by_tag["v3.16.0"]]
    (candidate,) = site.run(60)

    hostile = _tar_hostile(gzip.compress, lambda data: data, lambda data: data)
    blobs = {
        candidate["old_files"][0][0]: old_pkg,
        candidate["new_files"][0][0]: new_pkg,
    }
    return AdapterFixture(
        source="github",
        adapter=import_module("nomon.sources.github"),
        candidate=candidate,
        blobs=blobs,
        old_tree=old_tree,
        new_tree=new_tree,
        old_links=old_links,
        new_links=new_links,
        expected_licence="Apache-2.0",
        hostile=hostile,
    )


def _planned_site(site_factory, monkeypatch, source, **overrides):
    terms_of = record.terms_of
    terms = terms_of(source, planned=True) | overrides
    monkeypatch.setattr(
        record, "terms_of", lambda name, **options: terms if name == source else terms_of(name, **options)
    )
    return site_factory(source)


def _firefox_fixture(site_factory: Callable[[str], Site], tmp_path: Path, monkeypatch) -> AdapterFixture:
    fixture = json.loads((site_factory("firefox").recorded / "releases.json").read_text())
    keyring = {"keyring": "fixture-key.txt", "fingerprint": fixture["fingerprint"]}
    tmp_path.mkdir()
    (tmp_path / keyring["keyring"]).write_text(fixture["keyring"])
    monkeypatch.setattr(firefox, "_SOURCES", tmp_path)
    site = _planned_site(site_factory, monkeypatch, "firefox", signing=keyring)
    major, stability = (f"{firefox.HISTORY}{kind}_releases.json" for kind in ("major", "stability"))
    site.pages[major], site.pages[stability] = {"161.0": "2026-12-01"}, {"162.0.1": "2026-12-15"}
    assert site.run() == []
    site.pages[stability] |= {"162.0.2": "2026-12-21", "162.0.1esr": "2026-12-16"}

    packages, expected, links = {}, [], []
    for tag, day, body in (("162.0.1", "15", b"old firefox"), ("162.0.2", "21", b"new firefox")):
        source = f"{firefox.ARCHIVE}{tag}/"
        name = f"{firefox.VARIANT}/firefox-{tag}"
        path = name + ".tar.xz"
        has_link = day == "21"
        _, canonical, count = _tar_gz_package("firefox", body, "MPL-2.0", with_links=has_link)
        release = fixture["releases"][tag]
        archive = b64decode(release["blob"])
        site.pages[source + "SHA256SUMS"] = release["sums"].encode()
        site.pages[source + "SHA256SUMS.asc"] = release["signature"].encode()
        site.pages[source + name + ".sbom.json"] = {
            "metadata": {
                "component": {"name": "Firefox", "version": tag, "licenses": [{"license": {"id": "MPL-2.0"}}]},
                "timestamp": f"2026-12-{day}T01:00:00Z",
            }
        }
        url = source + path
        site.pages[url] = Reply(
            url,
            200,
            {
                "content-length": str(len(archive)),
                "last-modified": f"{day} Dec 2026 12:00:00 GMT",
            },
            b"",
            0,
        )
        packages[url] = archive
        expected.append(canonical)
        links.append(count)
    (row,) = site.run(120)
    hostile = _tar_hostile(lzma.compress, lambda data: data, lambda data: data)
    return AdapterFixture(
        "firefox",
        firefox,
        row,
        packages,
        expected[0],
        expected[1],
        links[0],
        links[1],
        "MPL-2.0",
        hostile,
    )


def _containers_fixture(site_factory: Callable[[str], Site], tmp_path: Path, monkeypatch) -> AdapterFixture:
    terms = record.terms_of("containers", planned=True)
    site = _planned_site(site_factory, monkeypatch, "containers", projects={"busybox": terms["projects"]["busybox"]})
    base = f"{containers.REGISTRY}/busybox"
    tags_url = f"{containers.HUB}/busybox/tags?page_size=100&name=musl"
    site.pages[containers._auth_url("busybox")] = {"token": "fixture.pull-token"}
    packages, tags, expected, links = {}, [], [], []
    for tag, day, body in (("1.36.1-musl", "10", b"old busybox"), ("1.38.0-musl", "15", b"new busybox")):
        gz, canonical, count = _tar_gz_package("busybox", body, "GPL-2.0-only", with_links=day == "15")
        blob = "sha256:" + sha256(gz).hexdigest()
        manifest = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": containers.MANIFESTS[0],
                "layers": [
                    {"mediaType": "application/vnd.oci.image.layer.v1.tar+gzip", "digest": blob, "size": len(gz)}
                ],
            }
        ).encode()
        manifest_digest = "sha256:" + sha256(manifest).hexdigest()
        pushed = f"2026-12-{day}T12:00:00Z"
        tags.append(
            {
                "name": tag,
                "tag_last_pushed": pushed,
                "images": [
                    {"os": "linux", "architecture": "amd64", "digest": "sha256:" + "a" * 64},
                    {
                        "os": "linux",
                        "architecture": "arm64",
                        "variant": "v8",
                        "digest": manifest_digest,
                        "last_pushed": f"2026-12-{day}T06:00:00Z",
                    },
                ],
            }
        )
        site.pages[f"{base}/manifests/{manifest_digest}"] = manifest
        packages[f"{base}/blobs/{blob}"] = gz
        expected.append(canonical)
        links.append(count)
    site.pages[tags_url] = {"results": tags[:1]}
    assert site.run() == []
    site.pages[tags_url] = {"results": tags}
    (row,) = site.run(120)
    hostile = _tar_hostile(lambda data: data, lambda data: data, lambda data: data)
    return AdapterFixture(
        "containers",
        containers,
        row,
        packages,
        expected[0],
        expected[1],
        links[0],
        links[1],
        "GPL-2.0-only",
        hostile,
    )


def _safetensors_blob(tensors: dict[str, tuple[str, list[int], bytes]]) -> bytes:
    header: dict[str, object] = {}
    body = bytearray()
    for name, (dtype, shape, data) in tensors.items():
        start = len(body)
        body.extend(data)
        header[name] = {"dtype": dtype, "shape": shape, "data_offsets": [start, len(body)]}
    raw = json.dumps(header, separators=(",", ":")).encode()
    return struct.pack("<Q", len(raw)) + raw + bytes(body)


def _weights_contract_sample(
    source: str, candidate: dict
) -> tuple[dict, dict[str, bytes], bytes, bytes, bytes, bytes, dict]:
    sample_len = P["sample_bytes"]
    half = sample_len // 2 + 256
    old_a = bytes((i * 7 + 3) % 256 for i in range(half))
    old_b = bytes((i * 11 + 5) % 256 for i in range(half))
    new_a = bytes((i * 7 + 4) % 256 for i in range(half))
    new_b = bytes((i * 11 + 6) % 256 for i in range(half))
    old_f32 = b"\x00\x00\x80\x3f" * 64
    new_f32 = b"\x00\x00\x00\x40" * 64
    old_blob = _safetensors_blob(
        {
            "model.layer.a": ("BF16", [half // 2], old_a),
            "layer.b": ("BF16", [half // 2], old_b),
            "model.small": ("F32", [64], old_f32),
        }
    )
    new_blob = _safetensors_blob(
        {
            "layer.a": ("BF16", [half // 2], new_a),
            "model.layer.b": ("BF16", [half // 2], new_b),
            "small": ("F32", [64], new_f32),
        }
    )
    proj = project(source, candidate["name"], candidate.get("addresses") or [])
    old_stream, new_stream = old_a + old_b, new_a + new_b
    offset = sample_offset(SAMPLE_BLOCK_HASH, proj, candidate["version_new"], len(old_stream), P)
    old_sample = old_stream[offset : offset + sample_len]
    new_sample = new_stream[offset : offset + sample_len]

    old_url = candidate["old_files"][0][0]
    new_url = candidate["new_files"][0][0]
    blobs = {old_url: old_blob, new_url: new_blob}
    row = deepcopy(candidate) | {
        "block_hash": SAMPLE_BLOCK_HASH,
        "old_files": [[old_url, len(old_blob), sha256(old_blob).hexdigest(), "stated"]],
        "new_files": [[new_url, len(new_blob), sha256(new_blob).hexdigest(), "stated"]],
    }
    hostile = {
        "oversized_tree": (b"\x01\x02" * 1024, "T_SIZE", {"limit": 1024}),
        "unaligned_bf16": (b"\x01\x02\x03", "T_FORMAT", {}),
        "empty_sample": (b"", "T_SIZE", {}),
    }
    return (
        row,
        blobs,
        old_sample,
        new_sample,
        formats.tree({"bf16": old_sample}),
        formats.tree({"bf16": new_sample}),
        hostile,
    )


def _huggingface_fixture(site_factory: Callable[[str], Site], tmp_path: Path, monkeypatch) -> AdapterFixture:
    site = site_factory("huggingface")
    replies = json.loads((site.recorded / "replies.json").read_text())
    models = replies["list"]
    good, base = "example-one/silas-embedding-0.6b", "Qwen/Qwen3-Embedding-0.6B"
    list_url = f"{HUB}/api/models?{urlencode(HF_QUERY, doseq=True)}"

    def publish(name: str) -> None:
        model = next((m for m in models if m["id"] == name), None) or replies[f"model {name}"]
        tree_url = f"{HUB}/api/models/{name}/tree/{model['sha']}?recursive=true&expand=true"
        site.pages[tree_url] = replies[f"tree {name}"]
        site.pages[f"{HUB}/api/models/{name}?{urlencode({'expand': HF_FIELDS}, doseq=True)}"] = model

    for name in (good, base, "example-two/FinAI", "Qwen/Qwen3-0.6B-Base"):
        publish(name)
    for owner in ("example-one", "example-two"):
        oldest = urlencode({"author": owner, "sort": "createdAt", "direction": 1, "limit": 1})
        site.pages[f"{HUB}/api/models?{oldest}"] = replies[f"account {owner}"]
    site.pages[list_url] = [{**models[-1], "id": "example/old", "lastModified": "2026-12-24T05:00:00.000Z"}]
    assert site.run() == []
    site.pages[list_url] = models
    (candidate,) = site.run(120)

    row, blobs, old_sample, new_sample, old_tree, new_tree, hostile = _weights_contract_sample("huggingface", candidate)
    return AdapterFixture(
        source="huggingface",
        adapter=import_module("nomon.sources.huggingface"),
        candidate=row,
        blobs=blobs,
        old_tree=old_tree,
        new_tree=new_tree,
        old_links=0,
        new_links=0,
        expected_licence=None,
        hostile=hostile,
        domain="weights",
        fetch_mode="sample",
        expected_old=old_sample,
        expected_new=new_sample,
        hostile_name="bf16",
        listed_candidate=deepcopy(candidate),
    )


def _sn127_fixture(site_factory: Callable[[str], Site], tmp_path: Path, monkeypatch) -> AdapterFixture:
    site = site_factory("sn127")
    replies = json.loads((site.recorded / "replies.json").read_text())
    values = dict(replies["changes"])
    lite = "1bf1c7da6ffddaa03ba8600d9aca38c4bf63039d2bce7e5eaf811bcf61537e4d"

    def chain(headers, data):
        question = json.loads(data)
        if question["method"] == "state_getKeysPaged":
            result = [key for key in values if key.startswith(sn127_adapter.COMMITMENTS)]
        else:
            result = [{"block": "0x0", "changes": [[key, values.get(key)] for key in question["params"][0]]}]
        return {"jsonrpc": "2.0", "id": 1, "result": result}

    site.pages[sn127_adapter.CHAIN] = chain
    for key, reply in replies.items():
        kind, _, name = key.partition(" ")
        if kind == "tree":
            revision = dict(sn127_adapter.FIXED["parents"].values()).get(name) or replies[f"model {name}"]["sha"]
            site.pages[f"{HUB}/api/models/{name}/tree/{revision}?recursive=true&expand=true"] = reply
        if kind == "model":
            revision = dict(sn127_adapter.FIXED["parents"].values()).get(name) or reply["sha"]
            site.pages[f"{HUB}/api/models/{name}?{urlencode({'expand': HF_FIELDS}, doseq=True)}"] = reply
            site.pages[
                f"{HUB}/api/models/{name}/revision/{revision}?{urlencode({'expand': HF_FIELDS}, doseq=True)}"
            ] = reply
    site.pages[sn127_adapter.ACCEPTED] = {"as_of": 1, "tiers": [{"pool": "d3-lite", "intake": {"graded": ["0" * 64]}}]}
    assert site.run() == []
    site.pages[sn127_adapter.ACCEPTED] = {
        "as_of": 2,
        "tiers": [{"pool": "d3-lite", "intake": {"graded": ["0" * 64, lite]}}],
    }
    (candidate,) = site.run(60)

    row, blobs, old_sample, new_sample, old_tree, new_tree, hostile = _weights_contract_sample("sn127", candidate)
    return AdapterFixture(
        source="sn127",
        adapter=import_module("nomon.sources.sn127"),
        candidate=row,
        blobs=blobs,
        old_tree=old_tree,
        new_tree=new_tree,
        old_links=0,
        new_links=0,
        expected_licence=None,
        hostile=hostile,
        domain="weights",
        fetch_mode="sample",
        expected_old=old_sample,
        expected_new=new_sample,
        hostile_name="bf16",
        listed_candidate=deepcopy(candidate),
    )


def _apk_package(dex_body: bytes, licence_text: str) -> tuple[bytes, bytes]:
    files = {
        "AndroidManifest.xml": b"\x03\x00\x08\x00manifest",
        "LICENSE": licence_text.encode(),
        "classes.dex": dex_body,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buf.getvalue(), formats.tree(files)


def _fdroid_fixture(site_factory: Callable[[str], Site], tmp_path: Path, monkeypatch) -> AdapterFixture:
    site = site_factory("fdroid")
    index = json.loads((site.recorded / "index-v2.json").read_text())
    gpl_text = (
        "GNU GENERAL PUBLIC LICENSE\n"
        "Version 3, 29 June 2007\n"
        "either version 3 of the License, or (at your option) any later version.\n"
    )
    old_pkg, old_tree = _apk_package(b"dex\n039\0" + b"old-dex" * 40, gpl_text)
    new_pkg, new_tree = _apk_package(b"dex\n039\0" + b"new-dex" * 45, gpl_text)

    for ver in index["packages"]["app.fluffy"]["versions"].values():
        if ver["file"]["name"] == "/app.fluffy_1040.apk":
            ver["file"]["size"] = len(old_pkg)
            ver["file"]["sha256"] = sha256(old_pkg).hexdigest()
        elif ver["file"]["name"] == "/app.fluffy_1050.apk":
            ver["file"]["size"] = len(new_pkg)
            ver["file"]["sha256"] = sha256(new_pkg).hexdigest()

    def publish(doc: dict, timestamp: int) -> None:
        body = json.dumps(doc).encode()
        entry_doc = {"timestamp": timestamp, "index": {"name": "/index-v2.json", "sha256": sha256(body).hexdigest()}}
        entry_bytes = json.dumps(entry_doc).encode()
        digest_b64 = b64encode(sha256(entry_bytes).digest()).decode()
        manifest = f"Manifest-Version: 1.0\r\n\r\nName: entry.json\r\nSHA-256-Digest: {digest_b64}\r\n\r\n"
        jar = io.BytesIO()
        with zipfile.ZipFile(jar, "w") as zf:
            zf.writestr("META-INF/MANIFEST.MF", manifest)
            zf.writestr("entry.json", entry_bytes)
        site.pages |= {f"{FDROID_REPO}/entry.jar": jar.getvalue(), f"{FDROID_REPO}/index-v2.json": body}

    before = deepcopy(index)
    for app in before["packages"].values():
        app["versions"] = {k: v for k, v in app["versions"].items() if v["added"] != 1798043881378}
    publish(before, 1797797630992)
    assert site.run() == []
    publish(index, 1798048593533)
    rows = site.run(30)
    candidate = next(r for r in rows if r["name"] == "app.fluffy")

    symlink_zip = zipped(item(b"link", b"target", attributes=(0o120777 << 16)))
    bomb_buf = io.BytesIO()
    with zipfile.ZipFile(bomb_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("classes.dex", b"\0" * 65_536)
    hostile = {
        "oversized_tree": (bomb_buf.getvalue(), "T_SIZE", {"limit": 1024}),
        "overhead_count": (
            zipped(*(item(f"f{i}".encode(), b"x", method=0) for i in range(40))),
            "T_FORMAT",
            {"p": P | {"max_package_overhead_bytes": 1024}},
        ),
        "path_traversal": (zipped(item(b"../escape.dex", b"1", method=0)), "T_FORMAT", {}),
        "deep_path": (zipped(item((b"d/" * 520) + b"x.dex", b"1", method=0)), "T_FORMAT", {}),
        "symlink_refused": (symlink_zip, "T_FORMAT", {}),
    }
    blobs = {
        candidate["old_files"][0][0]: old_pkg,
        candidate["new_files"][0][0]: new_pkg,
    }
    return AdapterFixture(
        source="fdroid",
        domain="android",
        adapter=import_module("nomon.sources.fdroid"),
        candidate=candidate,
        blobs=blobs,
        old_tree=old_tree,
        new_tree=new_tree,
        old_links=0,
        new_links=0,
        expected_licence="GPL-3.0-or-later",
        hostile=hostile,
    )


ADAPTERS: dict[str, Callable[..., AdapterFixture]] = {
    "containers": _containers_fixture,
    "debian": _debian_fixture,
    "fdroid": _fdroid_fixture,
    "firefox": _firefox_fixture,
    "github": _github_fixture,
    "huggingface": _huggingface_fixture,
    "pypi": _pypi_fixture,
    "sn127": _sn127_fixture,
}


def _fake_downloader(blobs: dict[str, bytes]) -> tuple[Callable, list[tuple[str, int, str | None]]]:
    """Streaming stand-in for nomon.fetch.download that enforces size caps, Range slices and atomic writes."""
    calls: list[tuple[str, int, str | None]] = []

    def get(
        address: str,
        path: Path,
        size: int,
        deadline: float,
        p: dict[str, int],
        sha256_expected: str | None = None,
        headers: dict[str, str] | None = None,
    ) -> FetchReply:
        assert deadline > time.monotonic()
        range_hdr = (headers or {}).get("Range") or (headers or {}).get("range")
        calls.append((address, size, range_hdr))
        if address not in blobs:
            raise Refused("F_UNREACHABLE", "status 404")
        body = blobs[address]
        if range_hdr:
            match = re.fullmatch(r"bytes=(\d+)-(\d+)", range_hdr)
            assert match is not None
            start, end = int(match[1]), int(match[2])
            if start >= len(body) or end >= len(body) or end < start:
                raise Refused("F_UNREACHABLE", f"status 416 for {range_hdr}")
            body = body[start : end + 1]
        if len(body) > size:
            raise Refused("F_SIZE", f"more than {size} bytes")
        if range_hdr and len(body) < size:
            raise Refused("F_UNREACHABLE", f"{len(body)} of {size} bytes")
        digest = sha256(body).hexdigest()
        if sha256_expected not in (None, digest):
            raise Refused("F_HASH", digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        return FetchReply(address, None, None, len(body), digest)

    return get, calls


@pytest.fixture
def case(request, site, tmp_path, monkeypatch) -> AdapterFixture:
    return ADAPTERS[request.param](site, tmp_path / "fixture", monkeypatch)


@pytest.mark.parametrize("source", sorted(ADAPTERS))
def test_adapter_has_exactly_the_four_functions_and_no_others(source):
    adapter = import_module(f"nomon.sources.{source}")
    public_callables = {name for name, obj in vars(adapter).items() if not name.startswith("_") and callable(obj)}
    assert public_callables == FOUR
    assert set(getattr(adapter, "__all__", ())) == FOUR


@pytest.mark.parametrize("case", sorted(ADAPTERS), indirect=True)
def test_list_from_recorded_responses_gives_a_complete_candidate(case: AdapterFixture):
    row = case.listed_candidate or case.candidate
    assert row["source"] == case.source
    assert row["domain"] == case.domain
    assert row["name"] and isinstance(row["addresses"], list)
    assert row["version_old"] and row["version_new"] and row["version_old"] != row["version_new"]
    if case.domain == "weights":
        assert len(row["old_files"]) >= 1 and len(row["new_files"]) >= 1
        for side in ("old_files", "new_files"):
            for url, size, digest, how in row[side]:
                assert url.startswith(f"{HUB}/") and size > 0 and len(digest) == 64 and how == "stated"
    else:
        assert len(row["old_files"]) == 1 and len(row["new_files"]) == 1
    assert row["published"] > 0 and row["published_from"]
    assert row["first_seen"] > 0
    assert row["project_since"] is not None and row["project_since"] < row["published"] - 90 * DAY


@pytest.mark.parametrize("case", ["containers", "firefox"], indirect=True)
def test_build_or_push_before_cutoff_refuses_a_later_publication(case: AdapterFixture, monkeypatch):
    row = case.candidate
    monkeypatch.setitem(SOURCES, "native", [*SOURCES["native"], case.source])
    if case.source == "firefox":
        assert row["trace"] == seconds("2026-12-21T01:00:00Z")
        assert judge_candidate(row, seconds("2026-12-21T00:30:00Z"))["version_new"] == row["version_new"]
    assert row["trace"] < min(row["first_seen"], row["published"])
    assert judge_candidate(row, row["trace"] - 1)["version_new"] == row["version_new"]
    with pytest.raises(Refused) as exc:
        judge_candidate(row, row["trace"])
    assert exc.value.code == "T_EARLY"


@pytest.mark.parametrize("case", sorted(ADAPTERS), indirect=True)
def test_fetch_streams_both_files_to_disk_under_a_size_limit(case: AdapterFixture, tmp_path: Path):
    get, calls = _fake_downloader(case.blobs)
    folder = tmp_path / "work"
    folder.mkdir()
    marker = folder / "keep"
    marker.write_text("unrelated")
    files = case.adapter.fetch(case.candidate, folder, p=P, get=get)
    assert marker.read_text() == "unrelated"
    if case.fetch_mode == "whole":
        assert files["old"].read_bytes() == case.blobs[case.candidate["old_files"][0][0]]
        assert files["new"].read_bytes() == case.blobs[case.candidate["new_files"][0][0]]
        assert [limit for _, limit, _ in calls] == [
            case.candidate["old_files"][0][1],
            case.candidate["new_files"][0][1],
        ]

        # A server sending more bytes than stated is refused as T_GONE and leaves no file.
        grown = dict(case.blobs)
        new_url = case.candidate["new_files"][0][0]
        grown[new_url] = grown[new_url] + b"!"
        get_grown, _ = _fake_downloader(grown)
        with pytest.raises(Refused) as exc:
            case.adapter.fetch(case.candidate, tmp_path / "grown", p=P, get=get_grown)
        assert exc.value.code == "T_GONE"

        # A stated size above max_task_bytes + max_package_overhead_bytes is refused as T_SIZE before downloading.
        huge_row = deepcopy(case.candidate)
        huge_row["new_files"][0][1] = P["max_task_bytes"] + P["max_package_overhead_bytes"] + 1
        get_unused, unused_calls = _fake_downloader(case.blobs)
        with pytest.raises(Refused) as exc:
            case.adapter.fetch(huge_row, tmp_path / "huge", p=P, get=get_unused)
        assert exc.value.code == "T_SIZE" and unused_calls == []
        # So is a pair whose two packages together cannot fit, though each of them alone could.
        for key in ("old_files", "new_files"):
            huge_row[key][0][1] = P["max_task_bytes"] // 2 + P["max_package_overhead_bytes"] + 1
        with pytest.raises(Refused) as exc:
            case.adapter.fetch(huge_row, tmp_path / "pair", p=P, get=get_unused)
        assert exc.value.code == "T_SIZE" and unused_calls == []
    else:
        assert files["old"].read_bytes() == case.expected_old
        assert files["new"].read_bytes() == case.expected_new
        assert all(range_hdr and range_hdr.startswith("bytes=") for _, _, range_hdr in calls)
        assert max(limit for _, limit, _ in calls) <= P["sample_bytes"]
        # Missing block hash refuses before any network request.
        no_hash = deepcopy(case.candidate)
        no_hash.pop("block_hash", None)
        get_unused, unused_calls = _fake_downloader(case.blobs)
        with pytest.raises(ValueError, match="block hash"):
            case.adapter.fetch(no_hash, tmp_path / "nohash", p=P, get=get_unused)
        assert unused_calls == []

    # A failed retry must leave the first pair and the caller's other files intact.
    get_empty, _ = _fake_downloader({})
    for target in (tmp_path / "missing", folder):
        with pytest.raises(Refused) as exc:
            case.adapter.fetch(case.candidate, target, p=P, get=get_empty)
        assert exc.value.code == "T_GONE"
    assert marker.read_text() == "unrelated"
    assert files["old"].is_file() and files["new"].is_file()

    # A URL outside the source's official file origins (including lookalike host or non-default port) is T_TERMS.
    orig_url = case.candidate["new_files"][0][0]
    host_end = orig_url.index("/", len("https://"))
    for bad_url in (
        "https://evil.example/pkg.bin",
        "https://snapshot.debian.org/file/1a50c31b99a7ecedbb3443e67fccc972026f97e6",  # it does not answer every computer (error 509)
        f"{orig_url[:host_end]}.example.invalid{orig_url[host_end:]}",
        f"{orig_url[:host_end]}:8443{orig_url[host_end:]}",
    ):
        foreign = deepcopy(case.candidate)
        foreign["new_files"][0][0] = bad_url
        with pytest.raises(Refused) as exc:
            case.adapter.fetch(foreign, tmp_path / "foreign", p=P, get=get)
        assert exc.value.code == "T_TERMS"


@pytest.mark.parametrize("said", ["status 429, None", "status 503, None", "TimeoutError()"])
@pytest.mark.parametrize("case", ["debian", "fdroid", "github", "pypi"], indirect=True)
def test_a_busy_host_does_not_make_a_package_gone(case: AdapterFixture, tmp_path: Path, monkeypatch, said):
    waited: list[float] = []
    monkeypatch.setattr(package.time, "sleep", waited.append)
    canaries = record.terms_of(case.source)["files"]["canaries"]
    waits = record.terms_of(case.source)["files"]["waits_seconds"]
    new_url = case.candidate["new_files"][0][0]

    def fetch(failures: int, name: str, host_answers: bool = False) -> dict:
        blobs = case.blobs | (dict.fromkeys(canaries, b"here") if host_answers else {})
        served, _ = _fake_downloader(blobs)

        def get(address, *args, **more):
            nonlocal failures
            if address == new_url and failures:
                failures -= 1
                raise Refused("F_UNREACHABLE", said)
            return served(address, *args, **more)

        waited.clear()
        return case.adapter.fetch(case.candidate, tmp_path / name, p=P, get=get)

    assert fetch(1, "once")["new"].read_bytes() == case.blobs[new_url]
    assert waited == waits[:1]
    for host_answers, code in ((False, "F_UNREACHABLE"), (True, "T_GONE")):
        with pytest.raises(Refused) as exc:
            fetch(10**6, code, host_answers)
        assert exc.value.code == code and waited == waits
    assert isinstance(exc.value, package.GoneFile) and not exc.value.answered  # it may answer the others


@pytest.mark.parametrize("said", ["status 403, None", "status 503, None"])
def test_a_file_is_asked_for_once_more_after_the_canary_came(tmp_path: Path, monkeypatch, said):
    """A host may recover between the last try and the canary. The file would then be gone here and at hand elsewhere."""
    monkeypatch.setattr(package.time, "sleep", lambda _: None)
    file, canary = "https://a.example/file", "https://a.example/canary"
    asked: list[str] = []

    def get(address, path, *_, **__):
        asked.append(address)
        if canary not in asked:
            raise Refused("F_UNREACHABLE", said)
        path.write_bytes(b"here")
        return FetchReply(address, None, None, 4, "")

    package.fetch_file(get, {"canaries": [canary]}, file, tmp_path / "file", 4, time.monotonic() + 9, P)
    assert asked == [file, canary, file]


@pytest.mark.parametrize("canary, found", [("https://b.example/canary", b"here"), ("https://a.example/canary", b"")])
def test_only_a_canary_of_the_same_host_with_something_in_it_counts(tmp_path: Path, canary, found):
    def get(address, path, *_, **__):
        if address != canary:
            raise Refused("F_UNREACHABLE", "status 403, None")
        path.write_bytes(found)
        return FetchReply(address, None, None, len(found), "")

    files = {"canaries": ["https://a.example/other", canary]}
    with pytest.raises(Refused) as exc:
        package.fetch_file(get, files, "https://a.example/file", tmp_path / "file", 4, time.monotonic() + 9, P)
    assert exc.value.code == "F_UNREACHABLE"


@pytest.mark.parametrize("case", ["debian", "github", "pypi"], indirect=True)
def test_a_package_of_unknown_size_that_is_too_large_is_passed_over_for_its_size(case: AdapterFixture, tmp_path: Path):
    url, _, *proof = case.candidate["old_files"][0]
    candidate = case.candidate | {"old_files": [[url, None, *proof]]}
    p = P | {"max_task_bytes": len(case.blobs[url]) - 1, "max_package_overhead_bytes": 0}
    candidate["new_files"] = [[case.candidate["new_files"][0][0], None, *proof]]
    with pytest.raises(Refused, match="^T_SIZE"):
        case.adapter.fetch(candidate, tmp_path / "pkg", p=p, get=_fake_downloader(case.blobs)[0])


@pytest.mark.parametrize(
    "refusal", [("F_UNREACHABLE", "status 403, None"), ("F_UNREACHABLE", "status 509, None"), ("F_ADDRESS", "x")]
)
@pytest.mark.parametrize("case", ["debian", "github", "huggingface", "pypi", "sn127"], indirect=True)
def test_a_host_that_refuses_us_decides_nothing_and_is_named(
    case: AdapterFixture, tmp_path: Path, monkeypatch, refusal
):
    """A validator that is blocked for good must not take every file for gone: the others still get them."""
    monkeypatch.setattr(package.time, "sleep", lambda _: None)
    canary = b"here"

    def get(address, path, *_, **__):
        if address in case.blobs or not canary:
            raise Refused(*refusal)
        path.write_bytes(canary)
        return FetchReply(address, None, None, len(canary), "")

    with pytest.raises(package.GoneFile) as exc:
        case.adapter.fetch(case.candidate, tmp_path / "one", p=P, get=get)
    assert exc.value.answered == ("509" not in refusal[1])  # only this file is refused, and a 5xx may pass
    canary = b""
    with pytest.raises(Refused) as exc:
        case.adapter.fetch(case.candidate, tmp_path / "all", p=P, get=get)
    assert exc.value.code == "F_UNREACHABLE"
    host = case.candidate["old_files"][0][0].split("/")[2]
    assert host in str(exc.value)[:60] and refusal[1] in str(exc.value)[:200]


@pytest.mark.parametrize("case", sorted(ADAPTERS), indirect=True)
def test_verify_checks_upstream_hash_and_refuses_a_forged_file(case: AdapterFixture, tmp_path: Path):
    get, _ = _fake_downloader(case.blobs)
    files = case.adapter.fetch(case.candidate, tmp_path / "ok", p=P, get=get)
    verified = case.adapter.verify(files)
    for side in ("old_files", "new_files"):
        ((url, size, digest, how),) = verified[side]
        assert url.startswith("https://") and size > 0 and len(digest) == 64 and how in ("stated", "computed")
    assert verified["old"] and verified["new"]

    # Forged content of the exact same byte length is refused by verify, reporting found_sha256.
    raw = bytearray(files["new"].read_bytes())
    raw[0] ^= 0xFF
    forged_bytes = bytes(raw)
    files["new"].write_bytes(forged_bytes)
    with pytest.raises(Refused) as exc:
        case.adapter.verify(files)
    assert exc.value.code == "T_GONE"
    assert getattr(exc.value, "found_sha256", None) == sha256(forged_bytes).hexdigest()


@pytest.mark.parametrize("case", sorted(ADAPTERS), indirect=True)
def test_normalise_produces_the_same_tree_bytes_offline_and_extracts_licence(
    case: AdapterFixture, tmp_path: Path, monkeypatch
):
    get, _ = _fake_downloader(case.blobs)
    files = case.adapter.fetch(case.candidate, tmp_path / "fetched", p=P, get=get)

    def offline(*_, **__):
        raise AssertionError("normalise must not touch the network")

    monkeypatch.setattr(socket, "socket", offline)
    monkeypatch.setattr(socket, "getaddrinfo", offline)

    old_one = case.adapter.normalise(files["old"], tmp_path / "m1" / "old.tree", p=P)
    new_one = case.adapter.normalise(files["new"], tmp_path / "m1" / "new.tree", p=P)
    # Second run from a different path and default output location must produce identical bytes.
    old_dir, new_dir = tmp_path / "m2" / "old", tmp_path / "m2" / "new"
    old_dir.mkdir(parents=True)
    new_dir.mkdir(parents=True)
    old_copy = old_dir / files["old"].name
    new_copy = new_dir / files["new"].name
    old_copy.write_bytes(files["old"].read_bytes())
    new_copy.write_bytes(files["new"].read_bytes())
    old_two = case.adapter.normalise(old_copy, p=P)
    new_two = case.adapter.normalise(new_copy, p=P)

    assert (tmp_path / "m1" / "old.tree").read_bytes() == old_two["path"].read_bytes() == case.old_tree
    assert (tmp_path / "m1" / "new.tree").read_bytes() == new_two["path"].read_bytes() == case.new_tree
    assert old_one["sha256"] == old_two["sha256"] == sha256(case.old_tree).hexdigest()
    assert new_one["sha256"] == new_two["sha256"] == sha256(case.new_tree).hexdigest()
    assert (old_one["links_left_out"], new_one["links_left_out"]) == (case.old_links, case.new_links)
    assert new_one["licence"] == case.expected_licence


@pytest.mark.parametrize("case", sorted(ADAPTERS), indirect=True)
def test_normalise_enforces_tree_bounds_on_hostile_packages_offline(case: AdapterFixture, tmp_path: Path, monkeypatch):
    def offline(*_, **__):
        raise AssertionError("normalise must not touch the network")

    monkeypatch.setattr(socket, "socket", offline)

    for label, (payload, expected_code, kwargs) in case.hostile.items():
        pkg = tmp_path / (case.hostile_name or f"{label}.pkg")
        out = tmp_path / f"{label}.tree"
        pkg.write_bytes(payload)
        with pytest.raises(Refused) as exc:
            case.adapter.normalise(pkg, out, **kwargs)
        assert exc.value.code == expected_code, f"{case.source}/{label}: {exc.value}"
        assert not out.exists(), f"{case.source}/{label} left partial tree output"


def test_github_verify_explains_pre_june_2025_old_asset_without_digest_and_requires_new_digest(tmp_path: Path):
    github = import_module("nomon.sources.github")
    old_blob, new_blob = b"old-release-2024", b"new-release-2026"
    old_path, new_path = tmp_path / "old.tar.gz", tmp_path / "new.tar.gz"
    old_path.write_bytes(old_blob)
    new_path.write_bytes(new_blob)
    files = {
        "source": "github",
        "old": old_path,
        "new": new_path,
        "old_files": [
            ["https://github.com/BurntSushi/ripgrep/releases/download/14.1.1/rg.tar.gz", len(old_blob), None, "stated"]
        ],
        "new_files": [
            [
                "https://github.com/BurntSushi/ripgrep/releases/download/15.0.0/rg.tar.gz",
                len(new_blob),
                sha256(new_blob).hexdigest(),
                "stated",
            ]
        ],
    }
    verified = github.verify(files)
    assert verified["old_files"][0] == [
        "https://github.com/BurntSushi/ripgrep/releases/download/14.1.1/rg.tar.gz",
        len(old_blob),
        sha256(old_blob).hexdigest(),
        "computed",
    ]
    assert "June 2025" in verified["old"]
    assert verified["new_files"][0][3] == "stated"

    # A truncated old file without digest is still refused by stated size.
    old_path.write_bytes(old_blob[:-1])
    with pytest.raises(Refused) as exc:
        github.verify(files)
    assert exc.value.code == "T_GONE"

    # A post-June-2025 old asset without a digest is refused when its upload timestamp is known.
    old_path.write_bytes(old_blob)
    with pytest.raises(Refused) as exc:
        github.verify(files | {"old_published": seconds("2026-01-15T00:00:00Z")})
    assert exc.value.code == "T_FORMAT"

    # A new GitHub release without an upstream digest cannot guard against asset replacement and is refused.
    missing_new_digest = files | {
        "new_files": [
            ["https://github.com/BurntSushi/ripgrep/releases/download/15.0.0/rg.tar.gz", len(new_blob), None, "stated"]
        ]
    }
    with pytest.raises(Refused) as exc:
        github.verify(missing_new_digest)
    assert exc.value.code == "T_FORMAT"


def test_github_normalise_handles_zip_and_elf_and_refuses_raw_bzip2_binary(tmp_path: Path):
    import bz2

    github = import_module("nomon.sources.github")
    mit = b"MIT License\n\nPermission is hereby granted, free of charge, to any person obtaining a copy"
    zip_pkg = zipped(item(b"deno", b"\x7fELF-deno", method=0), item(b"LICENSE", mit, method=0))
    zip_path = tmp_path / "deno-aarch64-unknown-linux-gnu.zip"
    zip_path.write_bytes(zip_pkg)
    ans_zip = github.normalise(zip_path, tmp_path / "zip.tree", p=P)
    assert (tmp_path / "zip.tree").read_bytes() == formats.tree({"LICENSE": mit, "deno": b"\x7fELF-deno"})
    assert ans_zip["licence"] == "MIT"

    elf_path = tmp_path / "biome-linux-arm64"
    elf_bytes = b"\x7fELF\x02\x01\x01\x00" + (b"\0" * 56) + b"ustar\x0000" + (b"A" * 500)
    elf_path.write_bytes(elf_bytes)
    ans_elf = github.normalise(elf_path, tmp_path / "elf.tree", p=P)
    assert (tmp_path / "elf.tree").read_bytes() == formats.tree({"biome-linux-arm64": elf_path.read_bytes()})
    assert ans_elf["licence"] is None

    bz2_path = tmp_path / "restic_0.18.0_linux_arm64.bz2"
    bz2_path.write_bytes(bz2.compress(b"\x7fELF-not-a-tar"))
    with pytest.raises(Refused) as exc:
        github.normalise(bz2_path, tmp_path / "bz2.tree", p=P)
    assert exc.value.code == "T_FORMAT"
