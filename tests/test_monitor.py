"""The outside monitor (OBS-04): faults that we plant in a chain that answers from a table. No test leaves this machine."""

import json
import threading
import time
import tomllib
from typing import Any

import pytest

from nomon import monitor, pause
from nomon.chain import CHECKED_RUNTIMES, MECHANISM_STEP
from spec.codes import Refused
from spec.entries import cutoff_block
from spec.params import load
from tests.test_links import ROOT
from tests.test_state import _write_round

TEMPO, STEP, T0 = 360, 12, 1_798_000_000
ONE, TWO, VALIDATOR = "wss://one", "wss://two", "hot-1"
NETWORK: dict[str, Any] = {
    "genesis": "0xaa",
    "netuid": 7,
    "first_cutoff": 1_000,
    "block_seconds": STEP,
    "endpoints": [ONE, TWO],
    "validators": [{"hotkey": VALIDATOR}],
}
P = load("testnet")
ROUNDS = "https://host.example/rounds"


class Endpoint:
    """One endpoint of a chain with blocks of 12 seconds. `sent`: for each mechanism the blocks in which our validator
    set weights."""

    def __init__(
        self,
        head,
        sent=((), ()),
        genesis="0xaa",
        fork="",
        keys=("hot-0", VALIDATOR),
        hidden=(),
        runtime=CHECKED_RUNTIMES[-1],
    ):
        self.finalized_block, self.sent, self.genesis = head, sent, genesis
        self.fork, self.keys, self.hidden, self.runtime = fork, keys, hidden, runtime

    def query(self, item, params: Any = (), block=None):
        pallet, name = item
        block = self.finalized_block if block is None else block
        if block > self.finalized_block:
            raise OSError(f"unknown block {block}")
        if name in self.hidden:
            return None
        if pallet == "SubtensorModule" and name in ("LastUpdate", "Weights"):
            mechanism = (params[0] - 7) // MECHANISM_STEP
            before = [at for at in self.sent[mechanism] if at <= block]
            if name == "Weights":
                return [(0, 65_535)] if before and params[1] == self.keys.index(VALIDATOR) else []
            return [max(before, default=5) if key == VALIDATOR else 3 for key in self.keys]
        return {
            "BlockHash": self.genesis,
            "ParentHash": f"0x{block - 1:x}{self.fork}",
            "Now": (T0 + STEP * block) * 1_000,
            "Tempo": TEMPO,
            "LastEpochBlock": block // TEMPO * TEMPO,
            "MechanismCountCurrent": 2,
            "SubnetworkN": len(self.keys),
            "LastRuntimeUpgrade": {"spec_version": self.runtime, "spec_name": "node-subtensor"},
        }[name]

    def query_batch(self, item, keys, block=None):
        assert item[1] == "Keys"
        return [self.keys[uid] for _, uid in keys]


def look(one, two, now=None, canaries=(), **more):
    """What the monitor says at the moment of block `now`. An endpoint that is an error does not answer."""
    ends = {ONE: one, TWO: two}

    def connect(url):
        if isinstance(ends[url], Exception):
            raise ends[url]
        return ends[url]

    now = now or max(end.finalized_block for end in ends.values() if isinstance(end, Endpoint))
    *_, last = monitor.looks("testnet", NETWORK | more, P, canaries, connect=connect, clock=lambda: T0 + STEP * now)
    return last


def weights(said) -> list:
    (validator,) = said["validators"]
    return [(row["state"], row["block"], row["age"]) for row in validator["weights"]]


def states(said) -> list:
    return [end["state"] for end in said["endpoints"]]


def test_a_validator_that_sends_in_every_tempo_is_fresh():
    said = look(Endpoint(5_001, ([4_000, 4_700], [4_710])), Endpoint(5_003, ([4_000, 4_700], [4_710])))
    assert (said["chain"], said["block"], said["tempo"], states(said)) == ("ok", 5_000, TEMPO, ["ok", "ok"])
    assert weights(said) == [("fresh", 4_700, 300), ("fresh", 4_710, 290)]
    assert said["hash"] == "0x1388" and said["block_time"] == T0 + STEP * 5_000


def test_a_stopped_validator_is_late_early_enough_for_a_late_job():
    """It has to be known two tempos after the stop, and the worst stop comes right after a sending."""
    limit = TEMPO + TEMPO // monitor.LATE_PART
    for age, state in (limit, "fresh"), (limit + 1, "late"):
        end = Endpoint(4_701 + age, ([4_700], [4_700]))
        assert weights(look(end, end)) == [(state, 4_700, age)] * 2
    assert (2 * TEMPO - limit) * STEP >= 3 * 15 * 60  # so two looks may be missed, one every 15 minutes


def test_one_mechanism_that_stops_is_seen():
    end = Endpoint(5_001, ([4_000], [4_900]))
    assert [state for state, *_ in weights(look(end, end))] == ["late", "fresh"]


def test_a_validator_that_never_sent_is_no_fault_yet():
    end = Endpoint(5_001)
    assert weights(look(end, end)) == [("none", None, None)] * 2


def test_the_program_of_the_chain_is_named_and_compared_with_those_we_checked():
    for runtime, known in ((CHECKED_RUNTIMES[0], True), (max(CHECKED_RUNTIMES) + 1, False)):
        said = look(*[Endpoint(5_000, runtime=runtime)] * 2)
        assert (said["runtime"], said["runtime_checked"]) == (runtime, known)
    said = look(OSError("no route"), OSError("no route"), now=5_000)
    assert (said["runtime"], said["runtime_checked"]) == (None, None)


def test_a_validator_without_a_uid_is_named():
    end = Endpoint(5_001, ([4_900], [4_900]), keys=("hot-0",))
    (validator,) = look(end, end)["validators"]
    assert validator == {"hotkey": VALIDATOR, "uid": None, "weights": []}


def test_an_endpoint_that_does_not_answer_is_not_a_stopped_validator(capsys):
    end = Endpoint(5_001, ([4_900], [4_900]))
    said = look(OSError("no route"), end)
    assert (said["chain"], states(said)) == ("ok", ["unreachable", "ok"])
    assert weights(said) == [("fresh", 4_900, 100)] * 2
    assert capsys.readouterr().err.count("no route") == monitor.TRIES  # no retry is silent (TST-14)

    said = look(OSError("no route"), TimeoutError(), now=9_000)
    assert (said["chain"], said["block"], said["validators"]) == ("unseen", None, [])


def test_a_frozen_endpoint_does_not_make_a_validator_late_or_fresh():
    """It still answers, but its newest final block is old: what it says of the weights is of that time."""
    frozen = Endpoint(4_701, ([4_700], [4_700]))
    alive = Endpoint(5_301, ([4_700, 5_100], [4_700, 5_100]))
    said = look(frozen, alive)
    assert (said["chain"], states(said), said["block"]) == ("ok", ["frozen", "ok"], 5_300)
    assert weights(said) == [("fresh", 5_100, 200)] * 2
    stopped = look(frozen, Endpoint(5_301, ([4_700], [4_700])))
    assert weights(stopped) == [("late", 4_700, 600)] * 2
    both = look(frozen, frozen, now=5_301)  # the chain stands still, or we see nothing new: nobody's fault
    assert (both["chain"], states(both), both["validators"]) == ("unseen", ["frozen", "frozen"], [])


def test_a_block_that_is_still_to_come_says_nothing():
    """Its clock or ours is wrong, so the age of the weights is not known either."""
    sent = ([4_700], [4_700])
    early, alive = Endpoint(5_101, sent), Endpoint(5_001, sent)
    said = look(early, alive, now=5_001)
    assert (said["chain"], states(said), said["block"]) == ("ok", ["ahead of time", "ok"], 5_000)
    said = look(early, early, now=5_001)
    assert (said["chain"], states(said), said["validators"]) == ("unseen", ["ahead of time"] * 2, [])
    near = 5_001 + monitor.AHEAD_SECONDS // STEP
    assert states(look(Endpoint(near, sent), alive, now=5_001)) == ["ok", "ok"], "two clocks are never the same"


def test_weights_from_a_later_block_are_not_fresh(monkeypatch, capsys):
    end = Endpoint(5_001, ([4_900], [4_900]))
    real = end.query

    def query(item, params: Any = (), block=None):
        return [9_000, 9_000] if item[1] == "LastUpdate" else real(item, params, block)

    monkeypatch.setattr(end, "query", query)
    said = look(end, end)
    assert (said["chain"], said["validators"]) == ("unseen", [])
    assert "after block 5000" in capsys.readouterr().err


@pytest.mark.parametrize(
    "other",
    [
        pytest.param({"fork": "ff"}, id="another hash"),
        pytest.param({"sent": ([4_900], [4_000])}, id="other weights"),
    ],
)
def test_two_endpoints_that_disagree_say_nothing_about_the_validator(other):
    same = {"sent": ([4_900], [4_900])}
    said = look(Endpoint(5_001, **same), Endpoint(5_003, **same | other))
    assert (said["chain"], states(said), said["validators"]) == ("differ", ["ok", "ok"], [])


def test_another_chain_is_not_asked_about_the_validator():
    said = look(Endpoint(5_001, genesis="0xbb"), Endpoint(5_001, ([4_900], [4_900])))
    assert (said["chain"], states(said)) == ("ok", ["another chain", "ok"])


def test_an_endpoint_that_stops_half_way_counts_as_unreachable():
    whole = Endpoint(5_001, ([4_900], [4_900]))
    said = look(Endpoint(5_001, whole.sent, hidden=("LastUpdate",)), whole)
    assert (said["chain"], states(said)) == ("ok", ["unreachable", "ok"])
    assert weights(said) == [("fresh", 4_900, 100)] * 2


class Short(Endpoint):
    """It knows fewer UIDs in `LastUpdate` than it has keys."""

    def query(self, item, params: Any = (), block=None):
        said = super().query(item, params, block)
        return said[:1] if item[1] == "LastUpdate" else said


@pytest.mark.parametrize(
    "bad",
    [
        *[
            pytest.param(lambda sent, name=name: Endpoint(5_001, sent, hidden=(name,)), id=f"no {name}")
            for name in ("Now", "ParentHash", "SubnetworkN", "Weights")
        ],
        pytest.param(lambda sent: Short(5_001, sent), id="short LastUpdate"),
    ],
)
def test_a_senseless_answer_of_one_endpoint_does_not_end_the_look(bad):
    whole = Endpoint(5_001, ([4_900], [4_900]))
    said = look(bad(whole.sent), whole)
    assert (said["chain"], states(said)) == ("ok", ["unreachable", "ok"])
    assert weights(said) == [("fresh", 4_900, 100)] * 2


class Text(Endpoint):
    """It sends one number as a text."""

    def __init__(self, *sent, name):
        super().__init__(*sent)
        self.name = name

    def query(self, item, params: Any = (), block=None):
        said = super().query(item, params, block)
        if item[1] != self.name:
            return said
        return [str(one) for one in said] if isinstance(said, list) else str(said)


@pytest.mark.parametrize("name", ["Tempo", "LastUpdate"])
def test_a_text_in_place_of_a_number_from_the_only_endpoint_does_not_end_the_look(name):
    said = look(Text(5_001, ([4_900], [4_900]), name=name), OSError("no route"))
    assert (said["chain"], states(said), said["validators"]) == ("unseen", ["unreachable"] * 2, [])


@pytest.mark.parametrize("content", ["[[pause]]\nnetwork = 1\n", "pause = [1]\n", "not toml"])
def test_a_wrong_pause_file_does_not_end_the_look(monkeypatch, tmp_path, content):
    path = tmp_path / "pauses.toml"
    path.write_text(content)
    monkeypatch.setattr(monitor, "load_pauses", lambda: pause.load(path))
    end = Endpoint(5_001, ([4_900], [4_900]))
    said = look(end, end)
    assert weights(said) == [("fresh", 4_900, 100)] * 2
    assert said["pauses"] is None  # not [], which says that nothing is paused


def test_an_endpoint_that_hangs_is_given_up(monkeypatch):
    monkeypatch.setattr(monitor, "BOUND_SECONDS", 1)
    whole = Endpoint(5_001, ([4_900], [4_900]))
    began = time.monotonic()
    with pytest.raises(monitor.Silent), monitor.bounded():
        time.sleep(20)
    assert time.monotonic() - began < 10
    assert look(whole, whole)["chain"] == "ok"  # and no alarm is left behind


# --- Rounds and pages ---


def web(pages):
    """download() for a table {address: bytes}. What is not there is unreachable."""

    def download(address, path, size, deadline, p, **_):
        if address not in pages:
            raise Refused("F_UNREACHABLE", "status 404")
        path.write_bytes(pages[address])

    return download


def published(number: int, folder) -> dict:
    """What the host of the round files sends for one round."""
    folder = folder / str(number)
    _write_round(folder, number, [])
    return {f"{ROUNDS}/{number}/{path.name}": path.read_bytes() for path in folder.iterdir()}


def test_repository_networks_can_be_read_by_the_monitor():
    for network in tomllib.loads((ROOT / "networks.toml").read_text()).values():
        assert {"genesis", "netuid", "endpoints", "validators", "first_cutoff"} <= network.keys()


def due_at(number: int) -> int:
    return cutoff_block(number, NETWORK["first_cutoff"], P) + P["publish_block"] + monitor.ROUND_GRACE


def test_the_newest_round_that_is_due_is_found_by_blocks(monkeypatch, tmp_path):
    pages = published(3, tmp_path) | published(4, tmp_path)
    monkeypatch.setattr(monitor, "download", web(pages))
    known = {"rounds": ROUNDS}
    at = Endpoint(due_at(4) + 1)
    assert look(at, at, **known)["round"] == {"due": 4, "number": 4, "state": "fresh", "files": "ok"}
    before = Endpoint(due_at(5))
    assert look(before, before, **known)["round"]["state"] == "fresh"
    after = Endpoint(due_at(5) + 1)
    assert look(after, after, **known)["round"] == {"due": 5, "number": 4, "state": "late", "files": "ok"}
    assert look(at, at)["round"] is None  # no address yet: nothing is guessed
    monkeypatch.setattr(monitor, "download", web({}))
    assert look(at, at, **known)["round"] == {"due": 4, "number": None, "state": "none", "files": None}


def test_a_published_file_that_does_not_match_its_hash_is_named(monkeypatch, tmp_path):
    pages = published(4, tmp_path)
    pages[f"{ROUNDS}/4/records.json"] += b" "
    monkeypatch.setattr(monitor, "download", web(pages))
    at = Endpoint(due_at(4) + 1)
    assert look(at, at, rounds=ROUNDS)["round"]["files"] == "differ"


def alerts(at: int, *codes: str, name: str = "engine") -> dict[str, bytes]:
    rows = [{"code": code, "round": 3} for code in codes]
    return {f"{ROUNDS}/alerts.json": json.dumps({"programs": {name: {"alerts": rows, "at": at}}, "v": 1}).encode()}


def test_the_programs_of_the_validator_are_heard_through_their_public_file(monkeypatch, capsys):
    at = Endpoint(4_800)
    now = look(at, at)["time"]

    def told(pages, **known):
        monkeypatch.setattr(monitor, "download", web(pages))
        return look(at, at, **known)["programs"]

    row = {"name": "engine", "at": now, "state": "ok", "alerts": [{"code": "I_JAIL", "round": 3}]}
    assert told(alerts(now, "I_JAIL"), rounds=ROUNDS) == [row]
    old = now - monitor.SILENT_SECONDS
    assert [told(alerts(moment), rounds=ROUNDS)[0]["state"] for moment in (old, old - 1)] == ["ok", "silent"]
    assert told({}) is None and told({}, rounds=ROUNDS) is None
    word = {
        address: raw.replace(b'"round": 3', b'"round": "@somebody"') for address, raw in alerts(now, "I_JAIL").items()
    }
    early = alerts(now + monitor.AHEAD_SECONDS + 1)
    for bad in (alerts(now, "@somebody"), alerts(now, name="a b"), word, {f"{ROUNDS}/alerts.json": b"[]"}, early):
        assert told(bad, rounds=ROUNDS) is None
    assert capsys.readouterr().err.count("alerts.json: ") == 5


def test_each_public_page_is_opened(monkeypatch):
    monkeypatch.setattr(monitor, "download", web({"https://a.example/": b"hello"}))
    end = Endpoint(5_001)
    said = look(end, end, pages={"site": "https://a.example/", "documentation": "https://b.example/"})
    assert [(row["name"], row["state"]) for row in said["pages"]] == [("site", "ok"), ("documentation", "dead")]


def test_a_dead_test_file_of_a_source_is_named_also_beside_a_good_one(monkeypatch):
    good, dead = "https://a.example/good", "https://a.example/dead"
    monkeypatch.setattr(monitor, "download", web({good: b"hello"}))
    end = Endpoint(5_001)
    assert look(end, end, canaries=[good, dead])["canaries"] == [
        {"host": "a.example", "url": good, "state": "ok", "why": None},
        {"host": "a.example", "url": dead, "state": "dead", "why": "F_UNREACHABLE: status 404"},
    ]


def test_each_test_file_of_a_source_is_asked(monkeypatch, tmp_path):
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources/a.toml").write_text('[files]\ncanaries = ["https://a.example/1", "https://b.example/2"]\n')
    monkeypatch.setattr(monitor, "ROOT", tmp_path)
    assert monitor.canaries() == ["https://a.example/1", "https://b.example/2"]


def test_silent_hosts_are_asked_side_by_side_and_for_a_short_time(monkeypatch):
    """Eight of them took 16 minutes one after the other, and the job ends after 15."""
    urls = [f"https://{n}.example/" for n in range(8)]
    together, left = threading.Barrier(len(urls), timeout=5), []

    def download(address, path, size, deadline, p, **_):
        left.append(deadline - time.monotonic())
        together.wait()
        raise Refused("F_UNREACHABLE", "TimeoutError()")

    monkeypatch.setattr(monitor, "download", download)
    end = Endpoint(5_001)
    assert [row["url"] for row in look(end, end, canaries=urls)["canaries"] if row["state"] == "dead"] == urls
    assert max(left) <= monitor.GET_SECONDS
    chain = len(NETWORK["endpoints"]) * (monitor.TRIES + 1) * monitor.BOUND_SECONDS
    files = 2 * 2 + 2 + 2  # two tries each: round.json and records.json, the pages, the test files
    assert chain + files * monitor.GET_SECONDS < 11 * 60, "the time that monitor.yml gives to a look"


def test_our_validator_is_told_before_any_foreign_host_is_asked(monkeypatch):
    end = Endpoint(5_001, ([4_700], [4_710]))
    said = monitor.looks("testnet", NETWORK, P, ["https://a.example/"], lambda _: end, lambda: T0 + STEP * 5_001)
    monkeypatch.setattr(monitor, "download", None)  # asked now, it would raise
    first = next(said)
    assert weights(first) == [("fresh", 4_700, 300), ("fresh", 4_710, 290)]
    assert first["canaries"] == []
    monkeypatch.setattr(monitor, "download", web({}))
    second = next(said)
    assert [row["state"] for row in second["canaries"]] == ["dead"]
    assert first == second | {"canaries": []}


def test_every_source_with_test_files_is_looked_at():
    """snapshot.debian.org refuses our server, so nobody asks it."""
    listed = [path for path in (ROOT / "sources").glob("*.toml") if "\ncanaries = [" in path.read_text()]
    found = monitor.canaries()
    assert len(listed) >= 4
    assert len(found) >= len(listed)
    assert all(url.startswith("https://") and "snapshot.debian.org" not in url for url in found)
