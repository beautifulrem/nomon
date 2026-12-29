"""The limits of one job of the runner: fuel, memory, output and time (docs/engine.md, section 4)."""

MIB = 1_048_576
MS = 1_000


def job_limits(kind: str, old_bytes: int, new_bytes: int, p: dict[str, int]) -> dict:
    """`limits` in the job.json of one task (docs/formats.md, section 8). A check of a module runs nothing: no fuel.

    Only the clock differs from what the codec may use: it ends a job whose host is stuck.
    """
    if min(old_bytes, new_bytes) < 0:
        raise ValueError("sizes of trees must not be negative")
    mib = -(-(old_bytes + new_bytes) // MIB)
    fuel = 0 if kind == "check" else p[f"fuel_{kind}_fixed"] + p[f"fuel_{kind}_per_mib"] * mib
    compile_ms = p["max_compile_seconds"] * MS
    return {
        "compile_ms": compile_ms,
        "fuel": str(fuel),
        "memory": p["guest_memory_bytes"],
        "output": new_bytes,
        "wall_ms": compile_ms - (-fuel * MS // p["min_fuel_per_second"]),
    }
