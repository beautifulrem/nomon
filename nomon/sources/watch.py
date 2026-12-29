"""Say which recorder has gone quiet: `python -m nomon.sources.watch <folder>`, started by a timer once an hour.

A day that nobody recorded cannot be fetched again, so a recorder that fails or is not started must be noticed. For each
source of rules.toml this writes how long ago its last good run ended: into `<folder>/watch.prom` for a monitor, and into
the journal for people. The time in the file shows a monitor that the check itself is alive.
"""

import json
import sys
import time
from collections.abc import Callable
from pathlib import Path

from spec.params import sources

from .memory import P, write
from .record import size_of


def age_of(folder: Path, source: str, now: int) -> int | None:
    """Seconds since the last good run of a source ended, from its daily files. None if there was none."""
    for runs in sorted(folder.glob(f"days/*/{source}.runs.jsonl"), reverse=True):
        ended = [row["ended"] for row in map(json.loads, runs.read_text().splitlines()) if row["outcome"] == "ok"]
        if ended:
            return now - max(ended)
    return None


def warning(source: str, age: int | None) -> str:
    """What the journal gets: `<3>` wakes somebody, `<4>` warns, and nothing is said of a source that is well."""
    if age is None:
        return f"<3>{source}: no good run yet"
    level = "<3>" if age >= P["record_quiet_alarm_seconds"] else "<4>" if age >= P["record_quiet_warn_seconds"] else ""
    return level and f"{level}{source}: no good run for {age // 3600} hours"


def run(folder: Path, clock: Callable = time.time) -> int:
    """Write the file and the warnings. Returns 1 if somebody has to be woken."""
    now = int(clock())
    listed = sorted(source for names in sources().values() for source in names)
    ages = {source: age_of(folder, source, now) for source in listed}
    said = [line for line in map(warning, ages, ages.values()) if line]
    lines = [
        f'nomon_source_last_ok_seconds{{source="{source}"}} {"+Inf" if age is None else age}'
        for source, age in ages.items()
    ]
    lines += [f"nomon_records_bytes {size_of(folder)}", f"nomon_watch_time_seconds {now}"]
    write(folder / "watch.prom", "".join(f"{line}\n" for line in lines).encode())
    print(*said, f"watched {len(ages)} sources, {len(said)} of them quiet", sep="\n")
    return int(any(line.startswith("<3>") for line in said))


if __name__ == "__main__":
    sys.exit(run(Path(sys.argv[1])))
