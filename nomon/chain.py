"""What the chain says at one finalized block, from several endpoints that have to agree.

docs/engine.md, sections 5 and 9. An answer that is stale, incomplete, contradictory or from another chain is `I_CHAIN`:
nobody is charged, and the caller waits.
"""

import hashlib
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from typing import Any

import bittensor as bt
import bittensor_core

from spec.codes import Refused
from spec.entries import drand_time, round_of

# Neither number is a rule, so neither stands in rules.toml: a reader with other numbers waits at other moments and
# reads the same bytes at the same hash.
STALE_SECONDS = 600  # a finalized head older than this is no view of the present
SIGNED_BLOCKS = 16  # a signature that is not on chain by then is void
drand: Any = bittensor_core  # compiled, so type checkers see nothing in it
SUBTENSOR, COMMITMENTS = "SubtensorModule", "Commitments"
KEYS = 1_000  # how many keys or accounts one request asks for. A node gives no more keys than that
NOBODY = "5C4hrfjw9DjXZTzV3MwzrrAr9P1MJhSrvWGWqi1eSuyUpnhM"  # 32 zero bytes: the owner of what is no hotkey


@dataclass(frozen=True)
class Block:
    number: int
    hash: str  # 64 hex digits without 0x, as in all our files
    time: int


@dataclass(frozen=True)
class Prepared:
    """A commitment that waits for its signature. Nothing has left yet."""

    link: Any
    unsigned: Any  # of the SDK; `payload` is what the hotkey signs
    last: int  # the last block that can hold it. After that the signature is void


class Pages(bt.RpcSubstrate):
    """The SDK's own connection, but with maps in large pages. Two maps that we read hold the stake of all subnets, over
    40,000 rows each; in the SDK's pages of 100 that takes ten times as long."""

    async def connect(self) -> None:
        await super().connect()
        raw: Any = self.raw
        raw.query_map = partial(raw.query_map, page_size=KEYS)


def connect(url: str) -> bt.Subtensor:
    """One endpoint alone. The SDK must not go to another one without telling us."""
    return bt.Subtensor(network=url, substrate=Pages(url, fallback_endpoints=[], archive_endpoints=[]))


class Chain:
    def __init__(
        self,
        network: dict,
        connect: Callable[[str], Any] = connect,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.network, self.connect, self.clock, self.sleep = network, connect, clock, sleep
        self.endpoints: list[str] = list(network["endpoints"])  # in the order in which they are asked
        self.links: dict[str, Any] = {}

    def _link(self, url: str):
        if url not in self.links:
            link = self.connect(url)
            if link.query(("System", "BlockHash"), [0]) != self.network["genesis"]:
                raise Refused("I_CHAIN", "another chain")
            self.links[url] = link
        return self.links[url]

    def answers(self, question: Callable[[Any], Any]) -> Iterator:
        """What the endpoints say, one after the other. One that fails is left out and connected again next time."""
        problems = []
        for url in list(self.endpoints):
            try:
                answer = question(self._link(url))
            except (Refused, bt.BittensorError, OSError) as error:
                self.links.pop(url, None)
                problems.append(f"{url}: {error}")
            else:
                yield answer
        if len(problems) == len(self.endpoints):
            raise Refused("I_CHAIN", "; ".join(problems))

    def agreed(self, question: Callable[[Any], Any]):
        first, *others = self.answers(question)
        if any(answer != first for answer in others):
            raise Refused("I_CHAIN", "the endpoints differ")
        return first

    def block(self, number: int, hash: str | None = None) -> Block:
        """A finalized block, the same for every endpoint that has it. `hash` is what somebody stored for this number:
        if the chain has another one there, it is not the chain that the hash was read from."""
        found = self.agreed(lambda link: _final(link, number))
        if hash not in (None, found.hash):
            raise Refused("I_CHAIN", f"block {number} is not the one that was stored")
        return found

    def head(self) -> Block:
        """The newest block that is final for every endpoint with a fresh view."""
        return self.block(min(self.answers(self._fresh)))

    def _fresh(self, link) -> int:
        """The finalized head of an endpoint, if it is a view of the present."""
        number = link.finalized_block
        if self.clock() - _time(link, number) > STALE_SECONDS:
            raise Refused("I_CHAIN", f"block {number} is old")
        return number

    def hotkeys(self, at: Block) -> list[str]:
        """The registered hotkeys in the order of their UIDs."""
        return self.agreed(lambda link: _hotkeys(link, self.network["netuid"], _held(link, at)))

    def commitments(self, at: Block) -> list[dict]:
        """Every commitment that stands at the end of a block, by hotkey. spec/entries.py explains the fields."""
        return self.agreed(lambda link: _commitments(link, self.network["netuid"], _held(link, at)))

    def entries(self, cutoff: Block, p: dict[str, int]) -> list[dict]:
        """The commitments that belong to the round of a cutoff block, as they stand one block before it.

        The cutoff block itself has to be final. Until then the block before it can be replaced, and the list with it.
        """
        first, netuid = self.network["first_cutoff"], self.network["netuid"]
        rows = self.agreed(lambda link: _commitments(link, netuid, _held(link, cutoff) - 1))
        return [row for row in rows if round_of(row["block"], first, p) == round_of(cutoff.number - 1, first, p)]

    def stakes(self, at: Block) -> dict[str, int]:
        """{coldkey: alpha of our subnet that it holds at the end of a block, over all hotkeys}. docs/formats.md,
        section 6, says what counts. The chain has no list of the stakers of a subnet, so this takes minutes."""
        return self.agreed(lambda link: _stakes(link, self.network["netuid"], _held(link, at)))

    def amounts(self, at: Block, coldkeys: list[str]) -> dict[str, int]:
        """The same for some coldkeys only, in a second. Who holds nothing is left out."""
        return self.agreed(lambda link: _amounts(link, self.network["netuid"], _held(link, at), coldkeys))

    def owners(self, at: Block, accounts: list[str]) -> dict[str, str]:
        """{hotkey: the coldkey that owns it} of those accounts that are a hotkey."""
        item, params = (SUBTENSOR, "Owner"), [[account] for account in accounts]
        found = self.agreed(lambda link: link.query_batch(item, params, block=_held(link, at)) if params else [])
        return {hotkey: coldkey for hotkey, coldkey in zip(accounts, found, strict=True) if coldkey != NOBODY}

    def remarks(self, at: Block) -> list[tuple[str, str]]:
        """(sender, text) of every remark with an event in a block, in their order."""
        return self.agreed(lambda link: _remarks(link, _held(link, at)))

    def commit(self, wallet: bt.Wallet, fields: list[list], before: int) -> int:
        """Put a commitment on chain, signed by the hotkey, and return its block once that is final.

        It gets on chain before the block `before` or never. A signature goes to one endpoint, once, and only a
        finalized block says what became of it. The next endpoint gets a new signature when the old one is void and
        the chain does not hold the commitment: sent sooner, both could arrive.
        """
        hotkey = wallet.hotkey.ss58_address
        for _ in self.endpoints:
            prepared = self.prepare(hotkey, fields, before)
            if prepared is None:
                raise Refused("I_CHAIN", f"too late for block {before}")
            self.send(prepared, wallet.hotkey.sign(prepared.unsigned.payload))
            block = self.landed(hotkey, fields, prepared.last)
            if block is not None:
                return block
        raise Refused("I_CHAIN", "no endpoint brought the commitment on chain")

    def prepare(self, hotkey: str, fields: list[list], before: int) -> Prepared | None:
        """A commitment for the hotkey to sign, from the first endpoint whose signature the chain can still take and
        only before the block `before`. None: no endpoint that answers has such a signature, and their heads only
        move on, so it is too late for good."""
        info = {"fields": [_chain_field(*field) for field in fields]}
        call = bt.calls.Commitments.set_commitment(netuid=self.network["netuid"], info=info)
        newest = max(self.answers(self._fresh))

        def ask(link) -> Prepared:
            unsigned = link.prepare_call(call, address=hotkey, period=SIGNED_BLOCKS)
            # The SDK ties a signature to the finalized head of its endpoint, and the chain takes it in the blocks
            # after that one, as many as the period says less one. An endpoint far behind the others would hand out
            # a signature that is void already.
            last = unsigned.era["current"] + SIGNED_BLOCKS - 1
            if last <= newest:
                raise Refused("I_CHAIN", f"block {last} is final already")
            return Prepared(link, unsigned, last)

        # An endpoint that is a block behind can still be in time where the one before it is not.
        return next((prepared for prepared in self.answers(ask) if prepared.last < before), None)

    def send(self, prepared: Prepared, signature: bytes) -> bool:
        """Hand a signed commitment to the endpoint that prepared it, once. True: the endpoint says it is on chain.

        Refused: the chain did not take it and says why. False is every other end, also an error or a lost
        connection: it is open whether the commitment is on its way. Whatever the endpoint says, only `landed` knows,
        and it has to be asked before anything is signed again.
        """
        try:
            result = prepared.link.submit_signature(prepared.unsigned, signature)
        except bt.BittensorError, OSError:
            result = None
        if result is None or result.data.get("submission_outcome_unknown"):
            # The next signature goes through another endpoint first.
            self.endpoints.sort(key=lambda url: self.links.get(url) is prepared.link)
            return False
        if not result.success:
            raise Refused("I_CHAIN", f"the chain refuses the commitment: {result.message}")
        return True

    def landed(self, hotkey: str, fields: list[list], last: int) -> int | None:
        """The block in which the hotkey's commitment got these fields, as soon as a finalized block shows it.

        None: the block `last` is final and the chain holds something else, so a signature that was good up to `last`
        can do nothing any more. Until one of the two is certain, this waits.
        """
        while True:
            head = self.head()
            for row in self.commitments(head):
                if row["hotkey"] == hotkey and row["fields"] == fields:
                    return row["block"]
            if head.number >= last:
                return None
            self.sleep(self.network["block_seconds"])

    def signature(self, drand_round: int) -> str | None:
        """What opens the seals of a drand round, from the chain or else from a relay of drand.

        None: the moment of the round has not come. After that moment a signature exists, and who cannot get a right
        one knows nothing about a seal: `I_CHAIN`, so that an unreachable relay is never charged to a miner. A right
        one opens a seal of its round, so it does not matter who had it, and the relay is asked also when no endpoint
        of the chain answers.
        """
        try:
            pulses = list(self.answers(lambda link: link.query(("Drand", "Pulses"), [drand_round])))
            chain = f"no pulse {drand_round} on chain"
        except Refused as error:
            pulses, chain = [], f"the chain does not answer ({error})"
        for signature in [pulse["signature"][2:] for pulse in pulses if pulse]:
            if _opens(drand_round, signature):
                return signature
        if drand_time(drand_round) > self.clock():
            return None
        try:
            signature = drand.get_signature_for_round(drand_round)
        except ValueError as error:
            raise Refused("I_CHAIN", f"{chain}, and drand does not answer: {error}") from None
        if not _opens(drand_round, signature):
            raise Refused("I_CHAIN", f"{chain}, and drand answers with a wrong signature")
        return signature


def seal(content: bytes, drand_round: int) -> str:
    """A time-locked field that anybody can open once drand has published the round."""
    whole, _ = drand.encrypt_at_round(content, drand_round)
    return drand.inner_ciphertext(whole).hex()


def open_seal(sealed: str, drand_round: int, signature: str) -> bytes | None:
    """The content of a time-locked field, or None if it does not open. Like the chain, it reads both forms of a seal:
    the bare one, and the one of the SDK with length and round around it. What the chain would not open does not
    open here either."""
    bare, tail = bytes.fromhex(sealed), drand_round.to_bytes(8, "little")
    try:
        if not _is_seal(bare) and bare.endswith(tail):
            bare = bytes(drand.inner_ciphertext(bare))
        # Two bytes hold a length up to 16,383. The chain has no time-locked field above 1,024 bytes.
        if not _is_seal(bare) or len(bare) >= 1 << 14:
            return None
        whole = (len(bare) << 2 | 1).to_bytes(2, "little") + bare + tail  # the form of the SDK, the only one it opens
        return bytes(drand.decrypt_with_signature(whole, signature))
    except ValueError:
        return None
    except BaseException as error:
        # A panic of the compiled part is no Exception. `_is_seal` keeps the one that we know away. Another one must
        # not stop a validator, and nothing else may be caught with it.
        if type(error).__name__ != "PanicException":
            raise
        return None


def _is_seal(bare: bytes) -> bool:
    """Whether these bytes are laid out as a seal that the chain opens: a point of 96 bytes, then two parts of 32
    bytes, the encrypted content and the name of the cipher, each with its length in 8 bytes before it, and nothing
    behind. The chain refuses every other layout. The SDK opens some of them and panics on others."""
    at, lengths = 96, []
    for _ in range(4):
        lengths.append(int.from_bytes(bare[at : at + 8], "little"))
        at += 8 + lengths[-1]
    return at == len(bare) and lengths[:2] == [32, 32]


def _opens(drand_round: int, signature: str) -> bool:
    """Whether this is the signature of the round. A wrong one must not make a miner's seal look broken."""
    return open_seal(seal(b"probe", drand_round), drand_round, signature) == b"probe"


# --- One endpoint ---


def _time(link, number: int) -> int:
    return link.query(("Timestamp", "Now"), block=number) // 1_000


def _final(link, number: int) -> Block:
    if number > link.finalized_block:
        raise Refused("I_CHAIN", f"block {number} is not final")
    # A block does not hold its own hash. The next one does, and every next one names the same final block.
    return Block(number, link.query(("System", "ParentHash"), block=number + 1)[2:], _time(link, number))


def _held(link, at: Block) -> int:
    """The number of a block, if this endpoint has it as final under the same hash. Every read goes through here."""
    if _final(link, at.number) != at:
        raise Refused("I_CHAIN", f"another block {at.number}")
    return at.number


def _hotkeys(link, netuid: int, block: int) -> list[str]:
    count = link.query((SUBTENSOR, "SubnetworkN"), [netuid], block=block)
    keys = link.query_batch((SUBTENSOR, "Keys"), [[netuid, uid] for uid in range(count)], block=block)
    if len(keys) != count or not all(keys):
        raise Refused("I_CHAIN", "a part of the hotkeys is missing")
    return keys


def _field(value) -> list:
    name, content = next(iter(value.items())) if isinstance(value, dict) else (value, {})
    if name == "TimelockEncrypted":
        return ["sealed", _bytes(content["encrypted"]).hex(), content["reveal_round"]]
    if name.startswith(("Raw", "BigRaw")):
        return ["raw", _bytes(content).hex(), None]
    return ["other", "", None]


def _bytes(shown) -> bytes:
    """The bytes of a field. The SDK shows them as text if their length is not fixed and they are UTF-8 that does not
    begin with 0x, else as 0x and pairs of lower-case hex digits, and an empty field of fixed length as an empty
    list. So what begins with 0x is the second form, and nothing is lost on the way. Only that exact spelling is read
    as hex digits: `bytes.fromhex` alone would also take capital digits and skip white space, which the SDK never
    writes."""
    if not isinstance(shown, str):
        return bytes(shown)
    if re.fullmatch("0x(?:[0-9a-f]{2})*", shown):
        return bytes.fromhex(shown[2:])
    return shown.encode()


def _chain_field(kind: str, data: str, drand_round: int | None) -> dict:
    content = bytes.fromhex(data)
    if kind == "sealed":
        return {"TimelockEncrypted": {"encrypted": content, "reveal_round": drand_round}}
    return {f"Raw{len(content)}" if len(content) <= 128 else "BigRaw": content}


def _commitments(link, netuid: int, block: int) -> list[dict]:
    hotkeys, item = _hotkeys(link, netuid, block), (COMMITMENTS, "CommitmentOf")
    rows = dict(link.query_map(item, [netuid], block=block))
    # A list that ends too early looks complete. Asked one by one, no registered hotkey can be missing.
    single = link.query_batch(item, [[netuid, hotkey] for hotkey in hotkeys], block=block)
    if [rows.get(hotkey) for hotkey in hotkeys] != single:
        raise Refused("I_CHAIN", "a part of the commitments is missing")
    return [
        {"hotkey": hotkey, "block": row["block"], "fields": [_field(field) for field in row["info"]["fields"]]}
        for hotkey, row in sorted(rows.items())
    ]


def _stakes(link, netuid: int, block: int) -> dict[str, int]:
    alpha = link.query_map((SUBTENSOR, "TotalHotkeyAlpha"), [], block=block)
    hotkeys = [hotkey for (hotkey, subnet), _ in alpha if subnet == netuid]
    positions = [
        coldkey
        for hotkey in hotkeys
        for (coldkey, subnet), _ in link.query_map((SUBTENSOR, "AlphaV2"), [hotkey], block=block)
        if subnet == netuid
    ]
    stakes = _amounts(link, netuid, block, sorted(set(positions)))
    # The chain rounds each position down, so its own sum is a little larger, by less than one for each row.
    lost = link.query((SUBTENSOR, "TotalAlphaStaked"), [netuid], block=block) - sum(stakes.values())
    if not 0 <= lost <= len(positions) + len(hotkeys):
        raise Refused("I_CHAIN", f"{lost} of the alpha is with nobody")
    return stakes


def _amounts(link, netuid: int, block: int, coldkeys: list[str]) -> dict[str, int]:
    """A position is a share in the pool of its hotkey. What the shares are worth is worked out by the chain itself."""
    method, amounts = ("StakeInfoRuntimeApi", "get_stake_availability_for_coldkeys"), {}
    for start in range(0, len(coldkeys), KEYS):
        found = link.runtime(method, [coldkeys[start : start + KEYS], [netuid]], block=block)
        amounts |= {
            who: total
            for who, subnets in found.items()
            if netuid in subnets and (total := subnets[netuid]["total"]) > 0
        }
    return amounts


def _remarks(link, block: int) -> list[tuple[str, str]]:
    """The event names the account that a remark is from, also behind a proxy or a multisig, but holds only the hash of
    the text. The text stands somewhere in the extrinsic. Where it does not, or is no text, there is nothing to read."""
    events = [
        event
        for event in link.query(("System", "Events"), block=block)
        if (event["module_id"], event["event_id"]) == ("System", "Remarked") and event["extrinsic_idx"] is not None
    ]
    if not events:
        return []
    info = link.block_info(block)
    if info is None or any(not 0 <= event["extrinsic_idx"] < len(info.extrinsics) for event in events):
        raise Refused("I_CHAIN", f"block {block} has no body for its remarks")
    found = []
    for event in events:
        sender, hash = event["attributes"]["sender"], event["attributes"]["hash"]
        for content in set(_arguments(info.extrinsics[event["extrinsic_idx"]], "remark")):
            if "0x" + hashlib.blake2b(content, digest_size=32).hexdigest() == hash and content.isascii():
                found.append((sender, content.decode()))
    return found


def _arguments(call, name: str) -> Iterator[bytes]:
    """The bytes that calls inside calls have under a name. The chain takes calls 256 deep, which is too deep for a
    function that calls itself."""
    left = [call]
    while left:
        part = left.pop()
        if isinstance(part, dict) and part.get("name") == name and isinstance(part.get("value"), str):
            yield _bytes(part["value"])
        elif isinstance(part, dict):
            left.extend(part.values())
        elif isinstance(part, list | tuple):
            left.extend(part)
