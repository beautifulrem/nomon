"""The pages take the NetUID, the state and the counts from state.toml, and nobody types them a second time (DOC-14).

The judging guide and the list of what is not proven are what deploy/pages.py writes from claims.toml (DOC-11).
"""

import hashlib
import json
import re
import sys
import tomllib
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from deploy import pages, state
from tests.test_claims import CLAIMS, CRITERIA, FILE, NO_TEXT
from tests.test_links import ROOT

NETWORKS = tomllib.loads((ROOT / "networks.toml").read_text())
NETWORK = {"netuid": 7, "block_seconds": 12}
READ = datetime(2026, 12, 24, 16, 0, tzinfo=UTC)
COLDKEYS = ["cold-a", "cold-b", "cold-b"]  # of the three UIDs
STATE = {
    "block": 20_000,
    "time": READ,
    "registered": 100,
    "emission": 150,
    "uids": 3,
    "validators": 1,
    "coldkeys": COLDKEYS,
    "weights": [1, 0],
    "burning": [0, 0],
    "weights_block": 19_700,  # an hour before the reading
    "rounds": 2,
    "records": 1,
}
# How a sentence says what the chain holds. Rules may use the same nouns: "a program stays sealed for three rounds".
# No list of wordings is complete: a sentence that none of these finds is stopped by the digest of its page instead.
IN_WORDS = "no|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve"
MANY = f"{IN_WORDS.removeprefix('no|one|')}|several|many|a few|a dozen|dozens of|hundreds of"
KEYS = "records|miners|validators|hotkeys|coldkeys|keys|UIDs|neurons"
THING = r"\b(?:weights|emission|rounds?|records?|miners?|validators?|hotkeys?|coldkeys?|keys|UIDs?|neurons?)\b"
# What has happened to one of them: "were scored", "has joined", "was paid".
DONE = r"(?:\w+ed|paid|set|sent|run|begun|won|taken|given|written|made|gone|come|seen|held|kept|lost|found|built|drawn)"
# A word of time beside one of these nouns makes news of it: "rounds run daily since Monday".
WHEN = (
    r"\b(?:so far|since|ago|hourly|daily|yesterday|today|tomorrow|already|currently|to date|until now|right now"
    r"|at present|soon|recently|(?:this|last|next) (?:week|month|year)"
    r"|(?:every|each) (?:hour|day|epoch|tempo|\d+ (?:minutes|hours|blocks)))\b"
)
# After one of these words "the subnet" belongs to another sentence: "the README says what the subnet holds".
ASKED = "".join(
    rf"(?<!\b{word} )"
    for word in ("what", "where", "whether", "how", "when", "of", "on", "in", "for", "to", "from", "by", "with")
)
BY_HAND = {
    "the NetUID": "|".join(rf"(?<![\d,.]){network['netuid']}(?![\d,]|\.\d)" for network in NETWORKS.values()),
    "registration": r"\bregistered\b",
    "emission": r"\b(?:no|without) emission\b|\bemission (?:has|is|was|will|starts?|started|began|begins|begun|runs|ran"
    r"|flows|flowed|stopped|pays|paid|goes|went|comes|came|arrives|arrived)\b",
    "weights": r"\bno weights (?:are|were|have)\b"
    r"|\bweights (?:are|were|have|had|get|got|go|went|will) (?:not |now |already |still )?(?:be |been |being )?"
    r"(?:set|sent|on chain|live|written|updated|committed|revealed)\b"
    r"|\b(?:set|sets|setting|sent|sends?|sending) (?:the |its |their |our |new )?weights\b",
    "rounds": rf"\bno (?:rounds?|records?)\b|\blast round\b|\bround (?:\d+|{IN_WORDS.removeprefix('no|')})\b"
    r"|\brounds? (?:has |have |had )?(?:run|ran|runs|running|finished|ended|closed|opened|started|began)\b",
    "a count": rf"\b(?:\d+(?:,\d{{3}})*|{MANY}) rounds? (?:has|have|had|ran|is|are|was|were)\b"
    r"|\b\d+(?:,\d{3})* (?:records?|miners?|validators?|keys|hotkeys|coldkeys|UIDs|neurons?)\b"
    rf"|\b(?:{MANY}) (?:registered |active |new |more |of our |of the )?(?:{KEYS})\b"
    # The count after its noun: "the miner count is 5", "the number of validators is 2", "validators number three".
    rf"|\b(?:number|count|total) of (?:\w+ )?(?:rounds|{KEYS})(?: is| are| was|:)? (?:\d|(?:{IN_WORDS})\b)"
    rf"|{THING} (?:count|total|number)(?: is| was|:)? (?:\d|(?:{IN_WORDS})\b)"
    # A label, also in a table: "Miners: 5", "Emission: started", "| Rounds | 14 |". The changelog names with the same
    # labels who has to act ("Miners: a bundle needs a licence"), so a label counts only before these values.
    rf"|\b(?:emission|weights|rounds|{KEYS}): (?:\d|(?:yes|on|off|started|stopped|set|running|live|hourly|daily)\b)"
    rf"|\b(?:rounds|{KEYS}) *\| *(?:\d+|(?:{IN_WORDS}|none)\b)"
    rf"|\b(?:has|have|had|holds?|with|are|were) (?:{IN_WORDS}) (?:registered )?"
    r"(?:records?|miners?|validators?|keys?|UIDs|neurons)\b",
    "running": r"\b(?:running|live|online|operational|deployed|in production)\b",
    "at work": r"\b(?:miners?|validators?) (?:is|are|was|were|has been|have been) (?:not |now |still |back )?"
    r"(?:(?:up|down)\b(?! to\b)|(?:\w+ing|paid|scored|rewarded)\b)",
    # Also what is still to come: "weights will be set from January".
    "what happened": rf"{THING} (?:(?:was|were|has|have|had) (?:not |never |now |just |all )?(?:been )?{DONE}|will"
    r"|joined|entered|arrived|appeared|started|stopped|reached|launched|earned|began|came|went)\b",
    "not yet": rf"\bno (?:\w+ )?{THING}(?: \w+){{0,3}}? yet\b|\b(?:still|yet) no (?:\w+ )?{THING}"
    rf"|\b(?:not|never)(?: \w+){{0,4}}? {THING}(?: \w+){{0,2}}? yet\b"
    rf"|{THING}(?: \w+){{0,2}}? (?:not|never)(?: \w+){{0,3}}? yet\b"
    rf"|{THING} (?:is |are |was |were |has |have |do |does )?(?:still|not yet|no longer)\b",
    "the subnet": rf"{ASKED}\b(?:the|this|our) subnet (?:is|was|has|had|will|began|went|ran|got|came|\w{{3,}}(?:s|ed))\b"
    r"|\bNomon (?:is|was|has|runs) (?:now |already |not yet )?(?:on|live|registered|running|paying)\b",
    # A rule may hold for one network only, and then RULES below names its sentence.
    "the network": r"\bon (?:the )?(?:public )?(?:testnet|mainnet)\b",
    "whose keys": r"\bkeys?\b[^.\n]* (?:is|are) (?:all )?ours\b",
    # Within one sentence or one cell of a table.
    "a time": rf"{THING}[^.!?|\n]*?{WHEN}|{WHEN}[^.!?|\n]*?{THING}",
}
# Sentences of the rules that use these words for something else. Each stands word for word in its place.
RULES = {
    "docs/formats.md": [
        "The registered hotkeys are read once per round",
        "A hotkey that is not registered gets nothing",
        "the share of any hotkey that is no longer registered moves to the owner's UID",
        "over all hotkeys, registered or not",
        "The codes of fetching, running and the host have tests",
        "no weights are sent",
        "two validators got different results",
        "the start line has no record to lose",
        "An entry that ended in this round is still there",
        "counts the rounds since the first pass that a record waits for",
        "`registered` (the hotkeys by UID)",  # a key of a file
        # A rule for one network names it.
        "so 10 and 20 days on mainnet, 1 and 2 on testnet",
        "whether a test record was put in; on testnet that is refused",
    ],
    "CHANGELOG.md": [
        "Credit for a gain fades with each round instead of each day",
        "Cutoff 0 on testnet is block 8,734,300",  # a constant of networks.toml, for the network that it names
    ],
    "CONTRIBUTING.md": ["On testnet the maintainer decides, in public"],  # who decides about a rule
    "docs/dependencies.md": [
        "We took it sooner because testnet ran this runtime already, and because it runs only for a test, on a chain of its own, with no keys but those that the test made",
    ],
    "README.md": ["Engine for daily rounds"],
    "research/wasm-cost/android/README.md": ["6a8b19ebbc4e547f788dea772aeebd5f"],  # part of a SHA-256
    "research/record-rule/tables.md": ["| keys | 1 | 14001698 |"],  # the name of a strategy in a simulation
    # Records of what ended, each with its block: they stay true.
    "research/thin-line/README.md": [
        "round 1 on testnet",
        "weight vectors that were read back from testnet 772",
        "so no record was set and nobody was paid",
        "It is not one of the daily rounds",
    ],
    "research/time-lock/README.md": [
        "The owner's entry for round 0",
        "the three seals in the list of round 0",
        "## Round 0",
        "The cutoff of round 0 is block 8,734,300",
        "the entry for round 0, sealed until 12-28 01:43:48",
        "for a round 10 minutes ahead",  # a round of drand
        "open before the three rounds are over",
        "No round 0 was run, so nothing followed from it",
    ],
    # A claim that waits says what will be true. Its row says "not yet".
    "claims.toml, rounds": ["A round runs every day on testnet"],
}


def texts(root: Path | None = None) -> dict[str, str]:
    where = root or ROOT
    return {page.relative_to(where).as_posix(): page.read_text() for page in pages.pages(where)}


def published(root: Path | None = None) -> dict[str, str]:
    """The text of every page that reaches a reader outside: the public files and the site.

    The public repository has no list of its files, because all of them are public.
    """
    where = root or ROOT
    listed = where / "deploy" / "public.toml"
    if not listed.exists():
        return texts(where)
    public = tuple(tomllib.loads(listed.read_text())["files"])
    folders = ("website/", *(entry for entry in public if entry.endswith("/")))
    return {name: text for name, text in texts(where).items() if name in public or name.startswith(folders)}


def stated(root: Path | None = None) -> dict[str, str]:
    """Every page that may not state the chain by hand: the published ones, and a private one with a generated part.

    Somebody copies such a part outside, as into the form of the contest.
    """
    where = root or ROOT
    return published(where) | {name: text for name, text in texts(where).items() if pages.PART.search(text)}


def sentences() -> dict[str, str]:
    """What claims.toml says in sentences. The generated parts print them, so a page does not show who typed them."""
    said = {
        f"claims.toml, {name}": " ".join(claim[key] for key in ("claim", "gap", "see") if key in claim)
        for name, claim in CLAIMS.items()
    }
    return said | {"claims.toml, numbers": " ".join(row["what"] for row in FILE["number"])}


def by_hand(text: str) -> list[str]:
    """What a text says about the chain outside its generated parts: the kind, and the words."""
    text = pages.PART.sub("", text)
    return [
        f"{kind}: {found[0]}"
        for kind, pattern in BY_HAND.items()
        for found in re.finditer(pattern, text, re.IGNORECASE)
    ]


def test_no_page_states_the_chain_by_hand():
    read = stated() | sentences()
    assert read.keys() >= {"README.md", "CHANGELOG.md", "SECURITY.md", "docs/formats.md", "docs/judges.md"}
    for name, allowed in RULES.items():
        assert [sentence for sentence in allowed if sentence not in read[name]] == [], "a rule that is gone"
        for sentence in allowed:
            read[name] = read[name].replace(sentence, "")
    found = {place: by_hand(text) for place, text in read.items() if by_hand(text)}
    # One line for each place, because pytest folds a long list.
    assert not found, "\n".join(f"{place}: {', '.join(words)}" for place, words in found.items())


def test_the_pages_that_are_read_are_the_published_ones(tmp_path, monkeypatch):
    assert published().keys() >= {"CONTRIBUTING.md", "docs/dependencies.md"}
    planted = {
        "README.md": "listed",
        "guide/steps.md": "in a folder that is listed",
        "website/README.md": "the site",
        "notes/sheet.md": "not listed, but somebody copies its part: <!-- begin state --><!-- end state -->",
        "notes/draft.md": "not listed",
    }
    for name, text in planted.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    monkeypatch.setattr(pages, "pages", lambda root=tmp_path: [tmp_path / name for name in planted])
    assert published().keys() == stated().keys() == planted.keys(), "without a list all files are public"
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "public.toml").write_text('files = ["README.md", "guide/"]\n')
    assert stated().keys() == planted.keys() - {"notes/draft.md"}
    # A private page gets no digest, because the public claims.toml may not name it.
    assert published().keys() == stated().keys() - {"notes/sheet.md"}


def words(text: str) -> str:
    """What a page says in its own words: without generated parts, markup, code and addresses, on one line."""
    return " ".join(NO_TEXT.sub(" ", text).split())


def unread(read: dict[str, str], now: dict[str, str]) -> list[str]:
    """What [read] of claims.toml lacks: the line of every text that is new or has other words, and what is gone."""
    digests = {name: hashlib.sha256(words(text).encode()).hexdigest()[:16] for name, text in sorted(now.items())}
    return [f'"{name}" = "{digest}"' for name, digest in digests.items() if read.get(name) != digest] + [
        f'delete "{name}"' for name in sorted(read.keys() - digests.keys())
    ]


# Checkout-only digest of private pages with generated parts, keyed by SHA-256 prefix of the path so that no private
# path stands in a public file.
PRIVATE_READ = {"a9868e5835960d0c": "3f4c63836ad40dbd"}


def private_unread(root: Path = ROOT, expected: dict[str, str] = PRIVATE_READ) -> list[str]:
    if not (root / "deploy" / "public.toml").exists():
        return []
    private = {name: text for name, text in stated(root).items() if name not in published(root)}
    markers = [[found[2] for found in pages.PART.finditer(text)] for _, text in sorted(private.items())]
    wrong = [] if markers == [["form"]] else [f"private form markers: {markers}, needs [['form']]"]
    actual = {
        hashlib.sha256(name.encode()).hexdigest()[:16]: (
            name,
            hashlib.sha256(words(text).encode()).hexdigest()[:16],
        )
        for name, text in sorted(private.items())
    }
    wrong += [f'{name}: "{key}" = "{digest}"' for key, (name, digest) in actual.items() if expected.get(key) != digest]
    wrong += [f'delete private "{key}"' for key in sorted(expected.keys() - actual.keys())]
    return wrong


def test_no_page_has_changed_since_it_was_read():
    """A number without a claim fails by itself, and so does a state of the chain in the words that BY_HAND knows.

    A claim without a number, and a state in other words, are found only by somebody who reads. So every published page
    has the digest of its own words under [read] in claims.toml, and the sentences of claims.toml have one together.
    """
    assert pages.missing_markers(ROOT) == []
    assert private_unread(ROOT) == []
    lines = unread(FILE["read"], published() | {"claims.toml": " ".join(sentences().values())})
    assert not lines, (
        "These texts are new, are gone or have other words. Read each change for a claim that claims.toml does not "
        "have and for a state of the chain typed by hand. Only then change these lines under [read] in claims.toml:\n"
        + "\n".join(lines)
    )


def test_a_page_that_was_not_read_is_found():
    read = {"README.md": "16744a1917ac0738", "SECURITY.md": "0" * 16, "docs/gone.md": "0" * 16, "a.md": "0" * 16}
    now = {"README.md": "We test.", "SECURITY.md": "Validators have a permit.", "docs/new.md": "It works."}
    assert unread(read, now) == [
        '"SECURITY.md" = "02cc6b038b17b7e1"',
        '"docs/new.md" = "b22550984ae425e3"',
        'delete "a.md"',
        'delete "docs/gone.md"',
    ]


def test_a_page_that_is_gone_is_found_in_the_public_repository_too(tmp_path, monkeypatch):
    monkeypatch.setitem(FILE, "read", {"SECURITY.md": "0" * 16, "website/README.md": "0" * 16})
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)  # no list of public files: the public repository
    assert unread(FILE["read"], published()) == ['delete "SECURITY.md"', 'delete "website/README.md"']
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "public.toml").write_text("files = []\n")
    assert unread(FILE["read"], published()) == ['delete "SECURITY.md"', 'delete "website/README.md"']


def test_only_its_own_words_change_what_a_page_says():
    old = words("Patches are small. <!-- begin state -->7 keys<!-- end state --> See [the rules](rules.md).")
    assert old == words(
        "Patches are small.\n<!-- begin state -->9 keys<!-- end state -->\nSee [the rules](r/rules.md)."
    )
    assert old != words(
        "Patches are small and fast. <!-- begin state -->7 keys<!-- end state --> See [the rules](rules.md)."
    )


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ("Nomon is subnet 772 on testnet.", ["the NetUID: 772", "the network: on testnet"]),
        (
            "It is registered, but no round has run yet.",
            [
                "registration: registered",
                "rounds: no round",
                "what happened: round has run",
                "not yet: no round has run yet",
            ],
        ),
        (
            "Emission has not started and no weights have been set.",
            [
                "emission: Emission has",
                "weights: no weights have",
                "what happened: Emission has not started",
                "what happened: weights have been set",
            ],
        ),
        (
            "Weights are set every hour by 2 validators.",
            ["weights: Weights are set", "a count: 2 validators", "a time: Weights are set every hour"],
        ),
        (
            "So far 14 rounds have run, with 3 records.",
            [
                "rounds: rounds have run",
                "a count: 14 rounds have",
                "a count: 3 records",
                "what happened: rounds have run",
                "a time: So far 14 rounds",
            ],
        ),
        ("Miners: 5. The last round was at noon.", ["rounds: last round", "a count: Miners: 5"]),
        (
            "The subnet is live and the validator is running.",
            ["running: live", "running: running", "at work: validator is running", "the subnet: The subnet is"],
        ),
        (
            "The subnet has four keys, and there are no miners from outside.",
            ["a count: has four keys", "a count: are no miners", "the subnet: The subnet has"],
        ),
        ("Nomon is now on mainnet and pays.", ["the subnet: Nomon is now on", "the network: on mainnet"]),
        (
            "So far only on testnet. It went live on mainnet.",
            ["running: live", "the network: on testnet", "the network: on mainnet"],
        ),
        ("Every key here is ours. Every key of ours is listed.", ["whose keys: key here is ours"]),
        # The same in other words: a count without a verb before it, a verb of its own, a word of time, a label.
        ("14 rounds so far.", ["a time: rounds so far"]),
        ("We set weights every hour.", ["weights: set weights", "a time: weights every hour"]),
        (
            "Validators set weights hourly since Tuesday.",
            ["weights: set weights", "a time: Validators set weights hourly"],
        ),
        (
            "Weights are being set. Our validator sets its weights.",
            ["weights: Weights are being set", "weights: sets its weights"],
        ),
        (
            "Weights went on chain at block 8,740,000.",
            ["weights: Weights went on chain", "what happened: Weights went"],
        ),
        (
            "Emission began on Monday. Emission flows to miners.",
            ["emission: Emission began", "emission: Emission flows", "what happened: Emission began"],
        ),
        ("Rounds run daily since 01-04.", ["rounds: Rounds run", "a time: Rounds run daily"]),
        ("Round 14 finished an hour ago.", ["rounds: Round 14", "a time: Round 14 finished an hour ago"]),
        ("The first round ran yesterday.", ["rounds: round ran", "a time: round ran yesterday"]),
        ("No record stands.", ["rounds: No record"]),
        ("Two validators and two miners are on it.", ["a count: Two validators", "a count: two miners"]),
        ("Four hotkeys sit on the subnet.", ["a count: Four hotkeys"]),
        (
            "A dozen miners joined, and several validators check them.",
            ["a count: A dozen miners", "a count: several validators", "what happened: miners joined"],
        ),
        ("| Rounds | 14 |\n| Records | none |", ["a count: Rounds | 14", "a count: Records | none"]),
        (
            "Emission: started. Weights: hourly.",
            ["a count: Emission: started", "a count: Weights: hourly", "a time: Weights: hourly"],
        ),
        ("The validator is online, and miners are competing.", ["running: online", "at work: miners are competing"]),
        ("Miners have been paid.", ["at work: Miners have been paid", "what happened: Miners have been paid"]),
        ("Miners earn emission today.", ["a time: Miners earn emission today"]),
        # What a reader typed into a page that had no digest, and every test passed.
        (
            "No weights yet. Three rounds were scored. The miner count is 5. It runs on mainnet.",
            [
                "a count: Three rounds were",
                "a count: miner count is 5",
                "what happened: rounds were scored",
                "not yet: No weights yet",
                "the network: on mainnet",
            ],
        ),
        ("Nomon has a subnet on testnet.", ["the network: on testnet"]),
        ("No miner has joined yet.", ["what happened: miner has joined", "not yet: No miner has joined yet"]),
        ("There are 4 neurons on the subnet.", ["a count: 4 neurons"]),
        ("Weights will be set from January.", ["weights: Weights will be set", "what happened: Weights will"]),
        ("The subnet started emitting on block 8,800,000.", ["the subnet: The subnet started"]),
        ("Our validator is up.", ["at work: validator is up"]),
        # The same kinds in other words: the count after its noun, what happened, what is still to come, "not yet".
        (
            "The number of validators is 2. Validators number three.",
            ["a count: number of validators is 2", "a count: Validators number three"],
        ),
        (
            "Rounds will start on 01-04, and miners will be paid from the first round.",
            ["what happened: Rounds will", "what happened: miners will"],
        ),
        (
            "A record was set in the second round. The first record has been paid.",
            ["what happened: record was set", "what happened: record has been paid"],
        ),
        (
            "A second miner joined. The first weights reached the chain.",
            ["what happened: miner joined", "what happened: weights reached"],
        ),
        (
            "Still no validators. We have not seen any miners yet.",
            ["not yet: Still no validators", "not yet: not seen any miners yet"],
        ),
        ("Round one is over. Two rounds are done.", ["rounds: Round one", "a count: Two rounds are"]),
        ("The validator has been up for a week.", ["at work: validator has been up"]),
        ("Records fell twice this week.", ["a time: Records fell twice this week"]),
        # Not found, and a limit: the plain present without a number or a word of time reads like a rule. Such a
        # sentence is stopped by the digest of its page: test_no_page_has_changed_since_it_was_read.
        ("Miners earn emission. Miners submit a program, and validators test it.", []),
        ("The validators have a permit. The weights are fresh.", []),
        # The same words about something else: a pointer to the status, a network as an option, a reason code.
        ("The README says what the subnet holds on chain. A codec of the subnet handles one piece.", []),
        ("The runner for the programs of miners and the home page are not public yet.", []),
        ("The hotkey is inside so that nobody can copy a commitment they cannot read yet.", []),
        ("| Domains | four domains, weights assumed |\n| `R_LEFT` | hotkey deregistered | holder |", []),
        ("Run it with `--network testnet`. The bets of the record rule still stand in spec/records.py.", []),
        ("| AI weights | 25% | Fine-tuned models |\nA header is a row of records: a length, a space and a key.", []),
        ("- Miners: a bundle needs a licence.\n- Validators: no file changes.", []),
        ("JSON in UTF-8, keys in ASCII. One validator and one miner are calculated. The hotkey has no UID.", []),
        ("A program stays sealed for its first three rounds, and the credit halves every 30 rounds.", []),
        ("The base weights are less certain. Block 8,772,100 and 1,772 files.", []),
        ("<!-- begin state -->Testnet, subnet 772. No round has run.<!-- end state -->", []),
    ],
)
def test_a_state_that_somebody_typed_is_found(text, found):
    assert by_hand(text) == found


def test_the_pages_are_what_the_generator_writes():
    new = pages.parts()
    stale = [
        str(page.relative_to(ROOT)) for page in pages.pages() if pages.filled(page.read_text(), new) != page.read_text()
    ]
    assert stale == [], "run uv run deploy/pages.py"


def test_a_part_that_somebody_changed_is_written_again():
    new = {"state": "Testnet, subnet 7."}
    assert pages.filled("<p><!-- begin state -->live<!-- end state --></p>", new) == (
        "<p><!-- begin state -->Testnet, subnet 7.<!-- end state --></p>"
    )
    assert pages.filled("<!-- begin state -->\nold\n<!-- end state -->\n", new) == (
        "<!-- begin state -->\nTestnet, subnet 7.\n<!-- end state -->\n"
    )
    with pytest.raises(SystemExit, match="No generated part is called stats"):
        pages.filled("<!-- begin stats --><!-- end stats -->", new)


def test_the_state_is_told_as_the_file_has_it():
    assert pages.sentences("testnet", NETWORK, STATE) == [
        "Testnet, subnet 7, read at block 20,000 on 2026-12-24 at 16:00 UTC.",
        "Registered at block 100.",
        "Emission started at block 150.",
        "Weights are running: the newest of each mechanism are from block 19,700 or later.",
        "Validators that set them: 1 for mechanism 0 and 0 for mechanism 1.",
        "Rounds: 2. Records: 1.",
        "Registered keys: 3. With a validator permit: 1.",
    ]
    burning = pages.sentences("testnet", NETWORK, STATE | {"burning": [1, 0], "emission": 0})
    assert burning[2] == "Emission has not started, so nobody has been paid."
    assert burning[3].endswith("from block 19,700 or later. All of them burn everything.")
    quiet = STATE | {"emission": 0, "weights": [0, 0], "weights_block": 0, "rounds": 0, "records": 0}
    assert pages.sentences("testnet", NETWORK, quiet)[2:5] == [
        "Emission has not started, so nobody has been paid.",
        "No weights are on chain.",
        "No round is published.",
    ]
    assert pages.sentences("testnet", NETWORK, STATE | {"registered": 0}) == [
        "Testnet, subnet 7: there was no such subnet at block 20,000 on 2026-12-24 at 16:00 UTC."
    ]


def test_a_state_after_a_failed_reading_is_unknown():
    """DOC-09: only the time of the last good answer stands there, and what our own files say."""
    silent = STATE | {"failed": READ + timedelta(hours=30, minutes=5)}
    assert pages.sentences("testnet", NETWORK, silent) == [
        "Testnet, subnet 7: unknown.",
        "The reading of the chain failed on 2026-12-25 at 22:05 UTC.",
        "The last good answer is from block 20,000 on 2026-12-24 at 16:00 UTC.",
        "Rounds: 2. Records: 1.",
        "Registered keys: unknown.",
    ]
    assert pages.whose(NETWORK | {"owner": "cold-a"}, silent) == "How many of them are ours: unknown."
    late = READ + timedelta(hours=31)
    assert pages.overdue({"testnet": NETWORK}, {"testnet": STATE}, late) != []
    assert pages.overdue({"testnet": NETWORK}, {"testnet": silent}, late) == [], "nothing is called running"


def test_a_network_that_nobody_has_read_yet_is_unknown_on_every_page(monkeypatch):
    never, load = {"rounds": 0, "records": 0, "failed": READ}, pages.load
    monkeypatch.setattr(pages, "load", lambda name: {"testnet": never} if name == "state.toml" else load(name))
    said = pages.site(ROOT / "rounds")
    assert said["read"] is None and said["due"] == int(READ.timestamp())
    home, live = said["texts"]["website/src/index.html"], said["texts"]["docs/live.md"]
    for text in (home, live, pages.parts()["chain-values"]):
        assert "nknown" in text and "There is no good answer yet." in text
    assert all("This is old already, because the last reading" in text for text in (home, live))


def test_the_keys_are_counted_against_the_coldkeys_that_we_list():
    def counted(network: dict, coldkeys: list[str]) -> str:
        return pages.whose(network, STATE | {"coldkeys": coldkeys})

    alone, ours = NETWORK | {"owner": "cold-a"}, "With a coldkey that `networks.toml` lists as ours"
    listed = alone | {"coldkeys": [{"address": "cold-a", "role": "owner"}, {"address": "cold-b", "role": "staker"}]}
    assert counted(alone, COLDKEYS) == f"{ours}: 1. With another coldkey: 2."
    assert counted(listed, COLDKEYS) == f"{ours}: 3. With another coldkey: 0."
    # Somebody else registers: the count follows the chain, and no sentence stays behind.
    assert counted(listed, [*COLDKEYS, "cold-c"]) == f"{ours}: 3. With another coldkey: 1."
    states = tomllib.loads((ROOT / "state.toml").read_text())
    assert pages.parts()["ours"].endswith(pages.whose(NETWORKS["testnet"], states["testnet"]))


def test_weights_are_called_running_for_24_hours_only():
    # 7,200 blocks of 12 seconds are 24 hours.
    assert "Weights are running" in pages.sentences("testnet", NETWORK, STATE | {"weights_block": 12_800})[3]
    assert "Weights have stopped" in pages.sentences("testnet", NETWORK, STATE | {"weights_block": 12_799})[3]

    def late(hours_after_reading: int, state: dict = STATE) -> list[str]:
        return pages.overdue({"testnet": NETWORK}, {"testnet": state}, READ + timedelta(hours=hours_after_reading))

    assert late(22) == []
    assert late(24) == ["testnet: called running, but the last success was 25 hours ago. Read the chain again"]
    # What is not called running cannot be called so for too long.
    assert late(24, STATE | {"weights_block": 12_799}) == late(24, STATE | {"weights": [0, 0]}) == []


def test_weights_that_were_set_once_are_told_so_at_any_time():
    once = STATE | {"weights_block": min(state.SET_ONCE), "burning": [1, 0]}
    for later in (0, 1, 400):
        read = once | {"time": READ + timedelta(days=later), "weights_time": READ}
        told = pages.sentences("testnet", NETWORK, read)[3]
        assert told == f"Weights were set once, from block {min(state.SET_ONCE):,}, and burn everything."
        assert pages.overdue({"testnet": NETWORK}, {"testnet": read}, READ + timedelta(days=later + 1)) == []
    # The next weights are held to the 24 hours again.
    newer = once | {"time": READ, "weights_block": min(state.SET_ONCE) + 1, "weights_time": READ}
    assert "Weights are running" in pages.sentences("testnet", NETWORK, newer)[3]
    assert pages.overdue({"testnet": NETWORK}, {"testnet": newer}, READ + timedelta(hours=25)) != []


def test_nothing_is_called_running_without_a_success_in_the_last_24_hours():
    states = tomllib.loads((ROOT / "state.toml").read_text())
    assert pages.overdue(NETWORKS, states, datetime.now(UTC)) == [], "uv run deploy/state.py testnet --write"


def test_every_criterion_has_a_cell():
    guide = (ROOT / "docs" / "judges.md").read_text()
    table = guide.split("<!-- begin criteria -->\n")[1].split("\n<!-- end criteria -->")[0].splitlines()[2:]
    rows = [[cell.strip() for cell in row.strip("|").split("|")] for row in table]
    assert all(len(row) == 5 and all(row) for row in rows)
    assert {row[0] for row in rows} == {f"{entry['name']}, {entry['points']}" for entry in CRITERIA.values()}
    # A cell without evidence says "not yet" and the day, in both columns.
    waiting = [row for row in rows if "not yet" in row[2] + row[3]]
    assert all(re.fullmatch(r"not yet, \d{4}-\d\d-\d\d", cell) for row in waiting for cell in row[2:4])
    assert len(rows) == sum("criterion" in claim for claim in CLAIMS.values())


def test_every_surface_has_its_required_markers_and_private_form_is_guarded(tmp_path):
    """Deleting a status marker (e.g. home state) or editing the private contest form fails."""
    assert pages.missing_markers(ROOT) == []
    assert private_unread(ROOT) == []

    # 1. Build a self-contained tree, including the private form.
    copy = tmp_path / "repo"
    (copy / "deploy").mkdir(parents=True)
    (copy / "deploy" / "public.toml").write_text(
        f"files = {json.dumps([name for name in pages.REQUIRED_PARTS if not name.startswith('website/')])}\n"
    )
    for rel, markers in pages.REQUIRED_PARTS.items():
        (copy / rel).parent.mkdir(parents=True, exist_ok=True)
        (copy / rel).write_text("\n".join(f"<!-- begin {m} -->ok<!-- end {m} -->" for m in markers))
    form = copy / "notes" / "sheet.md"
    form.parent.mkdir(parents=True)
    form.write_text("Copy below:\n<!-- begin form -->ok<!-- end form -->\n")
    form_key = hashlib.sha256(b"notes/sheet.md").hexdigest()[:16]
    form_expected = {form_key: hashlib.sha256(words(form.read_text()).encode()).hexdigest()[:16]}
    assert pages.missing_markers(copy) == []
    assert private_unread(copy, form_expected) == []

    # 2. Deleting a status marker from the home page fails.
    home = copy / "website" / "src" / "index.html"
    saved_home = home.read_text()
    home.write_text(pages.PART.sub("", saved_home, count=1))
    assert pages.missing_markers(copy) == ["website/src/index.html: has ['state'], needs ['state', 'state']"]
    home.write_text(saved_home)

    # 3. Appending an unknown status sentence to the private form fails the checkout-only digest.
    form.write_text(form.read_text() + "\nThe validators have a permit.\n")
    assert [line.split(":")[0] for line in private_unread(copy, form_expected)] == ["notes/sheet.md"]

    # 4. Deleting the form marker from the private form also fails.
    form.write_text("No marker left here.\n")
    assert private_unread(copy, form_expected) != []

    # 5. External contest copy comparison passes only on an exact match of the current generated form text.
    current_form = pages.parts()["form"]
    assert pages.compare_form(f"Project status:\n\n{current_form}\n", current_form) == []
    assert pages.compare_form("Project status: subnet 772 is live.\n", current_form) != []


def test_the_list_has_every_claim_and_is_linked():
    listed = (ROOT / "docs" / "open.md").read_text()
    assert [name for name, claim in CLAIMS.items() if f"| {claim['claim']} |" not in listed] == []
    assert "](docs/open.md)" in (ROOT / "README.md").read_text()
    home = ROOT / "website" / "src" / "index.html"
    assert not home.exists() or 'href="open.html"' in home.read_text()
