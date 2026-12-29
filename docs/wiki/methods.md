# Methods

**Reader:** a miner who looks for the next idea. **Questions:** which ideas make patches small, and how can I try each in a minute? **Owner:** Nomon maintainers. **Source:** `codecs/guest/`, `codecs/start/`. **Review:** 2027-01-17.

Every good patch does four things: find what is old, undo what moved, make the rest small numbers, and code them well. Each example below runs with Python alone. `cost` is what a perfect coder without memory would need for the bytes.

## Find what is old

The new file is cut into pieces that the old one has, and pieces that are new. An index of short pieces finds the places. Longer matches that tolerate single wrong bytes save more, as [bsdiff](https://www.daemonology.net/bsdiff/) showed.

<!-- run -->
```sh
uv run --locked python - <<'EOF'
from difflib import SequenceMatcher
old = b"the quick brown fox jumps over the lazy dog"
new = b"the quick red fox jumps over the lazy dogs"
for kind, a, b, c, d in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
    print(f"copy {b - a} from {a}" if kind == "equal" else f"new {new[c:d].decode()!r}")
EOF
```

```text
copy 10 from 0
…
copy 28 from 15
new 's'
```

## Undo what moved

A call holds a distance. If the target moves and the caller does not, every call to it changes. Send the move once and correct the calls on both sides.

<!-- run -->
```sh
uv run --locked python - <<'EOF'
callers = range(0, 4000, 4)
old = [5000 - at for at in callers]
new = [5012 - at for at in callers]
moved = 12
print("changed calls:", sum(a != b for a, b in zip(old, new)))
print("after the move is known:", sum(a + moved != b for a, b in zip(old, new)))
EOF
```

```text
changed calls: 1000
after the move is known: 0
```

## Numbers instead of bytes

The bits of a floating-point number, read as an integer, keep the order of the numbers. Neighbours differ by 1. A difference of such integers is small where an XOR of the same bits can be large, for example across a power of two.

<!-- run -->
```sh
uv run --locked python - <<'EOF'
import struct
def bits(number):
    return struct.unpack(">H", struct.pack(">f", number)[:2])[0]
below, above = bits(0.99609375), bits(1.0)
print("difference", above - below, "xor", above ^ below)
EOF
```

```text
difference 1 xor 255
```

Tools for floating-point data have done this for years. [ULPack](https://arxiv.org/abs/2610.14184) adds the next step: the exponent of the old number says how large the difference will probably be, so the coder can expect it. Our start line for AI weights uses both.

## Byte planes

In a list of 16-bit numbers the front bytes resemble each other, and the back bytes look random. Apart from each other, the front bytes cost almost nothing.

<!-- run -->
```sh
uv run --locked python - <<'EOF'
import math, random
from collections import Counter
def cost(data):
    return round(-sum(n * math.log2(n / len(data)) for n in Counter(data).values()) / 8)
draw = random.Random(1)
numbers = [15000 + draw.randrange(200) for _ in range(5000)]
front, back = bytes(n >> 8 for n in numbers), bytes(n & 255 for n in numbers)
print("mixed", cost(front + back) // 100 * 100, "apart", (cost(front) + cost(back)) // 100 * 100)
EOF
```

```text
mixed 6500 apart 5300
```

## Code the rest

A coder spends few bits on what it expects. An adaptive range coder learns while it goes, and a context tells it more: the byte before, the size of the old number, whether the neighbour changed. `codecs/guest/src/range.rs` has one that a codec can use as it is. Mixing several predictions is stronger and costs fuel.

## Stay within the time

Each idea costs fuel, and the unpacker has less than the packer. The [sandbox](../spec/sandbox.md#numbers) has the limits, and `nomon score` prints what was used. Search in the packer. Let the unpacker only follow.
