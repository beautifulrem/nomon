# Native binaries and packages

**Reader:** a miner who starts with programs. **Questions:** why does a small change of the source move so many bytes, and what do the package formats add? **Owner:** Nomon maintainers. **Source:** `research/domain-study/results/`, `codecs/start/native/`. **Review:** 2027-01-17.

## One line of source, thousands of bytes

A compiled program is full of addresses. A call says "jump 4,212 bytes back", a table says "the name stands at 0x3f20". Add ten bytes near the front, and everything behind them moves. Each address that crosses the gap changes, although nobody touched the code that uses it.

So most of the changed bytes carry no news. They follow from where the code went. A codec that sends the move once and works out the addresses on both sides saves the rest.

[Courgette](https://www.chromium.org/developers/design-documents/software-updates-courgette/) took this step for Chrome, and [Zucchini](https://chromium.googlesource.com/chromium/src/+/main/components/zucchini/README.md) replaced it. [Our start line](../../codecs/start/native/README.md) does it for 64-bit Arm.

## What an ELF file holds

| Part | Why it changes | What helps |
|---|---|---|
| Code (`.text`) | branches and calls hold distances | Predict each address field from the list of moves |
| Relocations | one entry for each pointer that the loader has to move | Predict them from the same moves |
| Symbols and names | addresses again, and hashes in the names of Rust | Compare names without the hash |
| Exception tables | distances to the code that they describe | Same as code |
| Constants, texts | real changes | Copy, then correct single bytes |

## One example for each format

Measured on 2026-12-23, one recorded update each:

<!-- begin update-examples -->
| Form | Project | Download, bytes | Best general patch | Best patch of our engines |
|---|---|---|---|---|
| Debian package | `yaha` | 41,024 | 13,064 | 11,048 |
| Python wheel | `psycopg-binary` | 4,154,004 | 59,211 | 32,445 |
| container layer | `alpine` | 4,209,212 | 40,528 | 22,743 |
| program | `golangci_golangci-lint` | 14,235,442 | 1,732,428 | 1,155,964 |
<!-- end update-examples -->

In all four rows an engine that knows programs leaves the smaller patch. Without machine code a general tool can win: zstd did for a release of source code (`research/benchmarks/`).

- **Debian packages** are an `ar` archive around compressed tars. We unpack them, so the compression of the package does not hide what stayed the same.
- **Wheels** are ZIP archives. The files inside are what counts.
- **Containers** come in layers, each of them a tar. They are planned as a source and not in use.

## Archives in archives

If an app holds a compressed file, and one byte in it changes, the compressed bytes differ from there on. To send only the byte, the unpacker has to compress again and hit the original exactly. That works if one finds the program and the level that made it. Google's [archive-patcher](https://github.com/google/archive-patcher) does so for zlib. Our tasks open the package itself and leave archives inside closed, so this trick is open to miners.

This finds the level of a zlib stream by trying them all:

<!-- run -->
```sh
uv run --locked python - <<'EOF'
import zlib
text = b"".join(b"line %d of a file\n" % (n * n) for n in range(2000))
packed = zlib.compress(text, 6)
print([level for level in range(10) if zlib.compress(zlib.decompress(packed), level) == packed])
EOF
```

```text
[…6…]
```

## The unpacker is part of the price

For the prototype we measured 21 pairs of Firefox builds (archived, not repeated here). The patch was 1.22 MB where Mozilla's own update had 10.70 MB. With the WebAssembly module of the unpacker included, it was about 1.48 MB. We quote the second number. This is why a share of the unpacker [counts as cost](../spec/verification.md#cost).
