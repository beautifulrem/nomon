"""What the chain says at one finalized block, from several endpoints that have to agree.

docs/engine.md, sections 5 and 9. An answer that is stale, incomplete, contradictory or from another chain is `I_CHAIN`:
nobody is charged, and the caller waits.
"""

import asyncio
import fcntl
import hashlib
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

import bittensor as bt
import bittensor_core
from bittensor.sp_core import Keypair

from spec.codes import Refused
from spec.entries import drand_time, round_of
from spec.formats import read_text

# Neither number is a rule, so neither stands in rules.toml: a reader with other numbers waits at other moments and
# reads the same bytes at the same hash.
STALE_SECONDS = 600  # a finalized head older than this is no view of the present
SIGNED_BLOCKS = 16  # a signature that is not on chain by then is void
ENVELOPE = 112  # bytes that a signed call has around it at most, which only the fee depends on
# "Public endpoints are rate-limited (roughly 1 request per second per IP)", and more is answered with 429:
# https://www.bittensor.com/docs/guides/running-a-node, read on 2026-12-28. An endpoint of anybody else that stands in
# networks.toml is the operator's own node, and is asked without a pause.
PUBLIC, PAUSE_SECONDS = ".opentensor.ai", 1.0
PATIENCE_SECONDS = 10  # for a turn. Nobody holds one for longer than the pause, except a program that hangs
drand: Any = bittensor_core  # compiled, so type checkers see nothing in it
SUBTENSOR, COMMITMENTS = "SubtensorModule", "Commitments"
MECHANISM_STEP = 4_096  # the chain keeps mechanism m of subnet n under the number n + 4,096 m
KEYS = 1_000  # how many keys or accounts one request asks for. A node gives no more keys than that
HASHES = 100  # how many hashes one request asks for, when blocks are read one after the other
# What nearly every read of a block needs. The upgrade is the version of the runtime that made the block.
LOOK = (
    ("System", "Number"),
    ("System", "ParentHash"),
    ("System", "LastRuntimeUpgrade"),
    ("Timestamp", "Now"),
    ("System", "Events"),
)
UPGRADE, EVENTS, OWN_HASH = LOOK[2], LOOK[4], ("System", "BlockHash")
# A public endpoint has an allowance for each address, called "historical_references", and refuses once it is spent. For
# blocks from about four days back, a request for LOOK takes some of it, and it grows by four requests a minute. A
# request for one value takes none. Read on both endpoints of the testnet on 2026-12-28. Blocks of the last day are safe.
OLD_BLOCKS = 7_200
# The versions of the chain's program that we have compared with what we use, oldest first. docs/dependencies.md says how.
CHECKED_RUNTIMES = (602, 603)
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


class Turns:
    """The right to ask one public endpoint, for all processes of this machine together, because the endpoint counts the
    requests of an address. Whoever asks holds a lock for the pause after it, and a process that ends lets go of it. The
    lock needs no right to write, so programs of different users share the file.

    A program that hangs with the lock, or a file that cannot be opened, stops nobody: then each connection keeps the
    pause for itself, until it gets the lock again."""

    def __init__(self, host: str, look_seconds: float):
        shared = Path("/run/lock")  # of every Linux with systemd; elsewhere all our programs run as one user
        self.path = (shared if shared.is_dir() else Path(tempfile.gettempdir())) / f"nomon-{host}"
        self.look_seconds, self.patience = look_seconds, PATIENCE_SECONDS

    async def take(self) -> None:
        try:
            held = self._open()
        except OSError:
            return await asyncio.sleep(PAUSE_SECONDS)
        until = time.monotonic() + self.patience
        while True:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    self.patience = PAUSE_SECONDS
                    return os.close(held)
                await asyncio.sleep(self.look_seconds)
        self.patience = PATIENCE_SECONDS
        # Not by the event loop: that of a closed connection ends before the pause does, and nobody would get a turn.
        after = threading.Timer(PAUSE_SECONDS, os.close, [held])
        after.daemon = True
        after.start()

    def _open(self) -> int:
        try:
            return os.open(self.path, os.O_RDONLY)
        except FileNotFoundError:
            try:
                made = os.open(self.path, os.O_RDONLY | os.O_CREAT | os.O_EXCL)
            except FileExistsError:  # Another program was faster.
                return os.open(self.path, os.O_RDONLY)
            os.fchmod(made, 0o644)  # whatever the umask: the other programs run as other users
            return made


class Paced:
    """A connection of the SDK that waits for its turn before each request, also before those it sends again."""

    def __init__(self, socket: Any, turns: Turns):
        self.socket, self.turns = socket, turns
        self.recv, self.close = socket.recv, socket.close

    async def send(self, message: str) -> None:
        await self.turns.take()
        await self.socket.send(message)


def _keep(cache: dict, most: int) -> dict:
    """The cache with room for one more. The oldest entry goes."""
    if len(cache) >= most:
        del cache[next(iter(cache))]
    return cache


def _decode(codec: Any, item: tuple[str, str], shown: Any) -> Any:
    try:
        return codec.decode(codec.storage_entry(*item).value_type, bytes.fromhex(shown[2:]))
    except (TypeError, ValueError, KeyError) as error:
        raise bt.ChainError(f"an unreadable answer for {item[1]}") from error


class Pages(bt.RpcSubstrate):
    """The SDK's own connection at the pace of a public endpoint, and therefore with fewer requests.

    - Maps come in large pages. Two that we read hold the stake of all subnets, over 40,000 rows each; in the SDK's
      pages of 100 that takes ten times as long.
    - The SDK asks for the hash, the header and the runtime of a block before the first read of it, and then for each
      value. Here one request brings what LOOK names, and one the hashes of the next blocks.
    - The events of an old block come alone. LOOK is then read at both ends of each hundred blocks, for the runtime.

    An answer that lacks something or belongs to another block is an error of the endpoint, never an empty value.
    """

    look_seconds = 0.05  # how often it looks whether it is its turn

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self.final = -1  # the newest final block that the endpoint has named
        self.hashes: dict[int, str] = {}  # of final blocks, which keep them
        self.numbers: dict[str, int] = {}
        self.seen: dict[str, dict[tuple[str, str], Any]] = {}
        self.versions: dict[int, int] = {}  # of the runtime that made a block

    async def _ask(self, method: str, *params: Any) -> Any:
        return await self._read(lambda raw: raw.rpc_request(method, list(params)))

    async def _look(self, block_hash: str) -> dict[tuple[str, str], Any]:
        if block_hash in self.seen:
            return self.seen[block_hash]
        runtimes = self.raw._runtimes
        codec = await runtimes.codec_at(None if not self.seen else next(reversed(self.seen)))
        keys = {"0x" + codec.storage_key(codec.storage_entry(*item), []).hex(): item for item in LOOK}
        said = await self._ask("state_queryStorageAt", list(keys), block_hash)
        changes = said[0]["changes"] if isinstance(said, list) and len(said) == 1 else []
        raw = {keys.get(key): value for key, value in changes if value}
        if len(changes) != len(LOOK) or raw.keys() != set(LOOK) or said[0]["block"] != block_hash:
            raise bt.ChainError(f"an incomplete answer for the block {block_hash}")

        def value(item: tuple[str, str]) -> Any:
            return _decode(codec, item, raw[item])

        codec = await self._codec(block_hash, value(UPGRADE)["spec_version"])
        found = {item: value(item) for item in LOOK}
        number, asked = found[LOOK[0]], self.numbers.get(block_hash)
        if asked not in (None, number):
            self.hashes.clear(), self.numbers.clear()
            raise bt.ChainError(f"the state of block {number} for the block {asked}")
        _keep(self.seen, 8)[block_hash] = found
        return found

    async def _codec(self, block_hash: str, version: int) -> Any:
        self.raw._runtimes._spec_by_block_hash.set(block_hash, version)
        return await self.raw._runtimes.codec_at(block_hash)

    async def _version(self, number: int) -> int:
        if number not in self.versions:
            found = (await self._look(await self.block_hash(number)))[UPGRADE]["spec_version"]
            _keep(self.versions, 100)[number] = found
        return self.versions[number]

    async def _events(self, block_hash: str) -> Any:
        number = self.numbers.get(block_hash, self.final)
        if block_hash in self.seen or number > self.final - OLD_BLOCKS:
            return (await self._look(block_hash))[EVENTS]
        first = number - number % HASHES
        version = await self._version(max(first, 1))
        if version != await self._version(first + HASHES):  # Each block between them has to say it itself.
            return (await self._look(block_hash))[EVENTS]
        codec = await self._codec(block_hash, version)
        key = codec.storage_key(codec.storage_entry(*EVENTS), []).hex()
        return _decode(codec, EVENTS, await self._ask("state_getStorage", "0x" + key, block_hash))

    async def finalized_block_number(self) -> int:
        block_hash = await self._ask("chain_getFinalizedHead")
        number = (await self._look(block_hash))[LOOK[0]]
        self.final = max(self.final, number)
        _keep(self.hashes, 1_000)[number] = block_hash
        return number

    async def block_hash(self, block: int | None = None) -> str:
        if block is None:
            return await super().block_hash()
        if block in self.hashes:
            return self.hashes[block]
        # The one before as well, because `_final` asks for a block after the next one, which has its hash.
        numbers = list(range(max(block - 1, 0), max(block, min(block + HASHES, self.final)) + 1))
        hashes = await self._ask("chain_getBlockHash", numbers)
        if not isinstance(hashes, list) or len(hashes) != len(numbers) or None in hashes:
            raise bt.ChainError(f"no hash for one of the blocks {numbers[0]} to {numbers[-1]}")
        if len(set(hashes)) != len(hashes):
            raise bt.ChainError(f"one hash for two of the blocks {numbers[0]} to {numbers[-1]}")
        for number, block_hash in zip(numbers, hashes, strict=True):
            _keep(self.numbers, 1_000)[block_hash] = number
            if number <= self.final:
                _keep(self.hashes, 1_000)[number] = block_hash
        return hashes[numbers.index(block)]

    async def query(self, module: str, storage_function: str, params: Any = None, block_hash: str | None = None) -> Any:
        if block_hash is not None and (module, storage_function) == OWN_HASH:
            return block_hash  # The chain does not store it. This is the block that the endpoint named for the number.
        if block_hash is not None and (module, storage_function) == EVENTS:
            return await self._events(block_hash)
        if block_hash is not None and (module, storage_function) in LOOK:
            return (await self._look(block_hash))[module, storage_function]
        return await super().query(module, storage_function, params, block_hash)

    def _interface(self, endpoint: str, fallbacks: list[str]) -> Any:
        made: Any = super()._interface(endpoint, fallbacks)
        host = urlsplit(endpoint).hostname or ""
        if host.endswith(PUBLIC):
            dial, turns = made._session._connect, Turns(host, self.look_seconds)

            async def paced(url: str) -> Paced:
                await turns.take()
                return Paced(await dial(url), turns)

            made._session._connect = paced
        return made

    async def connect(self) -> None:
        await super().connect()
        raw: Any = self.raw
        raw.query_map = partial(raw.query_map, page_size=KEYS)


class First(Pages):
    """For the publisher, whose calls have the nearest deadlines: it looks ten times as often, so it is mostly next."""

    look_seconds = 0.005


def connect(url: str, pages: type[Pages] = Pages) -> bt.Subtensor:
    """One endpoint alone. The SDK must not go to another one without telling us."""
    return bt.Subtensor(network=url, substrate=pages(url, fallback_endpoints=[], archive_endpoints=[]))


def validator_text(rows: list[dict], hotkey: str, letter: str, round_: int) -> tuple[int, tuple] | None:
    """(block, parsed text) of a list, tasks or result text of one round, if it is among these commitments."""
    for row in rows:
        if row["hotkey"] != hotkey:
            continue
        for kind, data, _ in row["fields"]:
            if kind != "raw":
                continue
            try:
                parsed = read_text(bytes.fromhex(data).decode())
            except ValueError:
                continue
            if parsed[:2] == (letter, round_):
                return row["block"], parsed
    return None


class Unavailable(Refused):
    """Nobody gave a clear answer: no endpoint could, they differ, or nobody has the signature of a drand round."""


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
        """What the endpoints say, one after the other. One that fails is left out and connected again next time.

        An answer in a form that we do not know is a failure too. The SDK raises plain Python errors for it, for example
        after an upgrade of the chain that an endpoint has and its neighbour has not.
        """
        problems = []
        for url in list(self.endpoints):
            try:
                answer = question(self._link(url))
            except (bt.BittensorError, OSError, ValueError, LookupError, TypeError) as error:  # Refused is a ValueError
                self.links.pop(url, None)
                problems.append(f"{url}: {error}")
            else:
                yield answer
        if len(problems) == len(self.endpoints):
            raise Unavailable("I_CHAIN", "; ".join(problems))

    def agreed(self, question: Callable[[Any], Any]):
        first, *others = self.answers(question)
        if any(answer != first for answer in others):
            raise Unavailable("I_CHAIN", "the endpoints differ")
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

    def owner_hotkey(self, at: Block) -> str:
        """The burn recipient at the plan block. The owner in networks.toml is a coldkey."""
        item = (SUBTENSOR, "SubnetOwnerHotkey")
        owner = self.agreed(lambda link: link.query(item, [self.network["netuid"]], block=_held(link, at)))
        if not owner or owner == NOBODY:
            raise Refused("I_CHAIN", "no owner hotkey")
        return owner

    def has_remark(self, number: int) -> bool:
        """Whether a final block has a remark with an event. If the block is old, that costs one request."""

        def read(link) -> tuple:
            _refuse_open(link, number)
            return link.query(EVENTS, block=number), link.query(OWN_HASH, [number], block=number)

        events, _ = self.agreed(read)
        return any(map(_is_remark, events))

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
        return self.prepare_call(hotkey, call, before)

    def prepare_call(self, hotkey: str, call, before: int | None = None) -> Prepared | None:
        """Give a text or weight call the same short lifetime for crash recovery."""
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
        return next((prepared for prepared in self.answers(ask) if before is None or prepared.last < before), None)

    def send(self, prepared: Prepared, signature: bytes) -> bt.ExtrinsicResult | None:
        """Send a signed call to its endpoint once. Its receipt is a hint until finalized read-back.

        A refusal gives the chain's reason. None means the outcome is unknown, even after a connection error.
        Check finalized state before signing again.
        """
        try:
            result = prepared.link.submit_signature(prepared.unsigned, signature)
        except bt.BittensorError, OSError:
            result = None
        if result is None or result.data.get("submission_outcome_unknown"):
            # The next signature goes through another endpoint first.
            self.endpoints.sort(key=lambda url: self.links.get(url) is prepared.link)
            return None
        if not result.success:
            raise Refused("I_CHAIN", f"the chain refuses the call: {result.message}")
        return result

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

    def remark_fee(self, coldkey: str, text: str) -> int:
        """About how much a remark costs, in rao. The highest answer of the endpoints.

        The chain tells the fee of the call alone. Checking the signature and the sender also takes time of a block,
        which on 2026-12-28 was another 40 percent of the fee.
        """
        api = "TransactionPaymentCallApi"

        def ask(link) -> int:
            call = link.compose(_remark(text))
            alone = link.runtime((api, "query_call_info"), [call, len(call.data) + ENVELOPE])
            signed = link.estimate_weight(call, address=coldkey)
            less, more = (link.runtime((api, "query_weight_to_fee"), [cost]) for cost in (alone["weight"], signed))
            return alone["partial_fee"] - less + more

        return max(self.answers(ask))

    def remark(self, coldkey: Keypair, text: str, until: int) -> int | None:
        """Put a remark on chain, signed by a coldkey, and return its block once that is final. It is sent once.

        None: the signature is void, and none of the blocks in which it was good has the remark.
        """
        prepared = self.prepare_call(coldkey.ss58_address, _remark(text), until + 1)
        if prepared is None:
            raise Refused("I_CHAIN", f"too late for block {until}")
        self.send(prepared, coldkey.sign(prepared.unsigned.payload))
        first = prepared.last - SIGNED_BLOCKS + 2
        try:
            for number in range(first, prepared.last + 1):
                while self.head().number < number:
                    self.sleep(self.network["block_seconds"])
                if (coldkey.ss58_address, text) in self.remarks(self.block(number)):
                    return number
        except Refused as error:
            why = (
                f"it was sent. Look for it in the blocks {first} to {prepared.last}, which cannot be read now: {error}"
            )
            raise Refused("I_CHAIN", why) from error
        return None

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
            raise Unavailable("I_CHAIN", f"{chain}, and drand does not answer: {error}") from None
        if not _opens(drand_round, signature):
            raise Unavailable("I_CHAIN", f"{chain}, and drand answers with a wrong signature")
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


FINAL: WeakKeyDictionary[Any, int] = WeakKeyDictionary()  # the newest final block of each connection that we know


def _refuse_open(link, number: int) -> None:
    if number > FINAL.get(link, -1):  # what was final once stays so
        FINAL[link] = link.finalized_block
        if number > FINAL[link]:
            raise Refused("I_CHAIN", f"block {number} is not final")


def _final(link, number: int) -> Block:
    _refuse_open(link, number)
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
        asked = coldkeys[start : start + KEYS]
        found = link.runtime(method, [asked, [netuid]], block=block)
        if missing := set(asked) - found.keys():  # Who holds nothing has an empty row.
            raise Refused("I_CHAIN", f"no stake of {len(missing)} accounts at block {block}")
        amounts |= {
            who: total
            for who, subnets in found.items()
            if netuid in subnets and (total := subnets[netuid]["total"]) > 0
        }
    return amounts


def _remark(text: str):
    return bt.calls.System.remark_with_event(remark=text.encode())


def _is_remark(event: dict) -> bool:
    return (event["module_id"], event["event_id"]) == ("System", "Remarked") and event["extrinsic_idx"] is not None


def _remarks(link, block: int) -> list[tuple[str, str]]:
    """The event names the account that a remark is from, also behind a proxy or a multisig, but holds only the hash of
    the text. The text stands somewhere in the extrinsic. Where it does not, or is no text, there is nothing to read."""
    events = list(filter(_is_remark, link.query(EVENTS, block=block)))
    if not events:
        return []
    info = link.block_info(block)
    if info is None or any(not 0 <= event["extrinsic_idx"] < len(info.extrinsics) for event in events):
        raise Refused("I_CHAIN", f"block {block} has no body for its remarks")
    # One batch can hold ten thousand remarks, so each extrinsic is searched once and not once for each event.
    texts = {}
    for index in {event["extrinsic_idx"] for event in events}:
        for content in _arguments(info.extrinsics[index], "remark"):
            if content.isascii():
                texts[index, "0x" + hashlib.blake2b(content, digest_size=32).hexdigest()] = content.decode()
    said = [(event["attributes"]["sender"], (event["extrinsic_idx"], event["attributes"]["hash"])) for event in events]
    return [(sender, texts[key]) for sender, key in said if key in texts]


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
