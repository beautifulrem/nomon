"""JSON that a stranger wrote. All who have to agree read it with `loads`.

Python follows nested brackets until the stack of the thread is full, and that differs from machine to machine: 3,483
levels in 512 KiB, 58,096 in 8 MiB (Python 3.14.11, macOS). So one validator would read a file that another refuses.
`loads` counts the brackets before it parses. For the files of docs/formats.md, `spec.formats.load` gives the same on
every stack, because none of their forms has room for a deep value.
"""

import json
import re
from itertools import accumulate

# Brackets open at the same time, in JSON and in a licence. In the replies and headers that we recorded there are at most
# 9, and a thread with 256 KiB has room for 1,662.
MAX_BRACKETS = 32
# A text, closed or not, or anything else that is no bracket. Possessive, so that no input takes more than one pass.
NO_BRACKET = re.compile(r'"[^"\\]*+(?:\\.[^"\\]*+)*+"?|[^\[\]{}"]++', re.DOTALL)


def loads(data: bytes | str, **options):
    """`json.loads` for UTF-8, and a ValueError for what is nested too deeply."""
    text = data if isinstance(data, str) else data.decode()
    if max(accumulate((c in "[{") - (c in "]}") for c in NO_BRACKET.sub("", text)), default=0) > MAX_BRACKETS:
        raise ValueError("nested too deeply")
    return json.loads(text, **options)
