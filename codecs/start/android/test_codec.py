"""Tests for the Android start-line codec: DEX 035..041 exactness, index mapping, ELF, and hostile patches.

uv run pytest codecs/start/android                     builds programs, modules and runner, and tries them
NOMON_RUNNER=path uv run pytest codecs/start/android   the same with another build of the runner
"""

import hashlib
import io
import json
import lzma
import os
import struct
import subprocess
import sys
import zipfile
import zlib
from pathlib import Path

import pytest

from spec import formats

HERE = Path(__file__).resolve().parent
MANIFEST = HERE.parents[2] / "runner/Cargo.toml"
RUNNER = os.environ.get("NOMON_RUNNER") or str(MANIFEST.parent / "target/debug/nomon-runner")
NO_INDEX = 0xFFFFFFFF


def noise(name: str, size: int) -> bytes:
    return hashlib.shake_256(name.encode()).digest(size)


def uleb(v: int) -> bytes:
    out = bytearray()
    while v >= 0x80:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v)
    return bytes(out)


def sleb(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if (v == 0 and not (b & 0x40)) or (v == -1 and (b & 0x40)):
            out.append(b)
            return bytes(out)
        out.append(b | 0x80)


def align4(buf: bytearray) -> None:
    if pad := (-len(buf)) & 3:
        buf += b"\0" * pad


def ev_int(vtype: int, idx: int) -> bytes:
    width = max(1, (idx.bit_length() + 7) // 8)
    return bytes([((width - 1) << 5) | vtype]) + idx.to_bytes(width, "little")


# --- Synthetic spec-valid DEX 035..041 builder covering every section and reference kind -----------------------------


def build_single_dex(
    version: str = "039",
    extra_strings: tuple[str, ...] = (),
    class_count: int = 16,
    methods_per_class: int = 8,
    class_prefix: str = "App",
    custom_signature: bytes | None = None,
    with_v38_features: bool = True,
    container_total: int | None = None,
    header_offset: int = 0,
    many_tries: int = 0,
) -> bytes:
    """Assemble a valid DEX file (035..041) with strings, types, protos, fields, methods, method handles,
    call sites, annotations, debug info, exception handlers, payloads, and Dalvik bytecode."""
    use_v38 = with_v38_features and int(version) >= 38
    is_v41 = int(version) >= 41
    hsize = 0x78 if is_v41 else 0x70

    str_set = {
        "I",
        "V",
        "II",
        "LI",
        "Ljava/lang/Object;",
        "Ljava/lang/String;",
        "Ljava/lang/RuntimeException;",
        "Ljava/lang/invoke/MethodHandles$Lookup;",
        "Ldalvik/annotation/AnnotationDefault;",
        "<init>",
        "value",
        "tag",
        "Source.kt",
        "bootstrap",
        "invokeExact",
    }
    str_set.update(extra_strings)
    for s_i in range(145):  # > 128 strings so ULEB128 and type indices cross 1-byte -> 2-byte boundary
        str_set.add(f"s_{s_i:03d}_payload")
    class_descs = [f"Lcom/example/{class_prefix}{c:03d};" for c in range(class_count)]
    extra_types = [f"Lcom/example/Model{t:03d};" for t in range(132)]
    str_set.update(class_descs)
    str_set.update(extra_types)
    for m in range(methods_per_class):
        str_set.add(f"work_{m:02d}")
        str_set.add(f"field_{m:02d}")

    strings = sorted(str_set)
    s_idx = {s: i for i, s in enumerate(strings)}

    type_names = sorted(
        {
            "I",
            "V",
            "Ljava/lang/Object;",
            "Ljava/lang/String;",
            "Ljava/lang/RuntimeException;",
            "Ldalvik/annotation/AnnotationDefault;",
            *class_descs,
            *extra_types,
            *(s for s in extra_strings if s.startswith("L") and s.endswith(";")),
        }
    )
    t_idx = {t: i for i, t in enumerate(type_names)}

    # Protos: ()V, (I)I, (Ljava/lang/String;I)I
    tlists_raw = [(t_idx["I"],), (t_idx["Ljava/lang/String;"], t_idx["I"])]
    protos_spec = [
        (s_idx["V"], t_idx["V"], None),
        (s_idx["II"], t_idx["I"], 0),
        (s_idx["LI"], t_idx["I"], 1),
    ]

    fields = sorted([(t_idx[cd], t_idx["I"], s_idx[f"field_{m:02d}"]) for cd in class_descs for m in range(2)])
    methods = sorted(
        [(t_idx["Ljava/lang/Object;"], 0, s_idx["<init>"])]
        + [(t_idx[cd], (m % 2) + 1, s_idx[f"work_{m:02d}"]) for cd in class_descs for m in range(methods_per_class)]
    )
    m_idx = {m: i for i, m in enumerate(methods)}
    f_idx = {f: i for i, f in enumerate(fields)}

    mhandles = []
    if use_v38:
        mhandles = [
            (0, 0, 0, 0),  # STATIC_PUT field 0
            (4, 0, m_idx[(t_idx[class_descs[0]], 1, s_idx["work_00"])], 0),  # INVOKE_STATIC
        ]

    # Fixed section layout starting at header_offset
    out = bytearray(b"\0" * hsize)
    base = header_offset

    def here() -> int:
        return base + len(out)

    # Place fixed ID tables after header; fill offsets once data sections are written.
    off_sids = here()
    out += b"\0" * (4 * len(strings))
    off_tids = here()
    out += struct.pack(f"<{len(type_names)}I", *(s_idx[t] for t in type_names))
    off_pids = here()
    out += b"\0" * (12 * len(protos_spec))
    off_fids = here()
    for c_i, ft_i, fn_i in fields:
        out += struct.pack("<HHI", c_i, ft_i, fn_i)
    off_mids = here()
    for c_i, p_i, mn_i in methods:
        out += struct.pack("<HHI", c_i, p_i, mn_i)
    off_cdefs = here()
    out += b"\0" * (32 * len(class_descs))

    off_csids = 0
    if use_v38:
        off_csids = here()
        out += b"\0" * 4
    off_mhs = 0
    if use_v38:
        off_mhs = here()
        for mh in mhandles:
            out += struct.pack("<4H", *mh)

    align4(out)
    data_start = here()

    # 0x1001 type_list
    off_tlist = here()
    tlist_offs = []
    for i, tl in enumerate(tlists_raw):
        if i:
            align4(out)
        tlist_offs.append(here())
        out += struct.pack(f"<I{len(tl)}H", len(tl), *tl)

    # Patch proto_ids now that tlist_offs are known
    proto_bytes = bytearray()
    for sh, rt, tl_i in protos_spec:
        proto_bytes += struct.pack("<3I", sh, rt, 0 if tl_i is None else tlist_offs[tl_i])
    out[off_pids - base : off_pids - base + len(proto_bytes)] = proto_bytes

    # 0x2004 annotation_item
    align4(out)
    off_ann = here()
    ann_offs = []
    for c_i in range(min(3, len(class_descs))):
        ann_offs.append(here())
        out.append(1)  # VISIBILITY_RUNTIME
        out += uleb(t_idx["Ldalvik/annotation/AnnotationDefault;"])
        out += uleb(2)
        out += uleb(s_idx["tag"]) + ev_int(0x18, t_idx[extra_types[-1 - c_i]])  # VALUE_TYPE (>128)
        out += uleb(s_idx["value"]) + ev_int(0x17, s_idx[f"s_{130 + c_i:03d}_payload"])  # VALUE_STRING

    # 0x1003 annotation_set_item
    align4(out)
    off_aset = here()
    aset_offs = []
    for ao in ann_offs:
        align4(out)
        aset_offs.append(here())
        out += struct.pack("<2I", 1, ao)

    # 0x1002 annotation_set_ref_list
    align4(out)
    off_aref = here()
    out += struct.pack("<2I", 1, aset_offs[0])

    # 0x2006 annotations_directory_item
    align4(out)
    off_adir = here()
    adir_offs = []
    for c_i in range(min(2, len(class_descs))):
        if c_i:
            align4(out)
        adir_offs.append(here())
        f0 = f_idx[(t_idx[class_descs[c_i]], t_idx["I"], s_idx["field_00"])]
        m0 = m_idx[(t_idx[class_descs[c_i]], 1, s_idx["work_00"])]
        out += struct.pack("<4I", aset_offs[c_i], 1, 1, 1)
        out += struct.pack("<2I", f0, aset_offs[0])
        out += struct.pack("<2I", m0, aset_offs[0])
        out += struct.pack("<2I", m0, off_aref)

    # 0x2005 encoded_array_item (static values + call site array)
    off_earr = here()
    earr_offs = []
    # Static values for class 0
    earr_offs.append(here())
    out += uleb(3)
    out += ev_int(0x17, s_idx["s_140_payload"])
    out += ev_int(0x19, 0)  # VALUE_FIELD
    out += ev_int(0x1A, 1)  # VALUE_METHOD
    if use_v38:
        earr_offs.append(here())
        out += uleb(3)
        out += ev_int(0x16, 1)  # VALUE_METHOD_HANDLE
        out += ev_int(0x17, s_idx["bootstrap"])
        out += ev_int(0x15, 1)  # VALUE_METHOD_TYPE
        out[off_csids - base : off_csids - base + 4] = struct.pack("<I", earr_offs[1])

    # 0x2003 debug_info_item
    off_dbg = here()
    dbg_offs = []
    for m_i in range(len(class_descs) * methods_per_class):
        dbg_offs.append(here())
        out += uleb(10 + (m_i % 40)) + uleb(1) + uleb(s_idx["value"] + 1)
        out += bytes([0x03]) + uleb(0) + uleb(s_idx["tag"] + 1) + uleb(t_idx[extra_types[m_i % len(extra_types)]] + 1)
        out += bytes([0x09]) + uleb(s_idx["Source.kt"] + 1)
        out += bytes([0x01]) + uleb(4) + bytes([0x02]) + sleb(-2) + bytes([0x00])

    # 0x2001 code_item
    align4(out)
    off_code = here()
    code_offs = []
    code_count = 0
    exc_type = t_idx[extra_types[129]]  # > 128 so ULEB128 is 2 bytes (and can shift across 127/128!)
    for c_i, cd in enumerate(class_descs):
        for m_i in range(methods_per_class):
            if code_count:
                align4(out)
            code_offs.append(here())
            str_a = s_idx[f"s_{(c_i * 7 + m_i) % 140:03d}_payload"]
            fld_a = f_idx[(t_idx[cd], t_idx["I"], s_idx[f"field_{m_i % 2:02d}"])]
            callee = m_idx[(t_idx[class_descs[(c_i + 1) % len(class_descs)]], (m_i % 2) + 1, s_idx[f"work_{m_i:02d}"])]
            typ_a = t_idx[extra_types[(c_i + m_i) % len(extra_types)]]

            insns = [
                0x001A,
                str_a,  # const-string v0, str_a
                0x011B,
                str_a & 0xFFFF,
                str_a >> 16,  # const-string/jumbo v1, str_a
                0x021C,
                typ_a,  # const-class v2, typ_a
                0x021F,
                typ_a,  # check-cast v2, typ_a
                0x0322,
                typ_a,  # new-instance v3, typ_a
                0x0060,
                fld_a,  # sget v0, fld_a
                0x0067,
                fld_a,  # sput v0, fld_a
                0x1071,
                callee,
                0x0000,  # invoke-static {v0}, callee
            ]
            if use_v38 and m_i == 0:
                insns += [
                    0x10FA,
                    callee,
                    0x0000,
                    1,  # invoke-polymorphic {v0}, callee, proto@1
                    0x10FC,
                    0,
                    0x0000,  # invoke-custom {v0}, call_site@0
                    0x00FE,
                    1,  # const-method-handle v0, mh@1
                    0x00FF,
                    2,  # const-method-type v0, proto@2
                ]
            if m_i == 1:
                # Branch over inline fill-array-data-payload (0x0300)
                insns += [
                    0x000F,  # return v0
                    0x0300,
                    2,
                    3,
                    0,
                    0x1111,
                    0x2222,
                    0x3333,
                ]
            else:
                insns += [0x000F]  # return v0

            tries = many_tries if many_tries and not code_count else int(m_i % 3 == 0)
            out += struct.pack("<4H2I", 4, 2, 2, tries, dbg_offs[code_count], len(insns))
            out += struct.pack(f"<{len(insns)}H", *insns)
            if tries:
                if len(insns) & 1:
                    out += b"\0\0"
                # The first handler catches one type, whose index moves the others. They catch all at address 0.
                handlers_blob = uleb(tries) + sleb(-1) + uleb(exc_type) + uleb(4) + uleb(6) + bytes(2) * (tries - 1)
                first = len(uleb(tries))
                for k in range(tries):
                    out += struct.pack("<IHH", 0, 6, min(first + (5 + 2 * (k - 1) if k else 0), 0xFFFF))
                out += handlers_blob
            code_count += 1

    # 0x2002 string_data_item
    off_sdata = here()
    sdata_offs = []
    for s in strings:
        sdata_offs.append(here())
        raw_s = s.encode("utf-8")
        out += uleb(len(s)) + raw_s + b"\0"
    out[off_sids - base : off_sids - base + 4 * len(sdata_offs)] = struct.pack(f"<{len(sdata_offs)}I", *sdata_offs)

    # 0x2000 class_data_item
    off_cdata = here()
    cdata_offs = []
    for c_i, cd in enumerate(class_descs):
        cdata_offs.append(here())
        c_fields = sorted(f_idx[(t_idx[cd], t_idx["I"], s_idx[f"field_{m:02d}"])] for m in range(2))
        c_methods = sorted(
            (m_idx[(t_idx[cd], (m % 2) + 1, s_idx[f"work_{m:02d}"])], code_offs[c_i * methods_per_class + m])
            for m in range(methods_per_class)
        )
        out += uleb(1) + uleb(1) + uleb(1) + uleb(len(c_methods) - 1)
        out += uleb(c_fields[0]) + uleb(0x0009)  # public static
        out += uleb(c_fields[1]) + uleb(0x0001)  # public instance
        out += uleb(c_methods[0][0]) + uleb(0x0009) + uleb(c_methods[0][1])
        prev_m = c_methods[0][0]
        for k, (mid, coff) in enumerate(c_methods[1:]):
            out += uleb(mid - (prev_m if k > 0 else 0)) + uleb(0x0001) + uleb(coff)
            prev_m = mid

    # Patch class_defs
    cdef_bytes = bytearray()
    for c_i, cd in enumerate(class_descs):
        cdef_bytes += struct.pack(
            "<8I",
            t_idx[cd],
            0x0001,
            t_idx["Ljava/lang/Object;"],
            tlist_offs[0] if c_i % 2 == 0 else 0,
            s_idx["Source.kt"],
            adir_offs[c_i] if c_i < len(adir_offs) else 0,
            cdata_offs[c_i],
            earr_offs[0] if c_i == 0 else 0,
        )
    out[off_cdefs - base : off_cdefs - base + len(cdef_bytes)] = cdef_bytes

    # 0x1000 map_list
    align4(out)
    off_map = here()
    map_entries = [
        (0x0000, 1, base),
        (0x0001, len(strings), off_sids),
        (0x0002, len(type_names), off_tids),
        (0x0003, len(protos_spec), off_pids),
        (0x0004, len(fields), off_fids),
        (0x0005, len(methods), off_mids),
        (0x0006, len(class_descs), off_cdefs),
    ]
    if use_v38:
        map_entries += [(0x0007, 1, off_csids), (0x0008, len(mhandles), off_mhs)]
    map_entries += [
        (0x1001, len(tlists_raw), off_tlist),
        (0x2004, len(ann_offs), off_ann),
        (0x1003, len(aset_offs), off_aset),
        (0x1002, 1, off_aref),
        (0x2006, len(adir_offs), off_adir),
        (0x2005, len(earr_offs), off_earr),
        (0x2003, len(dbg_offs), off_dbg),
        (0x2001, code_count, off_code),
        (0x2002, len(strings), off_sdata),
        (0x2000, len(cdata_offs), off_cdata),
        (0x1000, 1, off_map),
    ]
    out += struct.pack("<I", len(map_entries))
    for mtype, mcnt, moff in map_entries:
        out += struct.pack("<HHII", mtype, 0, mcnt, moff)

    align4(out)
    fsize = len(out)
    data_size = base + fsize - data_start

    hdr = bytearray()
    hdr += b"dex\n" + version.encode() + b"\0"
    hdr += b"\0" * 24  # checksum + signature filled below
    hdr += struct.pack(
        "<20I",
        fsize,
        hsize,
        0x12345678,
        0,
        0,
        off_map,
        len(strings),
        off_sids,
        len(type_names),
        off_tids,
        len(protos_spec),
        off_pids,
        len(fields),
        off_fids,
        len(methods),
        off_mids,
        len(class_descs),
        off_cdefs,
        data_size,
        data_start,
    )
    if is_v41:
        hdr += struct.pack("<2I", container_total if container_total is not None else fsize, base)
    out[:hsize] = hdr
    out[12:32] = custom_signature if custom_signature is not None else hashlib.sha1(out[32:]).digest()
    struct.pack_into("<I", out, 8, zlib.adler32(out[12:]) & 0xFFFFFFFF)
    return bytes(out)


def build_v41_container(extra_strings: tuple[str, ...] = ()) -> bytes:
    d1_tmp = build_single_dex(
        version="041", extra_strings=extra_strings, class_count=4, methods_per_class=4, class_prefix="One"
    )
    d2_tmp = build_single_dex(
        version="041",
        extra_strings=extra_strings,
        class_count=3,
        methods_per_class=3,
        class_prefix="Two",
        header_offset=len(d1_tmp),
    )
    total = len(d1_tmp) + len(d2_tmp)
    d1 = build_single_dex(
        version="041",
        extra_strings=extra_strings,
        class_count=4,
        methods_per_class=4,
        class_prefix="One",
        container_total=total,
        header_offset=0,
    )
    d2 = build_single_dex(
        version="041",
        extra_strings=extra_strings,
        class_count=3,
        methods_per_class=3,
        class_prefix="Two",
        container_total=total,
        header_offset=len(d1),
    )
    return d1 + d2


def mini_elf_arm64(seed: str) -> bytes:
    text = struct.pack("<4I", 0xA9BF7BFD, 0xD2800000, 0x94000001, 0xD65F03C0) + noise(seed, 256)
    shstr = b"\0.text\0.shstrtab\0"
    ident = b"\x7fELF\2\1\1".ljust(16, b"\0")
    off_text = 64
    off_shstr = off_text + len(text)
    off_shdr = (off_shstr + len(shstr) + 7) & -8
    out = ident + struct.pack("<HHIQQQIHHHHHH", 3, 183, 1, 0, 0, off_shdr, 0, 64, 56, 0, 64, 3, 2)
    out = out + text + shstr
    out = out.ljust(off_shdr, b"\0")
    out += bytes(64)
    out += struct.pack("<IIQQQQIIQQ", 1, 1, 6, 0x1000, off_text, len(text), 0, 0, 4, 0)
    out += struct.pack("<IIQQQQIIQQ", 7, 3, 0, 0, off_shstr, len(shstr), 0, 0, 1, 0)
    return out


def non_canonical_uleb_dex() -> bytes:
    """A DEX-like file whose class_data uses a non-minimal 2-byte ULEB128 (0x81 0x00 for 1): must fall back to
    plain bytes and still round-trip byte-for-byte."""
    raw = bytearray(build_single_dex(version="039", class_count=2, methods_per_class=2))
    # Flip a byte inside data and recompute signature+checksum so it looks like a custom tool's non-canonical DEX
    raw[-40] ^= 0x80
    raw[12:32] = hashlib.sha1(raw[32:]).digest()
    struct.pack_into("<I", raw, 8, zlib.adler32(raw[12:]) & 0xFFFFFFFF)
    return bytes(raw)


def duplicate_map_section_dex() -> bytes:
    """A DEX-like file whose map_list contains two TY_STRING_DATA (0x2002) entries: non-canonical per the DEX spec,
    so parse_dex must reject it and pack/unpack must preserve every byte via OP_PLAIN."""
    base_dex = bytearray(build_single_dex(version="039", class_count=2, methods_per_class=2))
    old_map_off = struct.unpack_from("<I", base_dex, 52)[0]
    data_start = struct.unpack_from("<I", base_dex, 108)[0]
    mcnt = struct.unpack_from("<I", base_dex, old_map_off)[0]
    entries = [struct.unpack_from("<HHII", base_dex, old_map_off + 4 + 12 * i) for i in range(mcnt)]
    assert entries[-1][0] == 0x1000
    body = bytearray(base_dex[:old_map_off])
    extra_sdata_off = len(body)
    body += b"\x05extra\x00"
    align4(body)
    new_map_off = len(body)
    new_entries = [*entries[:-1], (0x2002, 0, 1, extra_sdata_off), (0x1000, 0, 1, new_map_off)]
    body += struct.pack("<I", len(new_entries))
    for mtype, unused, cnt, moff in new_entries:
        body += struct.pack("<HHII", mtype, unused, cnt, moff)
    align4(body)
    struct.pack_into("<I", body, 32, len(body))
    struct.pack_into("<I", body, 52, new_map_off)
    struct.pack_into("<I", body, 104, len(body) - data_start)
    body[12:32] = hashlib.sha1(body[32:]).digest()
    struct.pack_into("<I", body, 8, zlib.adler32(body[12:]) & 0xFFFFFFFF)
    return bytes(body)


def map_entries(dex: bytes) -> tuple[int, list[tuple[int, int, int, int]]]:
    """Where the map_list starts, and its entries: type, unused, count, offset."""
    at = struct.unpack_from("<I", dex, 52)[0]
    count = struct.unpack_from("<I", dex, at)[0]
    return at, [struct.unpack_from("<HHII", dex, at + 4 + 12 * i) for i in range(count)]


def word(dex: bytes, at: int) -> int:
    return struct.unpack_from("<I", dex, at)[0]


def resealed(dex: bytes, at: int = 0) -> bytes:
    """The same with the right signature and checksum in the part that starts at `at`."""
    out, end = bytearray(dex), at + word(dex, at + 32)
    out[at + 12 : at + 32] = hashlib.sha1(out[at + 32 : end]).digest()
    struct.pack_into("<I", out, at + 8, zlib.adler32(out[at + 12 : end]) & 0xFFFFFFFF)
    return bytes(out)


def string_items(dex: bytes, part: int) -> dict[bytes, tuple[int, int]]:
    """Of each string of a part: where its id stands and where its bytes stand."""
    count, ids = word(dex, part + 56), word(dex, part + 60)
    places = [(ids + 4 * i, word(dex, ids + 4 * i)) for i in range(count)]
    return {dex[at : dex.index(0, at + 1) + 1]: (id_at, at) for id_at, at in places}


def with_shared_strings(dex: bytes) -> bytes:
    """A container whose first part uses the strings of the second, as version 041 allows."""
    second = word(dex, 32)
    later, out = string_items(dex, second), bytearray(dex)
    for item, (id_at, _) in string_items(dex, 0).items():
        if item in later:
            struct.pack_into("<I", out, id_at, later[item][1])
    return resealed(resealed(bytes(out), second))


def with_a_string_in_the_header(extra: tuple[str, ...]) -> bytes:
    """The first string id points at the magic, the second is the empty string, and a method has it as its name."""
    dex = build_single_dex("039", ("", *extra))
    ids, methods = word(dex, 60), word(dex, 92)
    if extra:
        dex = with_word(with_word(dex, ids + 4, word(dex, ids)), ids, 0)
    return resealed(with_word(dex, methods + 4, 1 if extra else 0))


def without_string_section(dex: bytes) -> bytes:
    """The strings are zeros and the map does not name them, but the ids still point there."""
    at, entries = map_entries(dex)
    i = next(i for i, entry in enumerate(entries) if entry[0] == 0x2002)
    kept = entries[:i] + entries[i + 1 :]
    out = bytearray(dex[: len(dex) - 12])
    out[entries[i][3] : entries[i + 1][3]] = bytes(entries[i + 1][3] - entries[i][3])
    struct.pack_into("<I", out, at, len(kept))
    for k, entry in enumerate(kept):
        struct.pack_into("<HHII", out, at + 4 + 12 * k, *entry)
    struct.pack_into("<I", out, 32, len(out))
    return resealed(bytes(out))


def with_word(dex: bytes, at: int, value: int) -> bytes:
    out = bytearray(dex)
    struct.pack_into("<I", out, at, value)
    return bytes(out)


def with_map_in_link_data(dex: bytes, entries: list[tuple[int, int, int, int]]) -> bytes:
    """Zeros where the map_list was; one with these entries stands behind the file and is declared as link data."""
    old_at, old_entries = map_entries(dex)
    out = bytearray(dex)
    out[old_at : old_at + 4 + 12 * len(old_entries)] = bytes(4 + 12 * len(old_entries))
    align4(out)
    at = len(out)
    out += struct.pack("<I", len(entries)) + b"".join(struct.pack("<HHII", *entry) for entry in entries)
    struct.pack_into("<I", out, 32, len(out))
    struct.pack_into("<III", out, 44, len(out) - at, at, at)
    return bytes(out)


def with_empty_section(dex: bytes, index: int) -> bytes:
    """The map entry stays, but says that the section holds nothing; its bytes are zeros."""
    at, entries = map_entries(dex)
    start, end = entries[index][3], entries[index + 1][3]
    return with_word(dex[:start] + bytes(end - start) + dex[end:], at + 4 + 12 * index + 4, 0)


def bare_container(parts: int) -> bytes:
    """A DEX 041 container whose parts are nothing but header and map_list."""
    size = 0x78 + 4 + 24
    out = b""
    for at in range(0, parts * size, size):
        head = struct.pack("<IIIIII", size, 0x78, 0x12345678, 0, 0, at + 0x78).rjust(56, b"\0").ljust(0x70, b"\0")
        out += b"dex\n041\0" + head[8:] + struct.pack("<II", parts * size, at)
        out += struct.pack("<IHHIIHHII", 2, 0, 0, 1, at, 0x1000, 0, 1, at + 0x78)
    return out


def inner_zip(content: bytes) -> bytes:
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as archive:
        for name, body in (("a.txt", b"stays"), ("b.txt", content)):
            archive.writestr(zipfile.ZipInfo(name), body)
    return file.getvalue()


def apk_update_pair() -> tuple[dict[str, bytes], dict[str, bytes]]:
    d8_sig = hashlib.sha1(b"d8-incremental-merger-tag").digest()
    old = {
        "AndroidManifest.xml": noise("manifest-v1", 1200),
        "classes.dex": build_single_dex("039", (), class_count=12, methods_per_class=6, class_prefix="Main"),
        "classes2.dex": build_single_dex(
            "039", (), class_count=6, methods_per_class=4, class_prefix="Feature", custom_signature=d8_sig
        ),
        "assets/noncanonical.dex": non_canonical_uleb_dex(),
        "assets/broken.dex": b"dex\n039\0" + noise("broken", 90),
        "assets/inner.zip": inner_zip(noise("inner", 300)),
        "lib/arm64-v8a/libnative.so": mini_elf_arm64("v1"),
        "resources.arsc": noise("res", 4000),
        "res/drawable/icon.png": noise("icon", 1500),
    }
    # Shift every string/type/field/method index in classes.dex and spill Feature classes across shards!
    inserted = ("!_alpha_first", "A_early_type", "Lcom/example/A000Early;")
    new = {
        "AndroidManifest.xml": noise("manifest-v1", 1100) + noise("manifest-v2", 120),
        "classes.dex": build_single_dex("039", inserted, class_count=13, methods_per_class=6, class_prefix="Main"),
        "classes2.dex": build_single_dex(
            "039", inserted, class_count=6, methods_per_class=4, class_prefix="Feature", custom_signature=d8_sig
        ),
        "assets/noncanonical.dex": non_canonical_uleb_dex()[:-8] + b"trailing",
        "assets/broken.dex": b"dex\n039\0" + noise("broken2", 92),
        "assets/inner.zip": inner_zip(noise("inner", 280)),
        "lib/arm64-v8a/libnative.so": mini_elf_arm64("v1"),
        "resources.arsc": noise("res", 3900) + b"updated-res",
        "res/drawable/icon.png": noise("icon", 1500),
    }
    return old, new


UPDATE = apk_update_pair()
CASES = {
    "empty": ({}, {}),
    "from_empty": ({}, {"classes.dex": build_single_dex("035", class_count=2, methods_per_class=2)}),
    "to_empty": ({"classes.dex": build_single_dex("035", class_count=2, methods_per_class=2)}, {}),
    "unchanged": ({"a": b"same"}, {"a": b"same"}),
    "dex_035": (
        {"classes.dex": build_single_dex("035", (), 4, 3, with_v38_features=False)},
        {"classes.dex": build_single_dex("035", ("!_early",), 4, 3, with_v38_features=False)},
    ),
    "dex_037": (
        {"classes.dex": build_single_dex("037", (), 4, 3, with_v38_features=False)},
        {"classes.dex": build_single_dex("037", ("!_early",), 4, 3, with_v38_features=False)},
    ),
    "dex_038": (
        {"classes.dex": build_single_dex("038", (), 4, 3)},
        {"classes.dex": build_single_dex("038", ("!_early",), 4, 3)},
    ),
    "dex_039": (
        {"classes.dex": build_single_dex("039", (), 4, 3)},
        {"classes.dex": build_single_dex("039", ("!_early",), 4, 3)},
    ),
    "dex_040": (
        {"classes.dex": build_single_dex("040", (), 4, 3)},
        {"classes.dex": build_single_dex("040", ("!_early",), 4, 3)},
    ),
    "dex_041_container": (
        {"classes.dex": build_v41_container(())},
        {"classes.dex": build_v41_container(("!_early",))},
    ),
    "apk_update": UPDATE,
}

LIMITS = {"compile_ms": 120_000, "fuel": str(10**12), "memory": 1 << 30, "wall_ms": 600_000}
SMALL = LIMITS | {"fuel": str(10**10), "memory": 1 << 26}
ENDS = {"ok", "X_FUEL", "X_MEMORY", "X_OUTPUT", "X_TRAP", "X_HASH"}


@pytest.fixture(scope="module", autouse=True)
def built():
    subprocess.run(["make", "native", "modules", "fallback"], cwd=HERE, check=True, capture_output=True)
    if not os.environ.get("NOMON_RUNNER"):
        subprocess.run(["cargo", "build", "--locked", "--manifest-path", MANIFEST], check=True, capture_output=True)


@pytest.fixture(scope="module")
def sanitized(tmp_path_factory) -> Path:
    """The native programs with the address and undefined-behaviour sanitizers."""
    folder = tmp_path_factory.mktemp("sanitized")
    flags = "-fsanitize=address,undefined -fno-sanitize-recover=undefined -g"
    programs = [folder / "pack", folder / "unpack"]
    command = ["make", f"OUT={folder}", f"CC=cc {flags}", f"CXX=c++ {flags}", *programs]
    subprocess.run(command, cwd=HERE, check=True, capture_output=True)
    return folder


SANITIZER_ENV = os.environ | {
    "ASAN_OPTIONS": "exitcode=99:detect_leaks=0:max_allocation_size_mb=1024",
    "UBSAN_OPTIONS": "exitcode=98:print_stacktrace=1",
}


def native(kind: str, first: bytes, second: bytes, folder: Path, build: Path = HERE / "build") -> bytes:
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in (("first", first), ("second", second)):
        (folder / name).write_bytes(content)
    command = [build / kind, folder / "first", folder / "second", folder / "out"]
    done = subprocess.run(command, check=False, env=SANITIZER_ENV, capture_output=True, text=True)
    if done.returncode:
        raise subprocess.CalledProcessError(done.returncode, command, stderr=done.stderr)
    return (folder / "out").read_bytes()


def module(kind: str, first: bytes, second: bytes, new: bytes, folder: Path, limits: dict = LIMITS):
    folder.mkdir(parents=True, exist_ok=True)
    files = {"old": first, "second": second, "module.wasm": (HERE / f"build/{kind}.wasm").read_bytes()}
    for name, content in files.items():
        (folder / name).write_bytes(content)
    entry = {name: {"file": name, "sha256": hashlib.sha256(content).hexdigest()} for name, content in files.items()}
    job = {
        "expect": hashlib.sha256(new).hexdigest() if kind == "unpack" else None,
        "inputs": [entry["old"], entry["second"]],
        "kind": kind,
        "limits": limits | {"output": len(new)},
        "module": entry["module.wasm"],
        "rules": json.loads(subprocess.run([RUNNER, "version"], check=True, capture_output=True).stdout)["fuel"],
        "v": 1,
    }
    (folder / "job.json").write_bytes(formats.dump("job", job))
    (folder / "out").mkdir()
    subprocess.run([RUNNER, "run", folder, folder / "out"], check=False, capture_output=True, timeout=600)
    result = formats.load("result", (folder / "out/result.json").read_bytes(), 100_000)
    return result, (folder / "out/out").read_bytes() if result["code"] == "ok" else None


@pytest.mark.parametrize("case", CASES)
def test_every_dex_and_apk_tree_comes_back_byte_exact(case, tmp_path):
    old, new = map(formats.tree, CASES[case])
    patch = native("pack", old, new, tmp_path / "nat")
    assert len(patch) <= len(new)
    assert native("unpack", old, patch, tmp_path / "unp") == new
    assert module("pack", old, new, new, tmp_path / "wpack")[1] == patch
    assert module("unpack", old, patch, new, tmp_path / "wunpack")[1] == new


def test_index_mapping_beats_plain_byte_diff_on_renumbered_dex(tmp_path):
    """Adding scattered strings and types shifts every table index, file offset, and bytecode operand across 576 methods.
    Plain byte diffing (by hiding the DEX magic) pays for thousands of non-uniformly shifted indices; DEX index mapping
    pays only for the added strings and types."""
    added = tuple(f"s_{i * 9:03d}_added_{i}" for i in range(16)) + tuple(
        f"Lcom/example/Model{i * 8:03d}Added;" for i in range(16)
    )
    dex_old = build_single_dex("039", (), class_count=48, methods_per_class=12)
    dex_new = build_single_dex("039", added, class_count=48, methods_per_class=12)
    dex_patch = native(
        "pack", formats.tree({"classes.dex": dex_old}), formats.tree({"classes.dex": dex_new}), tmp_path / "dex"
    )
    # Mask magic to force plain byte diffing on the exact same change
    plain_old = b"RAW\n" + dex_old[4:]
    plain_new = b"RAW\n" + dex_new[4:]
    plain_patch = native(
        "pack", formats.tree({"classes.dex": plain_old}), formats.tree({"classes.dex": plain_new}), tmp_path / "raw"
    )
    assert len(dex_patch) * 4 < len(plain_patch), f"dex={len(dex_patch)} vs plain={len(plain_patch)}"


def test_multi_dex_spillover_matches_across_shards(tmp_path):
    """Classes moved from classes.dex in v1 into classes2.dex in v2 still match against the old DEX pool."""
    old = {
        "classes.dex": build_single_dex("039", (), 8, 6, class_prefix="Core"),
        "classes2.dex": build_single_dex("039", (), 8, 6, class_prefix="Spilled"),
    }
    # Merge Spilled into classes.dex or swap shards
    new = {
        "classes.dex": build_single_dex("039", ("!_shift",), 8, 6, class_prefix="Spilled"),
    }
    patch = native("pack", formats.tree(old), formats.tree(new), tmp_path / "spill")
    assert native("unpack", formats.tree(old), patch, tmp_path / "unp") == formats.tree(new)
    assert len(patch) < 1500


def test_modules_use_integers_only_and_stay_within_size_limits(tmp_path):
    checked = subprocess.run(
        [sys.executable, HERE / "check_modules.py", HERE / "build/pack.wasm", HERE / "build/unpack.wasm"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    rows = [json.loads(line) for line in checked]
    assert rows[0]["floats"] == 0 and rows[1]["floats"] == 0
    assert rows[0]["bytes"] < 16 * 1024 * 1024
    assert rows[1]["bytes"] < 4 * 1024 * 1024

    # Verify check_modules.py refuses a module containing an f32.const instruction
    # Minimal valid wasm: type ()->(), 1 func, code with f32.const 0; drop; end, export memory+nomon_run
    bad_wasm = (
        b"\0asm\1\0\0\0"
        b"\x01\x04\x01\x60\x00\x00"  # type 0: () -> ()
        b"\x03\x02\x01\x00"  # func 0 -> type 0
        b"\x05\x03\x01\x00\x01"  # memory 1 page
        b"\x07\x16\x02\x06memory\x02\x00\x09nomon_run\x00\x00"
        b"\x0a\x0a\x01\x08\x00\x43\x00\x00\x00\x00\x1a\x0b"  # f32.const 0; drop; end
    )
    (tmp_path / "float.wasm").write_bytes(bad_wasm)
    refused = subprocess.run(
        [sys.executable, HERE / "check_modules.py", tmp_path / "float.wasm"],
        check=False,
        capture_output=True,
    )
    assert refused.returncode != 0 and b"floating-point" in refused.stderr


def test_check_modules_rejects_float_blocktypes_and_float_simd_opcodes(tmp_path):
    wasm_prefix = (
        b"\0asm\1\0\0\0"
        b"\x01\x04\x01\x60\x00\x00"  # type 0: () -> ()
        b"\x03\x02\x01\x00"  # func 0 -> type 0
        b"\x05\x03\x01\x00\x01"  # memory 1 page
        b"\x07\x16\x02\x06memory\x02\x00\x09nomon_run\x00\x00"
    )
    cases = {
        "block_f32": b"\x00\x02\x7d\x00\x0b\x0b",  # block (result f32) unreachable end
        "block_f64": b"\x00\x02\x7c\x00\x0b\x0b",  # block (result f64) unreachable end
        "simd_94_demote": b"\x00\x00\xfd\x5e\x0b",  # unreachable; 0xfd 94
        "simd_105_trunc": b"\x00\x00\xfd\x69\x0b",  # unreachable; 0xfd 105
        "simd_148_nearest": b"\x00\x00\xfd\x94\x01\x0b",  # unreachable; 0xfd 148
        "simd_261_relaxed_madd": b"\x00\x00\xfd\x85\x02\x0b",  # unreachable; 0xfd 261, f32x4 of relaxed SIMD
        # A tail call whose operand would be read as i32.const and hide the f32.const behind it
        "unknown_return_call": b"\x00\x00\x12\x41\x43\x00\x00\x00\x00\x0b",
    }
    for label, body in cases.items():
        code_sec = bytes([0x0A, len(body) + 2, 0x01, len(body)]) + body
        mod_path = tmp_path / f"{label}.wasm"
        mod_path.write_bytes(wasm_prefix + code_sec)
        proc = subprocess.run([sys.executable, HERE / "check_modules.py", mod_path], check=False, capture_output=True)
        why = b"unknown opcode" if label.startswith("unknown") else b"floating-point"
        assert proc.returncode != 0 and why in proc.stderr, f"{label} was not rejected"


def test_check_modules_rejects_a_start_section_foreign_imports_and_float_locals(tmp_path):
    def section(kind: int, content: bytes) -> bytes:
        return bytes([kind]) + counted(content)

    def built_module(source: bytes, name: bytes, start: bytes = b"", local: bytes = b"\0") -> bytes:
        return (
            b"\0asm\1\0\0\0"
            + section(1, b"\1\x60\0\0")
            + section(2, b"\1" + counted(source) + counted(name) + b"\0\0")
            + section(3, b"\1\0")
            + section(5, b"\1\0\1")
            + section(7, b"\2" + counted(b"memory") + b"\2\0" + counted(b"nomon_run") + b"\0\1")
            + start
            + section(10, b"\1" + counted(local + b"\x0b"))
        )

    for content, why in (
        (built_module(b"nomon", b"read"), ""),
        (built_module(b"nomon", b"clock"), "imports nomon.clock"),
        (built_module(b"wasi_snapshot_preview1", b"read"), "imports wasi_snapshot_preview1.read"),
        (built_module(b"nomon", b"read", start=section(8, b"\1")), "start section is forbidden"),
        (built_module(b"nomon", b"read", local=b"\1\1\x7d"), "floating-point local"),
        (built_module(b"nomon", b"read", local=b"\1\1\x7c"), "floating-point local"),
    ):
        (tmp_path / "module.wasm").write_bytes(content)
        command = [sys.executable, HERE / "check_modules.py", tmp_path / "module.wasm"]
        done = subprocess.run(command, check=False, capture_output=True, text=True)
        assert (done.returncode, done.stderr.strip().partition(": ")[2]) == (int(bool(why)), why)


def test_duplicate_map_section_dex_falls_back_to_plain_and_roundtrips_exact(tmp_path):
    dup_dex = duplicate_map_section_dex()
    dup_file = tmp_path / "dup.dex"
    dup_file.write_bytes(dup_dex)
    chk = subprocess.run([HERE / "build/dex_check", dup_file], check=False, capture_output=True, text=True)
    assert chk.returncode == 1
    info = json.loads(chk.stdout)
    assert info["exact"] is False and "duplicate" in info["reason"]

    old = formats.tree({"classes.dex": build_single_dex("039", class_count=2, methods_per_class=2)})
    new = formats.tree({"classes.dex": dup_dex})
    patch = native("pack", old, new, tmp_path / "nat")
    assert native("unpack", old, patch, tmp_path / "unp") == new
    assert module("pack", old, new, new, tmp_path / "wpack")[1] == patch
    assert module("unpack", old, patch, new, tmp_path / "wunpack")[1] == new


def odd_dex_files() -> dict[str, bytes]:
    dex = build_single_dex("039", class_count=2, methods_per_class=2)
    at, entries = map_entries(dex)
    others = [entry for entry in entries if entry[0] != 0x1000]
    # The header's own bytes are declared as call_site_ids, and as the header the zeros behind them.
    later = bytearray(dex[:0x70] + bytes(0x70) + struct.pack("<I", 3))
    for entry in ((0x7, 0, 28, 0), (0x0, 0, 1, 0x70), (0x1000, 0, 1, 0xE0)):
        later += struct.pack("<HHII", *entry)
    struct.pack_into("<I", later, 32, len(later))
    struct.pack_into("<I", later, 52, 0xE0)
    one_handler, too_many = uleb(1) + sleb(-1), uleb(1) + sleb(-(2**31))
    where = dex.index(one_handler, next(entry[3] for entry in entries if entry[0] == 0x2001))
    return {
        "handler that counts -2^31 types": dex[:where] + too_many + dex[where + len(too_many) :],
        "map entry with its unused word": with_word(dex, at + 4, 0x7 << 16),
        "string ids without a string section": without_string_section(dex),
        "header word of 4 GiB": with_word(dex, 104, 0xFFFFFFFF),
        "link offset of 2 GiB without link data": with_word(dex, 48, 0x80000000),
        "map without itself": with_map_in_link_data(dex, others),
        "map entry that points elsewhere": with_map_in_link_data(dex, entries),
        "map entry of the header that points elsewhere": bytes(later),
        "container of 32 parts": bare_container(32),
        "container of 33 parts": bare_container(33),
        "map entry with a count of 4 GiB": with_word(dex, at + 4 + 12 * (len(entries) - 1) + 4, 0xFFFFFFFF),
    } | {
        f"empty section {entries[i][0]:#x}": with_empty_section(dex, i)
        for i in range(1, len(entries) - 1)
        if entries[i][0] != 0x1000
    }


ODD = odd_dex_files()


@pytest.mark.parametrize("what", ODD)
def test_odd_dex_files_come_back_byte_exact(what, sanitized, tmp_path):
    """Files that no compiler writes. What the unpacker would refuse, the packer has to code as plain bytes, and both
    have to predict the same for a section that is named in the map but empty."""
    old = formats.tree({"classes.dex": build_single_dex("039", ("!first",), class_count=2, methods_per_class=2)})
    new = formats.tree({"classes.dex": ODD[what]})
    patch = native("pack", old, new, tmp_path / "pack", sanitized)
    assert native("unpack", old, patch, tmp_path / "unpack", sanitized) == new
    assert (
        native("unpack", new, native("pack", new, old, tmp_path / "back", sanitized), tmp_path / "old", sanitized)
        == old
    )


SHARED = {
    "strings of a later part": (build_v41_container(), with_shared_strings(build_v41_container(("!new",)))),
    "strings of a later part on both sides": (
        with_shared_strings(build_v41_container()),
        with_shared_strings(build_v41_container(("!new",))),
    ),
    "a string in the header": (with_a_string_in_the_header(()), with_a_string_in_the_header(("!x",))),
}


@pytest.mark.parametrize("what", SHARED)
def test_strings_outside_their_section_come_back_byte_exact(what, sanitized, tmp_path):
    """A string id may point anywhere. The unpacker has only the string section when it maps the ids, so the packer has
    to map by that section alone, or the two sides rebuild different files."""
    old, new = (formats.tree({"classes.dex": dex}) for dex in SHARED[what])
    patch = native("pack", old, new, tmp_path / "pack", sanitized)
    assert patch[:1] == b"\0" and len(patch) < len(new) / 2, "not coded as DEX"
    assert native("unpack", old, patch, tmp_path / "unpack", sanitized) == new


def test_a_method_with_65535_tries_stays_within_the_fuel_of_its_size(tmp_path):
    """One look through all handlers for each try took the square of their number, more fuel than a task has."""
    old, new = (
        formats.tree({"classes.dex": build_single_dex("039", extra, 2, 2, many_tries=65535)})
        for extra in ((), ("!early", "Lcom/example/A000Early;"))
    )
    for kind, second in (("pack", new), ("unpack", native("pack", old, new, tmp_path / "patch"))):
        result, out = module(kind, old, second, new, tmp_path / kind, SMALL)
        assert result["code"] == "ok"
        assert out == (new if kind == "unpack" else native("pack", old, new, tmp_path / "again"))


def test_more_old_dex_files_than_a_patch_may_name(tmp_path):
    old = {f"c{i:02}.dex": build_single_dex("039", (f"old{i}",), 2, 2, f"Old{i}") for i in range(12)}
    new = formats.tree({"c00.dex": build_single_dex("039", ("new",), 2, 2, "Old7")})
    patch = native("pack", formats.tree(old), new, tmp_path / "pack")
    assert patch[:1] == b"\0"
    assert native("unpack", formats.tree(old), patch, tmp_path / "unpack") == new


def test_more_old_dex_files_than_the_unpacker_takes(tmp_path):
    many = {f"d{i:04}.dex": bare_container(1) for i in range(4097)}
    dex = build_single_dex("039", class_count=2, methods_per_class=2)
    old, new = formats.tree(many | {"z.dex": dex}), formats.tree(many | {"z.dex": with_word(dex, 104, 7)})
    patch = native("pack", old, new, tmp_path / "pack")
    assert native("unpack", old, patch, tmp_path / "unpack") == new


# --- Hostile and damaged patches -------------------------------------------------------------------------------------

STREAMS = 36  # src/streams.h
META, DEX_META = 0, 26
OP_SAME, OP_NEW, OP_PLAIN, OP_ZIP, OP_DEX = 0, 1, 2, 3, 5
STORED, LZMA, MIXED = 0, 1, 2


def number(value: int) -> bytes:
    out = b""
    while value >= 128:
        out, value = out + bytes([value & 127 | 128]), value >> 7
    return out + bytes([value])


def counted(value: bytes) -> bytes:
    return number(len(value)) + value


def crafted(streams: dict) -> bytes:
    out = b"\0"
    for i in range(STREAMS):
        claimed, method, data = stream if isinstance(stream := streams.get(i, b""), tuple) else (len(stream), 0, stream)
        out += number(claimed) + (bytes([method]) + counted(data) if claimed else b"")
    return out


def zeros(size: int):
    return size, LZMA, lzma.compress(bytes(size), check=lzma.CHECK_NONE, preset=0)


def damaged_cases():
    old, new = map(formats.tree, CASES["apk_update"])
    dex_op = number(1) + counted(b"classes.dex") + bytes([OP_DEX]) + counted(b"classes.dex")
    dex_pool_hdr = number(1) + counted(b"classes.dex")
    return {
        "stream_2gib": (crafted({META: (2**31 - 1, STORED, b"x")}), {"X_MEMORY", "X_TRAP"}),
        "lzma_1gib": (crafted({META: zeros(1 << 30)}), {"X_MEMORY"}),
        "slow_mixed": (crafted({META: (1 << 22, MIXED, b"x")}), {"X_FUEL"}),
        "dex_huge_total_size": (
            crafted({META: dex_op, DEX_META: dex_pool_hdr + number(2**31 - 1) + number(1) + number(0)}),
            {"X_MEMORY", "X_TRAP"},
        ),
        "dex_truncated_meta": (
            crafted({META: dex_op, DEX_META: dex_pool_hdr + number(512) + number(1)}),
            {"X_TRAP"},
        ),
        "dex_overlapping_sections": (
            crafted(
                {
                    META: dex_op,
                    DEX_META: dex_pool_hdr
                    + number(512)
                    + number(1)  # 1 old shard ref
                    + number(0)  # shard idx 0
                    + number(1)  # 1 logical dex
                    + bytes([39, 3])  # ver 39, flags 3
                    + number(512)  # fsize
                    + number(0) * 4  # link_size, link_off, data_size, data_off
                    + bytes([1])  # std header tables
                    + number(2)  # 2 map entries
                    + number(0x0000)
                    + number(0)
                    + number(1)
                    + number(0)
                    + number(0x70)
                    + number(0x0001)
                    + number(0)
                    + number(10)
                    + number(0x20)
                    + number(40),  # offset 0x20 overlaps header!
                }
            ),
            {"X_TRAP"},
        ),
        "dex_sec_offset_past_lend": (
            crafted(
                {
                    META: dex_op,
                    DEX_META: dex_pool_hdr
                    + number(512)
                    + number(1)
                    + number(0)
                    + number(1)
                    + bytes([39, 3])
                    + number(512)
                    + number(0) * 4
                    + bytes([1])
                    + number(3)
                    + number(0x0000)
                    + number(0)
                    + number(1)
                    + number(0)
                    + number(0x70)
                    + number(0x1000)
                    + number(0)
                    + number(1)
                    + number(0x70)
                    + number(40)
                    + number(0x2002)
                    + number(0)
                    + number(1)
                    + number(1024)  # sec.offset > lend (512): triggers lend - sec.offset underflow if unchecked
                    + number(16),
                    27: number(0),  # ST_DEX_ADD: add = 0
                    28: number(16),  # ST_DEX_NEW: extra = 16
                    29: number(0),  # ST_DEX_SEEK: seek = 0
                    35: b"A" * 16,  # ST_DEX_DATA_EXTRA: 16 attacker bytes
                }
            ),
            {"X_TRAP"},
        ),
        "dex_link_off_past_lend": (
            crafted(
                {
                    META: dex_op,
                    DEX_META: dex_pool_hdr
                    + number(512)
                    + number(1)
                    + number(0)
                    + number(1)
                    + bytes([39, 3])
                    + number(512)
                    + number(16)  # link_size = 16
                    + number(1024)  # link_off > lend (512): triggers lend - link_off underflow if unchecked
                    + number(0) * 2
                    + bytes([1])
                    + number(2)
                    + number(0x0000)
                    + number(0)
                    + number(1)
                    + number(0)
                    + number(0x70)
                    + number(0x1000)
                    + number(0)
                    + number(1)
                    + number(0x70)
                    + number(28),
                    27: number(0),  # the copy plan and the bytes that would be written there, as above
                    28: number(16),
                    29: number(0),
                    35: b"A" * 16,
                }
            ),
            {"X_TRAP"},
        ),
        "dex_empty_string_ids_nonzero_count": (
            crafted(
                {
                    META: dex_op,
                    DEX_META: dex_pool_hdr
                    + number(512)
                    + number(1)
                    + number(0)
                    + number(1)
                    + bytes([39, 3])
                    + number(512)
                    + number(0) * 4
                    + bytes([1])
                    + number(3)
                    + number(0x0000)
                    + number(0)
                    + number(1)
                    + number(0)
                    + number(0x70)
                    + number(0x0001)
                    + number(0)
                    + number(500_000)  # count=500000 with byte_len=0 -> OOB read in StrIndex if unchecked
                    + number(0x70)
                    + number(0)
                    + number(0x1000)
                    + number(0)
                    + number(1)
                    + number(0x70)
                    + number(40),
                }
            ),
            {"X_TRAP"},
        ),
        "dex_duplicate_map_section": (
            crafted(
                {
                    META: dex_op,
                    DEX_META: dex_pool_hdr
                    + number(512)
                    + number(1)
                    + number(0)
                    + number(1)
                    + bytes([39, 3])
                    + number(512)
                    + number(0) * 4
                    + bytes([1])
                    + number(4)
                    + number(0x0000)
                    + number(0)
                    + number(1)
                    + number(0)
                    + number(0x70)
                    + number(0x2002)
                    + number(0)
                    + number(0)
                    + number(0x70)
                    + number(0)
                    + number(0x2002)  # duplicate TY_STRING_DATA section in map_list
                    + number(0)
                    + number(0)
                    + number(0x70)
                    + number(0)
                    + number(0x1000)
                    + number(0)
                    + number(1)
                    + number(0x70)
                    + number(52),  # a whole map, so that only the duplicate is wrong
                }
            ),
            {"X_TRAP"},
        ),
        "dex_huge_var_section_count": (
            crafted(
                {
                    META: dex_op,
                    DEX_META: dex_pool_hdr
                    + number(512)
                    + number(1)
                    + number(0)
                    + number(1)
                    + bytes([39, 3])
                    + number(512)
                    + number(0) * 4
                    + bytes([1])
                    + number(3)
                    + number(0x0000)
                    + number(0)
                    + number(1)
                    + number(0)
                    + number(0x70)
                    + number(0x2005)  # TY_ENCODED_ARRAY with huge count and 4-byte section body
                    + number(0)
                    + number(200_000_000)
                    + number(0x70)
                    + number(4)
                    + number(0x1000)
                    + number(0)
                    + number(1)
                    + number(0x74)
                    + number(40),
                    27: number(0),
                    28: number(4),
                    29: number(0),
                    35: b"\x00\x00\x00\x00",
                }
            ),
            {"X_TRAP"},
        ),
        "zip_entry_number_overflow": (
            crafted(
                {
                    META: number(1)
                    + counted(b"assets/inner.zip")
                    + bytes([OP_ZIP])
                    + counted(b"assets/inner.zip")
                    + number(100)
                    + number(30)  # bytes outside the entries: one empty local header
                    + number(2)  # entries
                    + number(0)
                    + number(0) * 2
                    + bytes([2])  # entry 0: new, no data
                    + number(0)
                    + number(0)
                    + number(2**64 - 2),  # entry 1 plus the greatest signed number
                    14: number(0),
                    15: number(30),
                    16: number(0),
                    24: bytes(30),
                }
            ),
            {"X_TRAP"},
        ),
        "varint_overflow": (crafted({META: b"\x80" * 9 + b"\2"}), {"X_TRAP"}),
        "wrong_raw_tree": (old, {"X_HASH"}),
        "oversized_raw_tree": (b"\1" + new, {"X_OUTPUT"}),
    }


DAMAGED = damaged_cases()


@pytest.mark.parametrize("what", DAMAGED)
def test_hostile_patch_ends_cleanly_within_limits(what, tmp_path):
    patch, ends = DAMAGED[what]
    old, new = map(formats.tree, CASES["apk_update"])
    result, _ = module("unpack", old, patch, new, tmp_path / "unpack", SMALL)
    assert result["code"] in ends
    assert result["memory"] is None or result["memory"] <= SMALL["memory"]


def test_truncated_and_bitflipped_patches_never_corrupt_silently(tmp_path):
    old, new = map(formats.tree, CASES["apk_update"])
    patch = native("pack", old, new, tmp_path / "nat")
    cuts = [patch[:size] for size in (0, 1, 3, len(patch) // 2, len(patch) - 1)]
    flips = [patch[:at] + bytes([patch[at] ^ (1 << (at % 8))]) + patch[at + 1 :] for at in range(0, len(patch), 503)]
    for i, bad in enumerate(cuts + flips):
        result, _ = module("unpack", old, bad, new, tmp_path / str(i), SMALL)
        assert result["code"] in ENDS, i
        assert result["code"] != "ok" or i >= len(cuts), i
        assert result["memory"] is None or result["memory"] <= SMALL["memory"]


@pytest.mark.parametrize("what", [what for what, (_, ends) in DAMAGED.items() if ends == {"X_TRAP"}])
def test_native_unpacker_refuses_hostile_patches_without_a_memory_fault(what, sanitized, tmp_path):
    old = formats.tree(CASES["apk_update"][0])
    with pytest.raises(subprocess.CalledProcessError) as ended:
        native("unpack", old, DAMAGED[what][0], tmp_path / what, sanitized)
    assert ended.value.returncode == 1 and ended.value.stderr.startswith("error: "), ended.value.stderr


def dex_patch(total: int, refs: int, part_size: int) -> bytes:
    """One DEX file of `total` bytes from `refs` old files, with one part that has only a header and a map."""
    part = [part_size, 0, 0, 0, 0, 1, 2, 0x0000, 0, 1, 0, 0x70, 0x1000, 0, 1, 0x70, 28]
    head = number(total) + number(refs) + number(0) * refs + number(1) + bytes([39, 3])
    return crafted(
        {
            META: number(1) + counted(b"classes.dex") + bytes([OP_DEX]) + counted(b"classes.dex"),
            DEX_META: number(1) + counted(b"classes.dex") + head + b"".join(map(number, part)),
        }
    )


def test_a_dex_patch_with_wrong_numbers_is_refused_for_that_reason(sanitized, tmp_path):
    old = formats.tree(CASES["apk_update"][0])
    assert native("unpack", old, dex_patch(140, 8, 140), tmp_path, sanitized).startswith(b"classes.dex\x00140\n")
    for patch, why in (
        (dex_patch(140, 0, 140), "bad dex ref count"),
        (dex_patch(140, 9, 140), "bad dex ref count"),
        (dex_patch(140, 1, 141), "dex part outside file"),
        (dex_patch(141, 1, 140), "dex parts do not fill file"),
    ):
        with pytest.raises(subprocess.CalledProcessError) as ended:
            native("unpack", old, patch, tmp_path, sanitized)
        assert (ended.value.returncode, ended.value.stderr.strip()) == (1, f"error: {why}")


def test_dated_hdiffpatch_wasm_fallback_roundtrips_and_rejects_damage(tmp_path):
    """Clause 4: HDiffPatch-as-Wasm fallback is pure-integer, passes check_modules, restores APK trees, and rejects damage."""
    checked = subprocess.run(
        [
            sys.executable,
            HERE / "check_modules.py",
            HERE / "build/fallback/pack.wasm",
            HERE / "build/fallback/unpack.wasm",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    rows = [json.loads(line) for line in checked]
    assert rows[0]["floats"] == 0 and rows[1]["floats"] == 0

    old, new = map(formats.tree, CASES["apk_update"])

    def run_fb(kind: str, first: bytes, second: bytes, sub: Path):
        sub.mkdir(parents=True, exist_ok=True)
        files = {"old": first, "second": second, "module.wasm": (HERE / f"build/fallback/{kind}.wasm").read_bytes()}
        for name, content in files.items():
            (sub / name).write_bytes(content)
        entry = {name: {"file": name, "sha256": hashlib.sha256(content).hexdigest()} for name, content in files.items()}
        job = {
            "expect": hashlib.sha256(new).hexdigest() if kind == "unpack" else None,
            "inputs": [entry["old"], entry["second"]],
            "kind": kind,
            "limits": SMALL | {"output": len(new)},
            "module": entry["module.wasm"],
            "rules": json.loads(subprocess.run([RUNNER, "version"], check=True, capture_output=True).stdout)["fuel"],
            "v": 1,
        }
        (sub / "job.json").write_bytes(formats.dump("job", job))
        (sub / "out").mkdir()
        subprocess.run([RUNNER, "run", sub, sub / "out"], check=False, capture_output=True, timeout=600)
        res = formats.load("result", (sub / "out/result.json").read_bytes(), 100_000)
        return res, (sub / "out/out").read_bytes() if res["code"] == "ok" else None

    p_res, patch = run_fb("pack", old, new, tmp_path / "fb_pack")
    assert p_res["code"] == "ok" and patch is not None and len(patch) < len(new)
    u_res, restored = run_fb("unpack", old, patch, tmp_path / "fb_unpack")
    assert u_res["code"] == "ok" and restored == new

    bad_res, _ = run_fb("unpack", old, patch[: len(patch) // 2], tmp_path / "fb_cut")
    assert bad_res["code"] in {"X_TRAP", "X_HASH"}
