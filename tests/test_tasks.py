import random

import pytest

from spec.codes import Refused
from spec.formats import tagged
from spec.params import domains, load, names, sources
from spec.tasks import eligible, fix, order, project, sample_offset

P = load("testnet")
DAY = 86_400
CUTOFF = 1_798_300_000
BLOCK = "cd" * 32
D = list(domains())


def candidate(name="github.com/a/b", source="debian", domain="native", published=CUTOFF + 10, version="2", **change):
    row = {
        "domain": domain,
        "first_seen": published + 5,
        "licence": "MIT",
        "new_files": [["https://example.org/new", 10, "ab" * 32, "computed"]],
        "old_files": [["https://example.org/old", 10, "cd" * 32, "computed"]],
        "platform": "linux-arm64",
        "project": name,
        "project_since": CUTOFF - 1000 * DAY,
        "published": published,
        "published_from": "test",
        "source": source,
        "v": 1,
        "version_new": version,
        "version_old": "1",
    }
    return row | change


def many(n, domain="native", source="debian", **change):
    return [candidate(f"{domain}/{source}/{i}", source, domain, **change) for i in range(n)]


def supply():
    return [
        *many(20, source="debian"),
        *many(20, source="pypi"),
        *many(20, source="github"),
        *many(40, "android", "fdroid"),
        *many(40, "weights", "huggingface"),
    ]


def refused(code, row):
    with pytest.raises(Refused) as e:
        eligible(row, CUTOFF, P)
    assert e.value.code == code


def test_only_content_from_after_the_cutoff_counts():
    eligible(candidate(published=CUTOFF + 1), CUTOFF, P)
    refused("T_EARLY", candidate(published=CUTOFF))
    refused("T_EARLY", candidate(published=CUTOFF + 1, first_seen=CUTOFF))
    refused("T_EARLY", candidate(published=CUTOFF - 1, first_seen=CUTOFF + 100))  # backdated


def test_a_project_needs_an_age():
    floor = P["project_min_days"] * DAY
    eligible(candidate(project_since=CUTOFF - floor), CUTOFF, P)
    refused("T_PROJECT", candidate(project_since=CUTOFF - floor + 1))


def test_a_source_that_the_rules_do_not_list_supplies_nothing():
    refused("T_TERMS", candidate(source="somewhere"))
    refused("T_TERMS", candidate(source="debian", domain="android"))


def test_one_project_one_candidate_the_first_one():
    later = candidate(published=CUTOFF + 20, version="3")
    first = candidate(published=CUTOFF + 10, version="2")
    elsewhere = candidate(published=CUTOFF + 10, version="2.0", source="pypi")
    assert order([later, elsewhere, first], BLOCK)["native"] == [first]


def test_the_order_follows_the_hash_and_not_the_list():
    rows = supply()
    drawn = order(rows, BLOCK)
    assert [r["project"] for r in drawn["native"]] == sorted(
        {r["project"] for r in rows if r["domain"] == "native"},
        key=lambda name: tagged("select", BLOCK, "native", name.split("/")[1], name),
    )
    random.Random(1).shuffle(rows)
    assert order(rows, BLOCK) == drawn
    assert order(rows, "ce" * 32) != drawn


@pytest.mark.parametrize("wrong", ["", "0x" + BLOCK, BLOCK.upper(), BLOCK[:-1], None, 123])
def test_without_a_block_hash_nothing_is_drawn(wrong):
    with pytest.raises(ValueError, match="block hash"):
        order(supply(), wrong)
    with pytest.raises(ValueError, match="block hash"):
        sample_offset(wrong, "huggingface:a", "ab" * 20, 3 * P["sample_bytes"], P)


def test_selection_is_a_pure_function_of_block_hash_and_candidates():
    rows = supply()
    snapshot = [dict(r) for r in rows]
    drawn_a, state_a, asked_a = walk(rows)
    assert rows == snapshot
    shuffled = [dict(r) for r in rows]
    random.Random(99).shuffle(shuffled)
    drawn_b, state_b, asked_b = walk(shuffled)
    assert (drawn_a, state_a, asked_a) == (drawn_b, state_b, asked_b)


def test_a_listed_subnet_is_one_project_and_its_model_is_drawn():
    (subnet, *_) = names("subnets")
    models = [candidate(subnet, subnet, "weights", CUTOFF + 10 + i, f"{i:040x}") for i in range(30)]
    drawn = {order(models, f"{i:064x}")["weights"][0]["version_new"] for i in range(200)}
    assert all(len(order(models, f"{i:064x}")["weights"]) == 1 for i in range(5))
    assert len(drawn) > 25


def test_two_tasks_of_one_project_in_one_evaluation_are_impossible():
    rows = [candidate("github.com/a/b", s, "native", CUTOFF + i, str(i)) for i, s in enumerate(["debian", "pypi"], 1)]
    drawn = order(rows * 3, BLOCK)["native"]
    assert len({r["project"] for r in drawn}) == len(drawn) == 1


def walk(rows, answer=lambda _domain, _position, _row: ("ok", 1000)):
    """Fetch what `fix` asks for, one after the other, as a validator does."""
    drawn, outcomes, asked = order(rows, BLOCK), {}, []
    while (state := fix(drawn, outcomes, CUTOFF, P))["needed"]:
        domain, position = state["needed"]
        asked.append(state["needed"])
        outcomes[domain, position] = answer(domain, position, drawn[domain][position])
    return drawn, state, asked


def test_a_full_round():
    drawn, state, asked = walk(supply())
    assert [len(state["tasks"][d]) for d in D] == [P["tasks_per_round"]] * 3
    assert not state["few"]
    assert len(asked) == 3 * P["tasks_per_round"]  # nothing is fetched in vain
    chosen = [drawn["native"][i]["source"] for i in state["tasks"]["native"]]
    assert max(chosen.count(s) for s in sources()["native"]) <= P["source_max"]


def test_a_task_that_is_passed_over_uses_up_no_limit():
    def answer(domain, position, row):
        return ("T_GONE", None) if position % 3 == 0 else ("ok", 1000)

    rows = [*many(30, source="debian"), *many(30, source="pypi"), *many(30, source="github")]
    drawn, state, _ = walk(rows, answer)
    taken = state["tasks"]["native"]
    assert len(taken) == P["tasks_per_round"]
    assert not any(i % 3 == 0 for i in taken)
    assert all(state["passed"]["native"][i] in {"T_GONE", "T_PROJECT"} for i in range(max(taken)) if i not in taken)
    chosen = [drawn["native"][i]["source"] for i in taken]
    assert max(chosen.count(s) for s in ("debian", "pypi", "github")) <= P["source_max"]


def test_few_projects_give_no_tasks_at_all():
    _, state, _ = walk(many(P["tasks_per_round"] - 1, "android", "fdroid"))
    assert set(state["few"]) == set(D)
    assert state["tasks"] == {d: [] for d in D}
    _, state, _ = walk(many(P["tasks_per_round"], "android", "fdroid"))
    assert "android" not in state["few"]


def test_a_domain_with_two_sources_has_no_limit_for_one():
    assert len(sources()["weights"]) < P["source_max_from"]
    _, state, _ = walk(many(P["tasks_per_round"], "weights", "huggingface"))
    assert "weights" not in state["few"]


def test_at_most_two_young_projects():
    young = CUTOFF - (P["young_project_days"] * DAY - 1)
    rows = many(40, "android", "fdroid", project_since=young) + [
        candidate(f"android/old/{i}", "fdroid", "android") for i in range(22)
    ]
    drawn, state, _ = walk(rows)
    ages = [drawn["android"][i]["project_since"] for i in state["tasks"]["android"]]
    assert ages.count(young) == P["young_projects_max"]
    assert len(ages) == P["tasks_per_round"]


def test_one_large_task_in_all_domains_together():
    def answer(domain, position, row):
        return "ok", P["large_task_bytes"] + (domain == "native" and position == 0) + (domain == "android")

    _, state, _ = walk([*supply(), *many(40, "android", "fdroid")], answer)
    assert 0 in state["tasks"]["native"]
    assert set(state["passed"]["android"].values()) == {"T_SIZE"}
    assert "android" in state["few"]


def test_a_domain_without_tasks_gives_the_large_place_back():
    rows = [*many(5), *many(40, "android", "fdroid")]  # too few in native software
    _, state, _ = walk(rows, lambda *_: ("ok", P["large_task_bytes"] + 1))
    assert "native" in state["few"]
    assert set(state["passed"]["native"].values()) == {"T_SIZE"}
    assert set(state["passed"]["android"].values()) == {"T_SIZE"}
    _, state, _ = walk(rows, lambda _d, i, _r: ("ok", P["large_task_bytes"] + (i == 3)))
    assert "native" in state["few"]
    assert 3 in state["tasks"]["android"]


def test_a_task_above_the_limit_is_passed_over():
    _, state, _ = walk(supply(), lambda _d, i, _r: ("ok", P["max_task_bytes"] + 1 if i == 1 else 10))
    assert all(state["passed"][d][1] in {"T_SIZE", "T_PROJECT"} for d in D)


@pytest.mark.parametrize(
    ("name", "addresses", "key"),
    [
        ("ripgrep", ["https://github.com/BurntSushi/ripgrep"], "github.com/burntsushi/ripgrep"),
        ("x", ["https://example.org", "https://github.com/A/B.git"], "github.com/a/b"),
        ("x", ["git@gitlab.com:A/B.git"], "gitlab.com/a/b"),
        ("x", ["https://www.github.com/A/B/tree/main/sub#readme"], "github.com/a/b"),
        ("x", ["https://github.com/sponsors/A", "https://github.com/A/B"], "github.com/a/b"),
        ("x", ["https://github.com/A"], "debian:x"),
        ("X", [], "debian:x"),
        ("x", ["https://notgithub.com/A/B", "https://github.com.evil.org/A/B"], "debian:x"),
        ("x", ["https://evil.org/github.com/A/B"], "debian:x"),
    ],
)
def test_project_key(name, addresses, key):
    assert project("debian", name, addresses) == key


def test_a_model_belongs_to_its_publisher_or_to_the_subnet_that_accepted_it():
    link = ["https://github.com/a/b"]
    assert project("huggingface", "Some-Org/Model-1", link) == project("huggingface", "Some-Org/Model-2", [])
    assert project("huggingface", "Some-Org/Model-1", []) == "huggingface:some-org"
    assert project("sn127", "Some-Org/Model-1", link) == project("sn127", "other/model", []) == "sn127"


def test_the_place_of_a_sample_depends_on_the_block():
    n = 3 * P["sample_bytes"]
    places = {sample_offset(f"{i:064x}", "huggingface:a", "ab" * 20, n, P) for i in range(100)}
    assert len(places) == 100
    assert all(o % 4 == 0 and 0 <= o <= n - P["sample_bytes"] for o in places)
    assert sample_offset(BLOCK, "a", "b", P["sample_bytes"], P) == 0
    with pytest.raises(Refused) as e:
        sample_offset(BLOCK, "a", "b", P["sample_bytes"] - 1, P)
    assert e.value.code == "T_SIZE"
