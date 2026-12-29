"""Run the complete bounded search, arithmetic checks and smallest failing schedules."""

from .bounds import prove
from .contest import histories
from .protocol import counterexample, search


def main():
    if not __debug__:
        raise RuntimeError("checks require assertions")
    print(f"integer bounds: {prove()} functions")
    words, grant = histories()
    states = edges = ends = 0
    for mask, count in words.items():
        n, m, terminals = search(mask)
        states += count * n
        edges += count * m
        ends += count * terminals
    print(f"3 validators, 3 entries, 3 rounds: states={states} transitions={edges} terminals={ends}")
    for fault, name in (("lost", "lost weight"), ("double", "double payment"), ("early", "early read")):
        why, path = counterexample(fault, grant)
        assert why == name
        print(f"{name} (good, good, good): " + " -> ".join(path))


if __name__ == "__main__":
    main()
