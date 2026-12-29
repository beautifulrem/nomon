"""Which rules hold in which round (docs/engine.md, section 5, "Which rules apply").

A release carries every version of the rules that ever held, and those that will hold from a later round on. The round
decides, never the moment at which a validator was upgraded or restarted.
"""

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from spec.entries import season
from spec.formats import decode, digest, rules_hash
from spec.params import RULES_DIR, domains, load, version_path

LIMIT = 65_536


@dataclass(frozen=True)
class Version:
    number: int
    from_round: int  # the first round that uses it
    scoring: int  # two versions with the same number give every run the same result
    rules: str  # hash of rules.toml
    spec: str  # hash of spec/
    p: dict[str, int]
    base: dict[str, int]  # {domain: base weight in ppm}


def versions(network: str, folder: Path = RULES_DIR) -> tuple[Version, ...]:
    """All frozen versions, the oldest first."""
    table = decode((folder / "frozen.json").read_bytes(), LIMIT)["versions"]
    for number in table:
        if rules_hash(version_path(int(number), folder)) != table[number]["rules"]:
            raise ValueError(f"rules/{number}.toml is not the frozen version {number}")
    return tuple(
        Version(
            number,
            table[str(number)]["from_round"],
            table[str(number)]["scoring"],
            table[str(number)]["rules"],
            table[str(number)]["spec"],
            load(network, version_path(number, folder)),
            domains(version_path(number, folder)),
        )
        for number in range(1, len(table) + 1)
    )


class OldRelease(RuntimeError):
    """This release may not judge or pay any more."""


def seasons_left(network: dict[str, Any], round_: int, p: dict[str, int]) -> int:
    """How many seasons of this release follow the one of the round. After its last season it raises (REL-08).

    `last_season` of networks.toml goes out with the release. A chain that lives for one test has none.
    """
    left = network.get("last_season", season(round_, p) + 2) - season(round_, p)
    if left < 0:
        raise OldRelease(
            f"round {round_} is in season {season(round_, p)}, and this release ends with season "
            f"{network['last_season']}. Install a newer one"
        )
    return left


def validators(network: dict[str, Any], round_: int) -> list[str]:
    """The validators of networks.toml that count in a round. The first one makes the lists, and counts from the first
    round of the record book on. A round before that has no validator, so it is void."""
    return [row["hotkey"] for row in network.get("validators", ()) if row.get("from_round", 0) <= round_]


def signers(network: dict[str, Any], round_: int) -> list[str]:
    """Whose folders an archive has up to a round. The list maker also signs the void rounds in which nobody counts."""
    return validators(network, round_) or [network["validators"][0]["hotkey"]]


def corrections(network: dict[str, Any], number: int, reader: int) -> list[dict]:
    """The corrections of networks.toml that replace round `number` for whoever reads it from round `reader`, the oldest
    first (INC-08)."""
    fixes = network.get("corrections", ())
    return [fix for fix in fixes if fix["round"] <= number < fix["from_round"] <= reader]


def corrected_name(number: int, replaced: str | None) -> str:
    """The folder of a round. `replaced` is the hash of the round.json that it corrects, if it corrects one."""
    return f"{number}-{replaced[:8]}" if replaced else str(number)


def line(network: dict[str, Any], number: int, hash_of: Callable[[str], str | None]) -> list[tuple[str, str | None]]:
    """The folders of a round, each with the hash of the round.json that it corrects. The last one counts. `hash_of`
    gives the hash of the round.json in a folder, or None if there is none yet."""
    found: list[tuple[str, str | None]] = [(str(number), None)]
    for _ in corrections(network, number, sys.maxsize):
        if (replaced := hash_of(found[-1][0])) is None:
            break
        found.append((corrected_name(number, replaced), replaced))
    return found


def finished(base: Path, network: dict[str, Any], number: int) -> list[tuple[Path, str | None]]:
    """The same for the files of a validator, without a correction that is not worked out yet."""

    def hash_of(name: str) -> str | None:
        file = base / name / "round.json"  # it comes last
        return digest("round", file.read_bytes()) if file.is_file() else None

    folders = line(network, number, hash_of)
    return [(base / name, replaced) for name, replaced in folders if replaced is None or hash_of(name)]


def at(known: tuple[Version, ...], round_: int) -> Version:
    """The version of a round, and of the entries of its cutoff."""
    return next(version for version in reversed(known) if version.from_round <= round_)
