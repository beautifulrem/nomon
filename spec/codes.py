"""The closed list of reason codes: why something was refused, passed over, repeated or ended.

The first letter says where it happened: Commitment, Fetch, Bundle, eXecution, Task, Record, Weights, Preference,
Infrastructure.
A retired code is never used again. docs/formats.md, section 11, shows the same table; a test compares them.
"""


class Refused(ValueError):
    """Something was refused for exactly one listed reason."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


# {code: (meaning, who carries it)}
CODES = {
    "C_FORMAT": ("commitment cannot be parsed", "miner"),
    "C_VERSION": ("unknown version", "miner"),
    "C_LATE": (
        "claim not readable by block 1,800 of the opening round",
        "miner; the entry is over and counts as an entry of its season",
    ),
    "C_EARLY": (
        "claim set to open sooner than the seal allows",
        "miner; the entry is over and counts as an entry of its season",
    ),
    "C_MISMATCH": ("claim does not match the hash, or names another hotkey", "miner"),
    "C_SECOND": ("a second entry in one season", "miner"),
    "C_UNREGISTERED": ("the hotkey has no UID at the cutoff", "miner"),
    "F_UNREACHABLE": (
        "host does not answer",
        "nobody while it is tried again; miner, if the files have not arrived by block 1,800 of the opening round",
    ),
    "F_ADDRESS": ("private address, too many redirects, not HTTPS", "miner"),
    "F_SIZE": ("larger than stated", "miner"),
    "F_HASH": ("content does not match its hash", "miner"),
    "B_MANIFEST": ("wrong key, type or value", "miner"),
    "B_SIZE": ("a module is over its limit", "miner"),
    "B_MODULE": ("not valid Wasm, or a feature, import or count that is not allowed", "miner"),
    "B_COMPILE": ("asks more work of the compiler than is allowed, or the compiler refuses it", "miner"),
    "B_LICENCE": ("licence missing or not on the list", "miner"),
    "B_KNOWN": ("same modules as an earlier entry of another hotkey", "miner"),
    "X_FUEL": ("out of fuel", "miner"),
    "X_MEMORY": ("asked for more memory than allowed", "miner"),
    "X_OUTPUT": ("wrote more than allowed", "miner"),
    "X_BAD_CALL": ("host call with a bad address or length", "miner"),
    "X_TRAP": ("the program stopped itself, or its own error code", "miner"),
    "X_HASH": ("the result is not the new tree", "miner"),
    "X_UNSTABLE": (
        "different results on two machines, also when repeated",
        "miner; the entry is refused, a record ends as after a failed re-test",
    ),
    "T_SIZE": ("task over the size limit, or a second large task in one round", "nobody; next in order"),
    "T_EARLY": ("content was public before the cutoff", "nobody; not listed"),
    "T_PROJECT": (
        "project already in this evaluation, below the age floor, or over the limit for young projects or for one source",
        "nobody; not listed, or next in order",
    ),
    "T_TERMS": (
        "the rules do not list this source for the domain, or its terms do not allow the use",
        "nobody; not listed",
    ),
    "T_GONE": ("file vanished or changed after listing", "nobody; next in order"),
    "T_FORMAT": ("package cannot be unpacked exactly", "nobody; next in order"),
    "T_SAME": ("old and new content are equal", "nobody; next in order"),
    "T_FEW": ("too few projects; domain `insufficient`", "nobody"),
    "R_BEATEN": ("record passed on", "holder; credit fades as before"),
    "R_FAILED": ("holder failed the re-test", "holder; the first failed task ends the record"),
    "R_LEFT": ("hotkey deregistered", "holder"),
    "R_BROKEN_TERMS": ("disqualified, with the term that was broken", "holder"),
    "R_NOT_REBUILT": ("the source does not give the same modules", "holder, after the grace period"),
    "W_KEY": ("our version key is lower than the chain's", "nobody; no weights are sent"),
    "W_CHECK": ("the vector failed a check", "nobody; the last good vector stays"),
    "W_UNCONFIRMED": ("chain does not show what was sent", "nobody; sent again"),
    "P_FORMAT": ("not in the exact form of a preference", "staker; the older preference stays"),
    "P_DOMAIN": ("names a domain that the rules do not have", "staker; the older preference stays"),
    "P_SHARES": ("the shares are more than 1,000,000 ppm together", "staker; the older preference stays"),
    "P_FOREIGN": ("made for another network or subnet", "staker; the older preference stays"),
    "P_SEASON": ("expires in a later season than the one in which it came", "staker; the older preference stays"),
    "P_EXPIRED": ("came after its last block", "staker; the older preference stays"),
    "P_REPLAY": ("its nonce is not above the last one of this coldkey", "staker; the older preference stays"),
    "P_SIGNATURE": ("not signed by the coldkey that it came with", "staker; the older preference stays"),
    "P_HOTKEY": ("came from a hotkey that holds no stake of its own", "staker; the older preference stays"),
    "P_LOG": ("an entry of the log was changed, removed or moved", "who keeps the log; nothing is computed from it"),
    "I_TIMEOUT": ("wall clock", "run again; miner if it repeats"),
    "I_STACK": ("native stack overflow", "run again; miner if it repeats"),
    "I_HOST": ("crash, disk, memory of the host", "run again; miner if it repeats"),
    "I_DISAGREE": (
        "two validators got different results, and the difference went away when repeated",
        "nobody; the repeated result counts",
    ),
    "I_LIST": ("lists not on chain by `list_deadline_block`", "nobody; the round is void"),
    "I_CHAIN": ("stale or contradictory chain data", "nobody; wait"),
}
