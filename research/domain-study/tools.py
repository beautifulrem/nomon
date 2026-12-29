"""Stage 2, tools: every program that measures, built in the cache from a pinned source.

The public tools are the versions that ran on 2026-12-23. Our four engines are the sources in engines/. All of them
link the pinned xz, Brotli and bzip2, and of the machine only its C and C++ libraries; REPRODUCE.md has what these can
change. An archive is unpacked only when its size and SHA-256 are the pinned ones.

Needs cc, c++, make, ar and sh.
"""

import ctypes
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
import tomllib
from pathlib import Path

from fetch import download

HERE = Path(__file__).resolve().parent
ENGINES = HERE / "engines"
GITHUB = "https://github.com/"

# {folder: (address, bytes, SHA-256, licence, what it is)}.
SOURCES = {
    "zstd": (
        GITHUB + "meta/zstd/releases/download/v1.6.0/zstd-1.6.0.tar.gz",
        2_564_432,
        "2ba599ae2a257976278e7e71e998433a387bfd18aa7b78678229fd5d84f5e9b8",
        "BSD-3-Clause",
        "zstd 1.6.0",
    ),
    "xdelta": (
        GITHUB + "jmacd/xdelta/archive/refs/tags/v3.2.2.tar.gz",
        938_299,
        "995319ccb7fe721a523fb3142376f5813093685b1cc302d07018ca97d2584af2",
        "Apache-2.0",
        "xdelta3 3.2.2",
    ),
    "blake3": (
        GITHUB + "BLAKE3-team/BLAKE3/archive/refs/tags/1.8.5.tar.gz",
        269_145,
        "220bd81286e2a0585beac66d41ac3f4c2c33ae8a4e339fc88cf22d5e00514fe9",
        "CC0-1.0",
        "BLAKE3 1.8.5, the hash in a patch of xdelta3",
    ),
    "bsdiff": (
        "https://deb.debian.org/debian/pool/main/b/bsdiff/bsdiff_4.3.orig.tar.gz",
        5_740,
        "18821588b2dc5bf159aa37d3bcb7b885d85ffd1e19f23a0c57a58723fea85f48",
        "BSD-2-Clause",
        "bsdiff 4.3",
    ),
    "bzip2": (
        "https://sourceware.org/pub/bzip2/bzip2-1.0.8.tar.gz",
        810_029,
        "ab5a03176ee106d3f0fa90e381da478ddae405918153cca248e682cd0c4a2269",
        "bzip2-1.0.6",
        "bzip2 1.0.8, the coder inside bsdiff",
    ),
    "HDiffPatch": (
        GITHUB + "sisong/HDiffPatch/archive/06961361340085ddb2a551775dc402172b8ca67c.tar.gz",
        453_695,
        "8f44accc37714a51a8e06ebd81d244ffb8e646ad4456bd2cfea75f17924f498e",
        "MIT",
        "HDiffPatch 5.1.3 (hdiffz)",
    ),
    "lzma": (  # the LZMA SDK as HDiffPatch wants it, in the folder beside its own
        GITHUB + "sisong/lzma/archive/44809544b95bbf2dccec75d954657ff76fc349ff.tar.gz",
        2_042_114,
        "199f01be1cd162c910fd265a0ba4543a8c5fe7e1edc3d991dcb8aed50d58cd31",
        "public domain",
        "LZMA SDK, the coder inside hdiffz",
    ),
    "xz": (
        GITHUB + "tukaani-project/xz/releases/download/v5.8.5/xz-5.8.5.tar.gz",
        3_086_994,
        "7393bd41ebac79c9817547f27b599a55db5574978f5902453f5a9e6665fec789",
        "0BSD",
        "liblzma of xz 5.8.5, a coder inside xdelta3 and our engines",
    ),
    "brotli": (
        GITHUB + "google/brotli/archive/refs/tags/v1.2.1.tar.gz",
        646_598,
        "98d35d11a78dc453aebb7d10c3748f3f73ff78c8267c0dc697b8631f67bf7e8f",
        "MIT",
        "Brotli 1.2.1, a coder inside our engines G1, G2 and X",
    ),
}
# {engine: (C++ standard, does it need Brotli)}, as their build scripts of 2026 had it.
OURS = {"g1": ("c++20", True), "g2": ("c++17", True), "g3": ("c++20", False), "x": ("c++17", True)}
PROGRAMS = ["zstd", "xdelta3", "bsdiff", "hdiffz", *(f"{e}{verb}" for e in OURS for verb in ("pack", "unpack"))]
JOBS = "-j2"  # the machine is shared


def table() -> list[str]:
    """What is built and from what, as REPRODUCE.md has it."""
    rows = [
        f"| {what} | {licence} | {size:,} | `{sha256}` | {url} |"
        for url, size, sha256, licence, what in SOURCES.values()
    ]
    ours = [f"| our engine {name.upper()} | as this repository | | | `engines/{name}/` |" for name in OURS]
    return [
        "| Program or library | Licence | Bytes of the archive | SHA-256 of the archive | From |",
        "|---|---|---:|---|---|",
        *rows,
        *ours,
    ]


def state() -> str:
    """One hash over all that decides what is built: this file and the sources of our engines."""
    found = hashlib.sha256(Path(__file__).read_bytes())
    for path in sorted(ENGINES.rglob("*")):
        if path.is_file():
            found.update(path.relative_to(ENGINES).as_posix().encode() + b"\0" + path.read_bytes())
    return found.hexdigest()


def sh(*command: object, cwd: Path) -> None:
    done = subprocess.run([str(c) for c in command], cwd=cwd, check=False, capture_output=True, text=True)
    if done.returncode:
        raise SystemExit(f"tools: {' '.join(map(str, command))[:300]}\n{done.stdout[-2000:]}{done.stderr[-4000:]}")


def unpack(build: Path) -> None:
    for name, (url, size, sha256, _, _) in SOURCES.items():
        data = download({"url": url, "bytes": size, "sha256": sha256}, None)
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            archive.extractall(build / f"{name}.unpacked", filter="data")
        (top,) = (build / f"{name}.unpacked").iterdir()
        top.rename(build / name)


def libraries(build: Path) -> None:
    """liblzma by its own script, which looks at the machine but changes no byte that the coder writes."""
    quiet = ["--disable-shared", "--disable-doc", "--disable-nls", "--disable-scripts", "--disable-dependency-tracking"]
    programs = [f"--disable-{name}" for name in ("xz", "xzdec", "lzmadec", "lzmainfo")]
    # Without the -g that its script adds: the linker would write the place and the time of every object file with
    # debug information into each program that holds liblzma, and no two builds would be the same bytes.
    sh("./configure", *quiet, *programs, "CFLAGS=-O2", cwd=build / "xz")
    sh("make", JOBS, "-C", "src/liblzma", cwd=build / "xz")
    for part in ("common", "enc", "dec"):  # Brotli has no script to run: three folders of C
        folder = build / "brotli" / "c" / part
        sh("cc", "-O2", "-I../include", "-c", *sorted(p.name for p in folder.glob("*.c")), cwd=folder)
        sh("ar", "rcs", build / f"libbrotli{part}.a", *sorted(p.name for p in folder.glob("*.o")), cwd=folder)


def public(build: Path, bin_: Path) -> None:
    lzma = ["-I", build / "xz/src/liblzma/api", build / "xz/src/liblzma/.libs/liblzma.a"]
    sh("make", JOBS, "-C", "programs", "zstd", "HAVE_ZLIB=0", "HAVE_LZMA=0", "HAVE_LZ4=0", cwd=build / "zstd")
    shutil.copy(build / "zstd/programs/zstd", bin_ / "zstd")

    bzip2 = ["blocksort.c", "huffman.c", "crctable.c", "randtable.c", "compress.c", "decompress.c", "bzlib.c"]
    sh(
        "cc",
        "-O3",
        "-I../bzip2",
        "bsdiff.c",
        *(f"../bzip2/{name}" for name in bzip2),
        "-o",
        bin_ / "bsdiff",
        cwd=build / "bsdiff",
    )

    # What its CMake file would find out about the machine, and the settings of the build that ran in 2026:
    # with LZMA as second coder, and with the BLAKE3 hash of both files in every patch.
    sizes = {"SIZE_T": ctypes.c_size_t, "UNSIGNED_INT": ctypes.c_uint, "UNSIGNED_LONG": ctypes.c_ulong}
    sizes["UNSIGNED_LONG_LONG"] = ctypes.c_ulonglong
    settings = ["XD3_MAIN=1", "XD3_ARMOR=1", "XD3_USE_LARGESIZET=1", "SECONDARY_DJW=1", "HAVE_LZMA_H=1"]
    settings += [f"SIZEOF_{name}={ctypes.sizeof(kind)}" for name, kind in sizes.items()]
    plain = ["BLAKE3_NO_SSE2", "BLAKE3_NO_SSE41", "BLAKE3_NO_AVX2", "BLAKE3_NO_AVX512", "BLAKE3_USE_NEON=0"]
    blake3 = [build / "blake3/c" / name for name in ("blake3.c", "blake3_dispatch.c", "blake3_portable.c")]
    flags = [f"-D{s}" for s in settings + plain]
    sh(
        "cc",
        "-O3",
        "-std=c99",
        *flags,
        "-I",
        build / "blake3/c",
        "xdelta3.c",
        *blake3,
        *lzma,
        "-lm",
        "-o",
        bin_ / "xdelta3",
        cwd=build / "xdelta/xdelta3",
    )

    only_lzma = [f"{part}=0" for part in ("DIR_DIFF", "LDEF", "ZLIB", "ZSTD", "MD5", "XXH", "VCD", "BSD", "BZIP2")]
    sh("make", JOBS, "hdiffz", *only_lzma, cwd=build / "HDiffPatch")
    shutil.copy(build / "HDiffPatch/hdiffz", bin_ / "hdiffz")


def ours(build: Path, bin_: Path) -> None:
    includes = ["-I", build / "xz/src/liblzma/api", "-I", build / "brotli/c/include"]
    for engine, (standard, brotli) in OURS.items():
        for verb, coder in (("pack", "enc"), ("unpack", "dec")):
            libs = [build / f"libbrotli{coder}.a", build / "libbrotlicommon.a"] if brotli else []
            source = ENGINES / engine / f"{verb}.cpp"
            sh(
                "c++",
                "-O3",
                f"-std={standard}",
                "-include",  # X sorts without this header. The library of macOS brings it in, that of Linux does not.
                "algorithm",
                *includes,
                source,
                *libs,
                build / "xz/src/liblzma/.libs/liblzma.a",
                "-o",
                bin_ / f"{engine}{verb}",
                cwd=build,
            )


def reference() -> dict[str, str]:
    """Reference host/compiler environment for byte-exact sizes.jsonl reproduction."""
    return tomllib.loads((HERE / "study.toml").read_text())["reference"]


def is_reference(info: dict) -> bool:
    """True iff built.json metadata matches the pinned reference toolchain."""
    ref = reference()
    return (
        info.get("os") == ref["os"]
        and info.get("machine") == ref["machine"]
        and str(info.get("cc", "")).startswith(ref["compiler_prefix"])
    )


def read_stamp(bin_: Path) -> dict | None:
    """Return parsed built.json iff it matches this source state and every program is a regular file with its SHA-256."""
    if bin_.is_symlink() or not bin_.is_dir():
        return None
    stamp = bin_ / "built.json"
    if stamp.is_symlink() or not stamp.is_file():
        return None
    try:
        data = json.loads(stamp.read_text())
        hashes = data["sha256"]
        if data.get("state") != state() or not isinstance(hashes, dict) or set(hashes) != set(PROGRAMS):
            return None
    except OSError, json.JSONDecodeError, KeyError, TypeError:
        return None
    bin_root = bin_.resolve()
    for name in PROGRAMS:
        program = bin_ / name
        if program.is_symlink() or not program.is_file() or not os.access(program, os.X_OK):
            return None
        if not program.resolve().is_relative_to(bin_root):
            return None
        if hashlib.sha256(program.read_bytes()).hexdigest() != hashes[name]:
            return None
    return data


def verified(bin_: Path) -> bool:
    """True iff built.json matches this source state and every program exists with its recorded SHA-256."""
    return read_stamp(bin_) is not None


def run(cache: Path) -> bool:
    """Build what is missing. The folder `bin` appears only when all of it is there."""
    home, wanted = cache / "tools", state()
    if verified(home / "bin"):
        print(f"tools: {len(PROGRAMS)} programs are built already")
        return True
    shutil.rmtree(home, ignore_errors=True)
    build, bin_ = home / "build", home / "bin.part"
    bin_.mkdir(parents=True)
    unpack(build)
    libraries(build)
    public(build, bin_)
    ours(build, bin_)
    compiler = subprocess.run(["cc", "--version"], check=True, capture_output=True, text=True).stdout.splitlines()[0]
    hashes = {name: hashlib.sha256((bin_ / name).read_bytes()).hexdigest() for name in PROGRAMS}
    # Not a result: it names this machine's compiler, and the programs differ from compiler to compiler.
    (bin_ / "built.json").write_text(
        json.dumps(
            {
                "state": wanted,
                "cc": compiler,
                "os": os.uname().sysname,
                "machine": os.uname().machine,
                "sha256": hashes,
            },
            indent=1,
        )
        + "\n"
    )
    bin_.rename(home / "bin")
    shutil.rmtree(build)
    print(f"tools: built {len(PROGRAMS)} programs with {compiler}")
    return True
