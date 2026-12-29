import json
from compression import zstd
from copy import deepcopy
from datetime import UTC, datetime
from urllib.parse import urlencode

import pytest

from nomon.sources.huggingface import FIELDS, HUB, QUERY, WEIGHTS

LIST = f"{HUB}/api/models?{urlencode(QUERY, doseq=True)}"
GOOD, SUBFOLDERS = (
    "example-one/silas-embedding-0.6b",
    "example-two/FinAI",
)  # the second one has weights in subfolders only
BASE = "Qwen/Qwen3-Embedding-0.6B"


def seconds(date: str) -> int:
    return int(datetime.strptime(date, "%Y-%m-%d %H:%M:%S").replace(tzinfo=UTC).timestamp())


@pytest.fixture
def hub(site):
    """The list as it was on 2026-12-24. The memory begins with a list that ends before all of it."""
    site = site("huggingface")
    site.replies = json.loads((site.recorded / "replies.json").read_text())
    site.models = site.replies["list"]

    def publish(name: str) -> None:
        model = next((m for m in site.models if m["id"] == name), None) or site.replies[f"model {name}"]
        tree = f"{HUB}/api/models/{name}/tree/{model['sha']}?recursive=true&expand=true"
        site.pages[tree] = site.replies[f"tree {name}"]
        site.pages[f"{HUB}/api/models/{name}?{urlencode({'expand': FIELDS}, doseq=True)}"] = model

    for name in (GOOD, BASE, SUBFOLDERS, "Qwen/Qwen3-0.6B-Base"):
        publish(name)
    for owner in ("example-one", "example-two"):
        oldest = urlencode({"author": owner, "sort": "createdAt", "direction": 1, "limit": 1})
        site.pages[f"{HUB}/api/models?{oldest}"] = site.replies[f"account {owner}"]
    site.pages[LIST] = [{**site.models[-1], "id": "example/old", "lastModified": "2026-12-24T05:00:00.000Z"}]
    site.publish = publish
    return site


def test_an_open_model_is_paired_with_the_base_that_it_names(hub):
    assert hub.run() == []
    before = hub.now
    hub.pages[LIST] = hub.models
    (row,) = hub.run(120)
    assert (row["name"], row["licence"], row["platform"]) == (GOOD, "apache-2.0", "any")
    commit = hub.replies[f"tree {GOOD}"][-1]["lastCommit"]["id"]
    assert row["version_new"] == commit != next(m["sha"] for m in hub.models if m["id"] == GOOD)
    assert row["new_files"] == [
        [
            f"{HUB}/{GOOD}/resolve/{commit}/model.safetensors",
            1191586112,
            hub.replies[f"tree {GOOD}"][-1]["lfs"]["oid"],
            "stated",
        ]
    ]
    assert row["old_files"][0][0].startswith(f"{HUB}/{BASE}/resolve/{row['version_old']}/")
    assert row["published"] == seconds("2026-12-24 00:44:23")  # of the weights; the page was edited later
    assert row["project_since"] == seconds("2026-05-23 04:08:25")
    assert (row["first_seen"], row["absent"]) == (hub.now, before)
    assert hub.last["items_gone"] == {SUBFOLDERS: f"{SUBFOLDERS} has no weight files at its top"}
    assert not [url for url in hub.asked if "example/" in url]  # gated, closed licence, adapter, no licence


def test_an_edit_of_the_page_is_no_new_version(hub):
    hub.run()
    hub.pages[LIST] = hub.models
    hub.run(120)
    edited = deepcopy(next(m for m in hub.models if m["id"] == GOOD)) | {
        "lastModified": "2026-12-25T10:00:00.000Z",
        "sha": "e" * 40,
    }
    hub.pages[LIST] = [edited, *hub.models]
    hub.pages[f"{HUB}/api/models/{GOOD}/tree/{'e' * 40}?recursive=true&expand=true"] = hub.replies[f"tree {GOOD}"]
    assert hub.run(120) == []
    assert len(hub.asked) == 2


def test_a_model_behind_a_request_form_is_left_out(hub):
    hub.run()
    hub.pages[LIST] = [{**model, "gated": "auto"} for model in hub.models]
    assert hub.run(120) == []
    assert hub.last["requests"] == 1


def test_the_last_commit_that_touched_any_part_counts(hub):
    hub.run()
    hub.pages[LIST] = hub.models
    tree = hub.replies[f"tree {GOOD}"]
    second = deepcopy(tree[-1]) | {"path": "model-00002-of-00002.safetensors"}
    second["lastCommit"] = {"id": "f" * 40, "date": "2026-12-24T03:00:00.000Z"}
    tree[-1]["path"] = "model-00001-of-00002.safetensors"
    tree.append(second)
    (row,) = hub.run(120)
    assert (row["version_new"], len(row["new_files"])) == ("f" * 40, 2)
    assert row["published"] == seconds("2026-12-24 03:00:00")


@pytest.mark.parametrize(
    "change",
    [
        {"gated": "manual"},
        {"tags": ["license:gemma"]},
        {"tags": []},
        {"tags": ["license:apache-2.0", "license:other"]},
        {"tags": ["license:apache-2.0", "license:mit"]},
        {"tags": ["license:apache-2.0", "peft"]},
        {"tags": ["license:apache-2.0", "lora"]},
        {"tags": ["license:apache-2.0", "base_model:adapter:Qwen/Qwen3-0.6B-Base"]},
    ],
)
def test_a_base_that_is_not_open_gives_no_pair(hub, change):
    hub.run()
    hub.pages[LIST] = hub.models
    hub.replies[f"model {BASE}"] |= change
    hub.publish(BASE)
    assert hub.run(120) == []
    assert hub.last["items_failed"] == {}


@pytest.mark.parametrize(
    "extra_tags",
    [
        ["license:other"],
        ["license:mit"],
        ["peft", "base_model:adapter:Qwen/Qwen3-Embedding-0.6B"],
        ["lora"],
        ["qlora"],
        ["adapter-transformers"],
    ],
)
def test_ambiguous_licence_or_mixed_adapter_tags_on_model_give_no_pair(hub, extra_tags):
    hub.run()
    good = deepcopy(next(m for m in hub.models if m["id"] == GOOD))
    good["tags"] = [*good["tags"], *extra_tags]
    hub.pages[LIST] = [good, *(m for m in hub.models if m["id"] != GOOD)]
    assert hub.run(120) == []


def test_a_base_that_changed_after_the_model_gives_no_pair(hub):
    hub.run()
    hub.pages[LIST] = hub.models
    hub.replies[f"tree {BASE}"][-1]["lastCommit"]["date"] = "2026-12-24T00:44:24.000Z"
    assert hub.run(120) == []


def test_two_licences_are_both_named(hub):
    hub.run()
    hub.pages[LIST] = hub.models
    hub.replies[f"model {BASE}"]["tags"] = ["license:mit"]
    assert [row["licence"] for row in hub.run(120)] == ["apache-2.0 AND mit"]


def test_after_a_long_pause_all_pages_are_read(hub, monkeypatch):
    """The list is cut into pages; the header Link leads to the next one."""
    hub.run()
    first, second = hub.models[:3], hub.models[3:]
    hub.pages |= {LIST: first, f"{LIST}&cursor=x": second}
    answer = type(hub).__call__

    def with_link(self, url, **limits):
        reply = answer(self, url, **limits)
        if url == LIST:
            reply.headers["link"] = f'<{LIST}&cursor=x>; rel="next"'
        return reply

    monkeypatch.setattr(type(hub), "__call__", with_link)
    assert [row["name"] for row in hub.run(600)] == [GOOD]
    assert hub.run(120) == []
    assert len(hub.asked) == 1 + len([m for m in hub.models[:1] if m["id"] in (GOOD, SUBFOLDERS)])


def test_the_names_that_the_usual_library_loads():
    import re

    names = [
        "model.safetensors",
        "model-00001-of-00002.safetensors",
        "model.safetensors-00001-of-00002.safetensors",
        "adapter_model.safetensors",
        "consolidated.safetensors",
        "checkpoint/model.safetensors",
        "model.fp16.safetensors",
    ]
    assert [bool(re.fullmatch(WEIGHTS, name)) for name in names] == [True] * 3 + [False] * 4


def test_a_source_that_limits_us_is_obeyed_and_the_queue_stays(hub):
    hub.run()
    hub.pages[LIST] = hub.models
    good = hub.pages.copy()
    for url in hub.pages:
        if "/tree/" in url:
            hub.pages[url] = 429
    assert hub.run(120) == []
    assert (hub.last["outcome"], hub.last["waiting"]) == ("wait", 2)
    hub.pages = good
    assert len(hub.run(120)) == 1


@pytest.mark.parametrize(
    ("weights", "history", "look"),
    [
        ("the same", "kept", 0),  # only the page was edited since the first look
        ("others", "kept", 2),  # committed before the first look and pushed after it: the date says nothing
        ("others", "gone", 2),
    ],
)
def test_a_model_that_is_listed_again_before_it_was_read_keeps_its_first_sight(hub, weights, history, look):
    """Listed three times: twice while the source limits us, and then with a page that was edited twice."""
    hub.run()
    looks = [hub.now]
    model, tree = next(m for m in hub.models if m["id"] == GOOD), deepcopy(hub.replies[f"tree {GOOD}"])
    others, trees = [m for m in hub.models if m["id"] != GOOD], hub.pages.copy()
    for sha, date in ((model["sha"], model["lastModified"]), ("d" * 40, "2026-12-25T15:00:00.000Z")):
        hub.pages = {**trees, f"{HUB}/api/models/{GOOD}/tree/{sha}?recursive=true&expand=true": 429}
        hub.pages[LIST] = [model | {"sha": sha, "lastModified": date}, *others]
        assert hub.run(120) == []
        looks.append(hub.now)
    if weights == "others":
        tree[-1]["lastCommit"] = {"id": "f" * 40, "date": "2026-12-25T13:00:00.000Z"}
    if history == "gone":
        del trees[f"{HUB}/api/models/{GOOD}/tree/{model['sha']}?recursive=true&expand=true"]
    hub.pages = {**trees, f"{HUB}/api/models/{GOOD}/tree/{'e' * 40}?recursive=true&expand=true": tree}
    hub.pages[LIST] = [model | {"sha": "e" * 40, "lastModified": "2026-12-25T17:00:00.000Z"}, *others]
    (row,) = hub.run(120)
    looks.append(hub.now)
    assert row["version_new"] == tree[-1]["lastCommit"]["id"]
    assert (row["absent"], row["first_seen"]) == (looks[look], looks[look + 1])
    listed = json.loads(zstd.decompress((hub.folder / "days" / row["raw"]).read_bytes()))
    assert listed[0]["sha"] == (model["sha"] if look == 0 else "e" * 40)


def test_weights_first_shown_on_a_middle_look_keep_that_first_sight(hub):
    """Three looks with weights A, B, B and two rate limits: the second look showed B first."""
    hub.run()
    model = next(m for m in hub.models if m["id"] == GOOD)
    others = [m for m in hub.models if m["id"] != GOOD]
    trees = hub.pages.copy()
    middle, last = "d" * 40, "e" * 40

    def url(sha):
        return f"{HUB}/api/models/{GOOD}/tree/{sha}?recursive=true&expand=true"

    hub.pages[LIST] = [model, *others]
    hub.pages[url(model["sha"])] = 429
    assert hub.run(120) == []
    before = hub.now
    hub.pages[LIST] = [model | {"sha": middle, "lastModified": "2026-12-25T15:00:00.000Z"}, *others]
    hub.pages[url(middle)] = 429
    assert hub.run(120) == []
    first = hub.now
    # Seeing the same revision again before it can be read must not move its first sight forward.
    hub.pages[LIST] = [model | {"sha": middle, "lastModified": "2026-12-25T16:00:00.000Z"}, *others]
    assert hub.run(120) == []

    tree = deepcopy(hub.replies[f"tree {GOOD}"])
    tree[-1]["lastCommit"] = {"id": "f" * 40, "date": "2026-12-25T15:00:00.000Z"}
    hub.pages = {**trees, url(middle): tree, url(last): tree}
    hub.pages[LIST] = [model | {"sha": last, "lastModified": "2026-12-25T17:00:00.000Z"}, *others]
    (row,) = hub.run(120)
    raw = json.loads(zstd.decompress((hub.folder / "days" / row["raw"]).read_bytes()))
    assert (row["absent"], row["first_seen"], raw[0]["sha"]) == (before, first, middle)


def test_waiting_revisions_are_bounded_by_the_terms(hub, limit):
    limit("huggingface", most_looks=2)
    hub.run()
    model = next(m for m in hub.models if m["id"] == GOOD)
    others = [m for m in hub.models if m["id"] != GOOD]
    trees = hub.pages.copy()
    first, second, third = "c" * 40, "d" * 40, "e" * 40

    def url(sha):
        return f"{HUB}/api/models/{GOOD}/tree/{sha}?recursive=true&expand=true"

    for sha, date in ((first, "2026-12-25T14:00:00.000Z"), (second, "2026-12-25T15:00:00.000Z")):
        hub.pages = {**trees, url(sha): 429}
        hub.pages[LIST] = [model | {"sha": sha, "lastModified": date}, *others]
        assert hub.run(120) == []
    kept = hub.now
    tree = hub.replies[f"tree {GOOD}"]
    hub.pages = {**trees, url(first): tree, url(second): tree, url(third): tree}
    hub.pages[LIST] = [model | {"sha": third, "lastModified": "2026-12-25T17:00:00.000Z"}, *others]
    (row,) = hub.run(120)
    assert row["first_seen"] == kept
