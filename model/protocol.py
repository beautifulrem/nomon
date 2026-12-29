"""Three named validators. Explore the exact product in blocks, without enumerating its individual points."""

from collections import defaultdict, deque
from functools import cache
from graphlib import TopologicalSorter
from math import prod
from typing import NamedTuple


class Box(NamedTuple):
    phase: str = "due"
    chain: str = "absent"
    landed: int = 0
    read: bool = False
    payload: int | None = None
    receipt: int | None = None


def problem(b, mechanism=0):
    if b.landed > 1 or b.landed and b.phase in ("due", "planned", "sending"):
        return "duplicate send"
    if b.phase == "confirmed" and (b.chain, b.landed, b.read, b.receipt) != ("final", 1, True, mechanism):
        return "lost weight"
    if b.phase != "due" and b.payload != mechanism:
        return "wrong plan"


def moves(b, mechanism=0):
    """One durable write or external event. A live signature can still land after the caller dies."""
    match b.phase, b.chain:
        case "due", _:
            yield "plan", b._replace(phase="planned", payload=mechanism)
        case "planned", _:
            yield "prepare", b._replace(phase="sending")
        case "sending", _:
            yield "submit", b._replace(phase="sent", chain="pending")
        case "sent", _:
            yield "timeout", b._replace(phase="unknown")
            if b.chain == "included":
                yield "observe inclusion", b._replace(phase="included")
        case "unknown", "absent":
            yield "read expired", b._replace(phase="planned")
        case "unknown" | "included", "final":
            yield "read LastUpdate", b._replace(phase="final")
        case "final", _:
            yield "read weights", b._replace(phase="confirmed", read=True)
            yield "read pending commit", b._replace(phase="committed")
        case "committed", _:
            yield "read reveal", b._replace(phase="confirmed", read=True)


def chain(b):
    if b.chain == "pending":
        yield "expire", b._replace(chain="absent")
        yield "include", b._replace(chain="included")
    if b.chain == "included":
        yield "finality", b._replace(chain="final", landed=b.landed + 1, receipt=b.payload)


def restart(b, fault):
    if b.phase in ("sending", "sent"):
        return b._replace(phase="confirmed" if fault == "lost" else "unknown")
    return b


class Local(NamedTuple):
    round: int = 0
    phase: str = "open"
    down: bool = False
    boxes: tuple = ()
    copies: int = 0


def publisher(s, fault):
    if s.down:
        yield "recover", s._replace(down=False, boxes=tuple(restart(b, fault) for b in s.boxes))
    else:
        yield "crash", s._replace(down=True)
        if all(b.phase == "confirmed" for b in s.boxes):
            yield "weighed", Local(s.round, "weighed")
    for i, b in enumerate(s.boxes):
        for events in (chain(b),) if s.down else (chain(b), moves(b, i)):
            for action, after in events:
                pair = s.boxes[:i] + (after,) + s.boxes[i + 1 :]
                yield f"m{i} {action}", s._replace(boxes=pair)


def converge(back, targets, size):
    """Least fixed point of states with a finite continuation to the target."""
    seen = set(targets)
    todo = list(seen)
    while todo:
        for prev in back[todo.pop()]:
            if prev not in seen:
                seen.add(prev)
                todo.append(prev)
    assert len(seen) == size, "unrecoverable state"


@cache
def publication():
    first = Local(phase="published", boxes=(Box(), Box()), copies=1)
    seen, queue = {first}, deque([first])
    back, ends, edges = defaultdict(set), set(), 0
    progress = TopologicalSorter()
    while queue:
        s = queue.popleft()
        for i, box in enumerate(s.boxes):
            assert not problem(box, i), (s, problem(box, i))
        for action, nxt in publisher(s, None):
            if action == "weighed":
                assert all(b.landed == 1 and b.phase == "confirmed" for b in s.boxes)
                ends.add(s)
                continue
            edges += 1
            if action != "crash" and not action.endswith("expire"):
                progress.add(nxt, s)
            back[nxt].add(s)
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    converge(back, ends, len(seen))
    assert len(list(progress.static_order())) == len(seen)
    assert len(ends) == 1
    return len(seen), edges


STEPS = (
    "open",
    "collecting",
    "listed",
    "selected",
    "running",
    "result",
    "committed",
    "compared",
    "scored",
    "published",
    "weighed",
)
READ = {"committed": "exchange", "missed": "verified replay"}
READY = {*READ, "compared", "scored", "published", "weighed"}


def ready(group, r, phase):
    if phase == "missed":
        a, leader = group[0]
        return a > r or a == r and leader in ("published", "weighed")
    return all(a > r or a == r and p in READY for a, p in group)


def advance(group, i, voids):
    """Guards see only durable phases. Validator zero supplies the common list and the replay archive."""
    r, phase = group[i]
    if phase == "done":
        return
    if phase in ("weighed", "void"):
        yield "advance", (r + 1, "done" if r + 1 == len(voids) else "open")
        return
    if phase == "collecting" and voids[r]:
        yield "void", (r, "void")
        return
    if phase == "selected" and i:
        yield "miss file", (r, "missed")
    if phase in READ:
        if ready(group, r, phase):
            yield READ[phase], (r, "compared")
        return
    after = STEPS[STEPS.index(phase) + 1]
    yield after, (r, after)


def block(phase):
    """Cardinality and internal directed edges. Crash and restart are internal in every durable phase."""
    if phase == "published":
        return publication()
    return (1, 0) if phase == "done" else (2, 2)


class Count(NamedTuple):
    states: int
    transitions: int
    terminals: int


@cache
def search(voids, validators=3):
    initial = ((0, "open"),) * validators
    queue, seen = deque([initial]), {initial}
    back, ends = defaultdict(set), set()
    states = edges = 0
    while queue:
        group = queue.popleft()
        sizes = [block(p) for _, p in group]
        width = prod(n for n, _ in sizes)
        states += width
        if all(p == "done" for _, p in group):
            ends.add(group)
        for i, (n, internal) in enumerate(sizes):
            contexts = width // n
            edges += internal * contexts
            for action, step in advance(group, i, voids):
                if step[1] == "compared":
                    assert group[i][1] in READ
                nxt = group[:i] + (step,) + group[i + 1 :]
                edges += contexts
                back[nxt].add(group)
                if nxt not in seen:
                    queue.append(nxt)
                    seen.add(nxt)
    converge(back, ends, len(seen))
    assert len(list(TopologicalSorter(back).static_order())) == len(seen)
    assert len(ends) == 1
    return Count(states, edges, len(ends))


def concrete(state, voids, fault=None):
    group = tuple((s.round, s.phase) for s in state)
    for i, s in enumerate(state):
        for action, after in local(group, i, s, voids, fault):
            yield f"v{i} {action}", state[:i] + (after,) + state[i + 1 :]


def local(group, i, s, voids, fault):
    if s.phase == "published":
        yield from publisher(s, fault)
    elif s.down:
        repeat = fault == "double" and s.phase == "scored"
        yield "recover", s._replace(down=False, copies=s.copies + repeat)
    elif s.phase != "done":
        yield "crash", s._replace(down=True)
        if (s.phase, fault) == ("result", "early") and (s.round, "committed") in group:
            yield "read before commit", s._replace(phase="compared")
        for action, (r, phase) in advance(group, i, voids):
            boxes = (Box(), Box()) if phase == "published" else ()
            yield action, Local(r, phase, False, boxes, int(phase in ("scored", "published")))


def counterexample(fault, grant):
    """Uncompressed BFS. A fault in the first paying round needs no subsequent environment choices."""
    root = (Local(),) * 3
    queue, seen = deque([(root, [])]), {root}
    while queue:
        state, trace = queue.popleft()
        for action, nxt in concrete(state, (False,), fault):
            path = [*trace, action]
            if any((a.phase, b.phase) == ("result", "compared") for a, b in zip(state, nxt, strict=True)):
                return "early read", path
            for s in nxt:
                if s.copies * grant > grant:
                    return "double payment", [*path, f"{s.copies} x {grant} > {grant} ppm"]
                for i, b in enumerate(s.boxes):
                    if why := problem(b, i):
                        return why, [*path, str(b)]
            if nxt not in seen:
                seen.add(nxt)
                queue.append((nxt, path))
    raise AssertionError(f"undetected fault: {fault}")
