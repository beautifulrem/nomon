"""What stakers want: the log of their messages, the stake that counts, and `stakes.json` of a season.

docs/formats.md, section 6, has the rules and their reasons. Nothing here keeps a file: the round stores the entries and
the snapshots, and hands them in again.
"""

from collections.abc import Iterable

from bittensor.sp_core import Keypair

from spec.codes import Refused
from spec.formats import DOMAINS, FILES, check, digest, encode, fits, read_preference, write_preference
from spec.steering import season_at, season_start, snapshot_blocks, steer, support

from .chain import Block, Chain


def write(network: dict, p: dict[str, int], head: int, shares: dict[str, int]) -> str:
    """The text for a staker to sign when `head` is the newest final block. A domain that `shares` leaves out gets 0.

    The block is also the nonce. So a later message has a larger one, and nobody has to remember the last.
    """
    first = network["first_cutoff"]
    until = season_start(season_at(head, first, p) + 1, first, p) - 1
    return write_preference(network["genesis"][2:], network["netuid"], head, until, dict.fromkeys(DOMAINS, 0) | shares)


# --- The log ---


class Log:
    """The append-only log. An entry gets in only through `check`, also when the log of somebody else is read.

    `known` is the hash of the last entry that the reader has seen, `last` of an earlier log. A log that was cut off
    behind some entry is a whole log by itself, and only who knows a later one can tell.
    """

    def __init__(self, network: dict, p: dict[str, int], entries: Iterable[dict] = (), known: str | None = None):
        self.network, self.p = network, p
        self.entries: list[dict] = []
        self.last: str | None = None  # hash of the newest entry
        self.nonces: dict[str, int] = {}  # the last one of each coldkey
        seen = {self.last: 0}
        for number, entry in enumerate(entries):
            try:
                check(FILES["preferences"][0], entry)
                same = self.add(entry["block"], entry["coldkey"], entry["text"], entry["signature"])
            except (Refused, ValueError, TypeError) as error:
                raise Refused("P_LOG", f"entry {number} is not valid here: {error}") from error
            if same != entry:
                raise Refused("P_LOG", f"entry {number} is not the one that follows")
            seen[self.last] = len(self.entries)
        if known not in seen:
            raise Refused("P_LOG", "an entry that was there is missing")
        self.known_entries = seen[known]

    def check(self, block: int, coldkey: str, text: str, signature: str | None) -> dict:
        """The next entry of the log, for a message that is valid in this block. `signature` is None for a remark. What
        only the chain can tell is not checked here."""
        if len(text) > self.p["max_preference_bytes"]:
            raise Refused("P_FORMAT", "too long")
        want, first = read_preference(text), self.network["first_cutoff"]
        if (want["network"], want["netuid"]) != (self.network["genesis"][2:], self.network["netuid"]):
            raise Refused("P_FOREIGN", f"netuid {want['netuid']} of the network {want['network']}")
        if block > want["until"]:
            raise Refused("P_EXPIRED", f"it was good until block {want['until']}, this is block {block}")
        if season_at(want["until"], first, self.p) != season_at(block, first, self.p):
            raise Refused("P_SEASON", f"block {want['until']} is in a later season than block {block}")
        if want["nonce"] <= self.nonces.get(coldkey, -1):
            raise Refused("P_REPLAY", f"nonce {want['nonce']}, the last one was {self.nonces[coldkey]}")
        if signature is None and _keypair(coldkey) is None:
            raise Refused("P_FORMAT", "not an SS58-42 account")
        if signature is not None and not _is_signed(coldkey, text, signature):
            raise Refused("P_SIGNATURE")
        return {
            "block": block,
            "coldkey": coldkey,
            "origin": "remark" if signature is None else "log",
            "previous": self.last,
            "sequence": len(self.entries),
            "signature": signature,
            "text": text,
            "v": 1,
        }

    def add(self, block: int, coldkey: str, text: str, signature: str | None) -> dict:
        entry = self.check(block, coldkey, text, signature)
        if self.entries and block < self.entries[-1]["block"]:
            raise Refused("P_LOG", f"block {block} is before the one of the last entry")
        self.entries.append(entry)
        self.last = digest("preference", encode(entry))
        self.nonces[coldkey] = read_preference(text)["nonce"]
        return entry

    def take_remarks(self, chain: Chain, at: Block) -> list[dict]:
        """Enter the preferences that stand in a final block as remarks. Any other remark is passed over.

        Who keeps the log does this for every block, one after the other. The log is in the order of its blocks, so a
        remark that is read too late has no place any more.
        """
        said = [(sender, text) for sender, text in chain.remarks(at) if text.startswith("nomon preference ")]
        # One question for the whole block. With one for each remark, a few thousand of them would stop every reader.
        hotkeys = _bare_hotkeys(chain, at, sorted({sender for sender, _ in said})) if said else {}
        entered = []
        for sender, text in said:
            try:
                entered.append(self._enter(at, sender, text, None, hotkeys))
            except Refused as error:
                if error.code == "P_LOG":  # nothing that the sender did
                    raise
        return entered

    def take(self, chain: Chain, at: Block, coldkey: str, text: str, signature: str | None) -> dict:
        self.check(at.number, coldkey, text, signature)
        return self._enter(at, coldkey, text, signature, _bare_hotkeys(chain, at, [coldkey]))

    def _enter(self, at: Block, coldkey: str, text: str, signature: str | None, hotkeys: dict[str, str]) -> dict:
        if coldkey in hotkeys:
            raise Refused("P_HOTKEY", f"{coldkey} belongs to {hotkeys[coldkey]}")
        return self.add(at.number, coldkey, text, signature)

    def standing(self, season: int) -> dict[str, dict]:
        """{coldkey: its entry that counts in a season}: the last one from before the season."""
        start = season_start(season, self.network["first_cutoff"], self.p)
        return {entry["coldkey"]: entry for entry in self.entries if entry["block"] < start}


def confirm(chain: Chain, log: Log, blocks: Iterable[int] | None = None) -> None:
    """Verify a third-party log against the chain over `blocks` (default: every block that has an entry in `log`).

    Replays every valid on-chain remark in each audited block before that block's off-chain entries so omitted,
    invented, reordered, or superseded remarks raise `P_LOG`, and zero-stake hotkeys raise `P_HOTKEY`. When `blocks`
    is given, every entry appended after `known` must lie inside `blocks`.
    """
    by_block: dict[int, list[dict]] = {}
    for entry in log.entries:
        by_block.setdefault(entry["block"], []).append(entry)
    audited = set(by_block) if blocks is None else set(blocks)
    for entry in log.entries[log.known_entries :]:
        if entry["block"] not in audited:
            raise Refused("P_LOG", f"entry {entry['sequence']} at block {entry['block']} is outside audited blocks")
    replay = Log(log.network, log.p)
    for number in sorted(audited | set(by_block)):
        here = by_block.get(number, [])
        if number in audited:
            _audit_block(replay, chain, number, here)
        else:
            for entry in here:
                _reenter(replay, entry)
    if replay.entries != log.entries:
        raise Refused("P_LOG", "the log does not match the remarks on chain")


def _audit_block(replay: Log, chain: Chain, number: int, here: list[dict]) -> None:
    at = chain.block(number)
    replay.take_remarks(chain, at)
    for entry in here:
        if entry["origin"] == "log":
            try:
                replay.take(chain, at, entry["coldkey"], entry["text"], entry["signature"])
            except Refused as error:
                if error.code in ("I_CHAIN", "P_HOTKEY"):
                    raise
                raise Refused("P_LOG", f"entry {entry['sequence']} does not fit with the chain: {error}") from error


def _reenter(replay: Log, entry: dict) -> None:
    try:
        replay.add(entry["block"], entry["coldkey"], entry["text"], entry["signature"])
    except Refused as error:
        raise Refused("P_LOG", f"entry {entry['sequence']} does not fit after audited blocks: {error}") from error


def _bare_hotkeys(chain: Chain, at: Block, accounts: list[str]) -> dict[str, str]:
    """{account: its owner} of the hotkeys without stake of their own. A staker who sent with the hotkey is told that
    this moves nothing. An account with stake is a coldkey, whatever else it is: for the fee of one transaction anybody
    can make the address of a stranger their hotkey, and must not silence it that way."""
    owned = {account: owner for account, owner in chain.owners(at, accounts).items() if owner != account}
    held = chain.amounts(at, sorted(owned)) if owned else {}
    return {account: owner for account, owner in owned.items() if held.get(account, 0) <= 0}


def _keypair(account: str) -> Keypair | None:
    """The keypair if `account` is a canonical SS58-42 address, else None."""
    try:
        pair = Keypair(ss58_address=account, ss58_format=42)
    except ValueError, TypeError:
        return None
    return pair if pair.ss58_address == account else None


def _is_signed(coldkey: str, text: str, signature: str) -> bool:
    """Also for a signature over <Bytes>text</Bytes>, which is what a browser wallet makes. The SDK tries both."""
    if not fits("signature", signature) or (pair := _keypair(coldkey)) is None:
        return False
    try:
        return pair.verify(text.encode(), bytes.fromhex(signature))
    except ValueError:  # not 64 bytes
        return False


# --- Stake and season ---


def snapshot(chain: Chain, number: int) -> dict:
    """The stake at the end of a final block, in the form in which it is stored until the season begins."""
    at = chain.block(number)
    return {"block": [at.number, at.hash], "stakes": {who: str(alpha) for who, alpha in chain.stakes(at).items()}}


def mining(bundles: list[dict], owners: dict[str, str]) -> dict[str, set[str]]:
    """{coldkey: domains in which one of its hotkeys has an entry}, from the rows of bundles.json and the answer of
    `Chain.owners`. A sealed entry does not show its domains yet."""
    found: dict[str, set[str]] = {}
    for row in bundles:
        if row["domains"] and row["hotkey"] in owners:
            domains = {domain for domain in DOMAINS if domain[0] in row["domains"]}
            found.setdefault(owners[row["hotkey"]], set()).update(domains)
    return found


def owners(network: dict) -> set[str]:
    """The coldkeys whose stake and wishes move nothing."""
    return {network["owner"], *(row["address"] for row in network["coldkeys"] if row["role"] == "owner")}


def owners_then(network: dict, table: dict) -> set[str]:
    """Those that a signed stake table left out. A coldkey of ours that joined networks.toml later changes no season
    before it, if it stands in no row of the table. Otherwise those of today, which the table does not fit."""
    then, now = set(table["excluded"]), owners(network)
    return now if then - now or (now - then) & {row["coldkey"] for row in table["rows"]} else then


def season_file(
    log: Log,
    season: int,
    snapshots: list[dict],
    miners: dict[str, set[str]],
    claims: dict[str, int],
    ours: set[str] | None = None,
) -> dict:
    """The content of stakes.json.

    `snapshots` are the three of `snapshot_blocks`, in this order, `miners` is what `mining` found, and `claims` are
    those of the season before; empty for the first season. `ours` are the owners of a season that is over.
    """
    network, blocks = log.network, [stored["block"] for stored in snapshots]
    if [number for number, _ in blocks] != snapshot_blocks(season, network["first_cutoff"], log.p):
        raise ValueError(f"these are not the snapshots of season {season}")
    ours = owners(network) if ours is None else ours
    entries = {who: entry for who, entry in log.standing(season).items() if who not in ours}
    wishes = {who: read_preference(entry["text"])["domains"] for who, entry in entries.items()}
    # Who has nothing in one of the snapshots has nothing at all, so the first one names everybody with stake.
    least = {who: min(int(stored["stakes"].get(who, 0)) for stored in snapshots) for who in snapshots[0]["stakes"]}
    stakes = {who: alpha for who, alpha in least.items() if alpha and who not in ours}
    behind, total = support(stakes, wishes, DOMAINS), sum(stakes.values())
    return {
        "blocks": blocks,
        "claims": steer(behind, claims, log.p),
        "excluded": sorted(ours),
        "rows": [
            {
                "alpha": str(stakes.get(who, 0)),
                "coldkey": who,
                "mines": sorted(domain for domain in miners.get(who, ()) if wishes.get(who, {}).get(domain)),
                "sequence": entries[who]["sequence"] if who in entries else None,
            }
            for who in sorted(stakes.keys() | entries.keys())
        ],
        "season": season,
        "support": {domain: str(int(share * total)) for domain, share in behind.items()},
        "total": str(total),
        "v": 1,
    }
