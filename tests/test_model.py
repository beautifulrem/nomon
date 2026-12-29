"""SPEC-09. Run the same exhaustive checks as the command line."""

from model.__main__ import main
from model.bounds import prove
from model.contest import initial, score
from model.protocol import Box, Local, concrete, moves, problem, search


def test_reusing_the_ladder_cache_preserves_coverage():
    assert prove() == prove()


def test_exhaustive_search_and_controls(capsys):
    main()
    output = capsys.readouterr().out
    assert "states=81203717274 transitions=658463176376 terminals=216" in output
    assert "integer bounds: 121 functions" in output
    assert "lost weight" in output and "crash" in output
    assert "double payment" in output and "early read" in output


def test_unknown_must_resolve_the_old_send():
    assert problem(Box("confirmed", "absent", 0)) == "lost weight"
    assert problem(Box("sending", "final", 2)) == "duplicate send"
    assert problem(Box("confirmed", "final", 1, True, 1, 0), 1) == "lost weight"
    assert [b.phase for _, b in moves(Box("unknown", "absent", 0))] == ["planned"]
    assert [b.phase for _, b in moves(Box("unknown", "final", 1))] == ["final"]


def test_block_counts_against_uncompressed_graph():
    for mask, validators in (((False,), 1), ((True,), 3)):
        root = (Local(),) * validators
        seen, queue = {root}, [root]
        edges = ends = 0
        while queue:
            state = queue.pop()
            successors = list(concrete(state, mask))
            edges += len(successors)
            ends += not successors
            for _, nxt in successors:
                if nxt not in seen:
                    seen.add(nxt)
                    queue.append(nxt)
        assert search(mask, validators) == (len(seen), edges, ends)


def test_shadow_ledger_sees_growth_and_forfeiture():
    first = score(initial(), "good")
    second = score(first, "good")
    third = score(second, "remove")
    assert [row["entry"][1] for row in third.book if row["kind"] == "record"] == list("ABC")
    assert any(row["kind"] == "gain" for row in second.book)
    assert third.state["domains"]["native"]["line"][0]["spent_ppm"] > 0
