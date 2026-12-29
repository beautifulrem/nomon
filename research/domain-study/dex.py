"""Does Android bytecode need its own codec?

DEX instructions name strings, types, fields and methods by their position in sorted tables, so one
added string renumbers operands all over the file. This rewrites the new file's operands into the old
file's numbering (reversible: the decoder has both name tables) and gives the result to the same
general tool, HDiffPatch. The difference is what a DEX-aware codec can gain at the very least.
"""

import struct

NONE = 0xFFFFFFFF
# units per opcode, from the published Dalvik instruction formats
W = [1] * 256
for r, w in (
    ((0x02,), 2),
    ((0x03,), 3),
    ((0x05,), 2),
    ((0x06,), 3),
    ((0x08,), 2),
    ((0x09,), 3),
    ((0x13,), 2),
    ((0x14,), 3),
    ((0x15, 0x16), 2),
    ((0x17,), 3),
    ((0x18,), 5),
    ((0x19, 0x1A), 2),
    ((0x1B,), 3),
    ((0x1C,), 2),
    ((0x1F, 0x20), 2),
    ((0x22, 0x23), 2),
    ((0x24, 0x25, 0x26), 3),
    ((0x29,), 2),
    ((0x2A, 0x2B, 0x2C), 3),
    (range(0x2D, 0x3E), 2),
    (range(0x44, 0x6E), 2),
    (range(0x6E, 0x79), 3),
    (range(0x90, 0xB0), 2),
    (range(0xD0, 0xE3), 2),
    ((0xFA, 0xFB), 4),
    ((0xFC, 0xFD), 3),
    ((0xFE, 0xFF), 2),
):
    for o in r:
        W[o] = w
KIND = {
    0x1A: "s",
    0x1B: "S",
    0x1C: "t",
    0x1F: "t",
    0x20: "t",
    0x22: "t",
    0x23: "t",
    0x24: "t",
    0x25: "t",
    **dict.fromkeys(range(0x52, 0x6E), "f"),
    **dict.fromkeys([*range(0x6E, 0x73), *range(0x74, 0x79)], "m"),
}


def uleb(b, p):
    r = s = 0
    while True:
        c = b[p]
        p += 1
        r |= (c & 127) << s
        if c < 128:
            return r, p
        s += 7


def put(v):
    o = bytearray()
    while v > 127:
        o.append(v & 127 | 128)
        v >>= 7
    o.append(v)
    return bytes(o)


class Dex:
    def __init__(self, b):
        self.b = b
        h = struct.unpack_from("<20I", b, 32)
        (ns, os_, nt, ot, np_, op, nf, of, nm, om, nc, oc) = h[6:18]
        self.end = oc + 32 * nc
        off = struct.unpack_from(f"<{ns}I", b, os_)
        self.data = min(off) if off else self.end
        self.off = off
        self.s = [b[uleb(b, o)[1] : b.index(0, o + 1) if b[o] else o + 1] for o in off]
        self.tid = struct.unpack_from(f"<{nt}I", b, ot)
        self.t = [self.s[i] for i in self.tid]
        self.proto = [struct.unpack_from("<3I", b, op + 12 * i) for i in range(np_)]
        self.p = [(self.t[r], self.tlist(o)) for _, r, o in self.proto]
        self.fid = [struct.unpack_from("<HHI", b, of + 8 * i) for i in range(nf)]
        self.f = [(self.t[c], self.t[t], self.s[n]) for c, t, n in self.fid]
        self.mid = [struct.unpack_from("<HHI", b, om + 8 * i) for i in range(nm)]
        self.m = [(self.t[c], self.p[p], self.s[n]) for c, p, n in self.mid]
        self.c = [struct.unpack_from("<8I", b, oc + 32 * i) for i in range(nc)]

    def tlist(self, o):
        if not o:
            return ()
        n = struct.unpack_from("<I", self.b, o)[0]
        return tuple(self.t[i] for i in struct.unpack_from(f"<{n}H", self.b, o + 4))


def names(d, old):
    """Index maps from d's numbering to old's; names unknown to old follow after it."""
    out = {}
    for k, a, b in (("s", d.s, old.s), ("t", d.t, old.t), ("p", d.p, old.p), ("f", d.f, old.f), ("m", d.m, old.m)):
        pos = {}
        for i, x in enumerate(b):
            pos.setdefault(x, i)
        n, r = len(b), []
        for x in a:
            if x in pos:
                r.append(pos[x])
            else:
                r.append(n)
                n += 1
        out[k] = r
    return out


def normal(d, old):
    """Streams of d with every table index in old's numbering and offsets as differences."""
    m = names(d, old)
    S, T, P, F, M = (m[k] for k in "stpfm")
    b = d.b
    code, cls, dbg, seen = bytearray(), bytearray(), bytearray(), []
    for c, acc, sup, itf, src, ann, cd, sv in d.c:
        cls += struct.pack(
            "<6I",
            T[c],
            acc,
            NONE if sup == NONE else T[sup],
            NONE if src == NONE else S[src],
            bool(itf),
            bool(ann) | bool(sv) << 1,
        )
        if not cd:
            continue
        p = cd
        n = []
        for _ in range(4):
            v, p = uleb(b, p)
            n.append(v)
        cls += b"".join(map(put, n))
        for g in range(4):
            i = 0
            for _ in range(n[g]):
                v, p = uleb(b, p)
                i += v
                a, p = uleb(b, p)
                cls += put(F[i] if g < 2 else M[i]) + put(a)
                if g > 1:
                    o, p = uleb(b, p)
                    cls.append(bool(o))
                    if o:
                        seen.append(o)
    spans = []
    for o in dict.fromkeys(seen):
        reg, ins, outs, tries, di, size = struct.unpack_from("<4H2I", b, o)
        u = list(struct.unpack_from(f"<{size}H", b, o + 16))
        i = 0
        while i < size:
            x = u[i]
            op = x & 255
            if op == 0 and x:
                if x == 0x100:
                    i += u[i + 1] * 2 + 4
                elif x == 0x200:
                    i += u[i + 1] * 4 + 2
                elif x == 0x300:
                    i += (u[i + 1] * (u[i + 2] | u[i + 3] << 16) + 1) // 2 + 4
                else:
                    i += 1
                continue
            k = KIND.get(op)
            if k == "S":
                v = S[u[i + 1] | u[i + 2] << 16]
                u[i + 1], u[i + 2] = v & 65535, v >> 16
            elif k:
                u[i + 1] = m[k][u[i + 1]] & 65535
            i += W[op]
        code += struct.pack("<4HI", reg, ins, outs, tries, size) + struct.pack(f"<{size}H", *u)
        e = o + 16 + 2 * size
        if tries:
            e += size % 2 * 2
            q = e + 8 * tries
            code += b[e:q]
            n, q = uleb(b, q)
            code += put(n)
            for _ in range(n):
                z, q = uleb(b, q)
                z = z - 128 if z & 64 and z < 128 else z
                code.append(z & 255)
                for _ in range(abs(z)):
                    v, q = uleb(b, q)
                    a, q = uleb(b, q)
                    code += put(T[v]) + put(a)
                if z <= 0:
                    a, q = uleb(b, q)
                    code += put(a)
            e = q
        spans.append((o, e))
        if di:
            dbg += debug(b, di, S, T, spans)
    tables = bytearray()
    tables += struct.pack(f"<{len(d.tid)}I", *(S[i] for i in d.tid))
    tables += b"".join(struct.pack("<3I", S[a], T[r], bool(o)) for a, r, o in d.proto)
    tables += b"".join(struct.pack("<HHI", T[c], T[t], S[n]) for c, t, n in d.fid)
    tables += b"".join(struct.pack("<HHI", T[c], P[p], S[n]) for c, p, n in d.mid)
    rest = bytearray()
    p = d.end
    for o, e in sorted(spans):
        if o > p:
            rest += b[p:o]
        p = max(p, e)
    rest += b[p:]
    return [b[:112], bytes(tables), bytes(cls), bytes(code), bytes(dbg), bytes(rest)]


def debug(b, p, S, T, spans):
    o = p
    r = bytearray()
    v, p = uleb(b, p)
    n, p = uleb(b, p)
    r += put(v) + put(n)

    def idx(p, M):
        v, p = uleb(b, p)
        return put(M[v - 1] + 1 if v else 0), p

    for _ in range(n):
        x, p = idx(p, S)
        r += x
    while True:
        op = b[p]
        p += 1
        r.append(op)
        if op == 0:
            break
        if op in (1, 2, 5, 6):
            v, p = uleb(b, p)
            r += put(v)
        elif op in (3, 4):
            v, p = uleb(b, p)
            r += put(v)
            for M in (S, T, S)[: op - 1]:
                x, p = idx(p, M)
                r += x
        elif op == 9:
            x, p = idx(p, S)
            r += x
    spans.append((o, p))
    return r


def runs(a, b):
    """Three pairs of byte runs from the files of both sides, or nothing where a side has no bytecode.

    `raw` is the bytecode as it is, `dex_aware` the same after the rewrite, `rest` every other file.
    """
    old = [Dex(a[n]) for n in a if n.endswith(".dex") and a[n][:3] == b"dex"]
    new = [Dex(b[n]) for n in b if n.endswith(".dex") and b[n][:3] == b"dex"]
    if not old or not new:
        return None
    pick = {i: old[min(i, len(old) - 1)] for i in range(max(len(old), len(new)))}
    return {
        "raw": [b"".join(d.b for d in x) for x in (old, new)],
        "dex_aware": [
            b"".join(b"".join(c) for c in zip(*[normal(d, pick[i]) for i, d in enumerate(x)], strict=True))
            for x in (old, new)
        ],
        "rest": [b"".join(k.encode() + v for k, v in x.items() if not k.endswith(".dex")) for x in (a, b)],
    }
