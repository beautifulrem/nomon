"""Integer apportionment."""


def apportion(weights: dict[str, int], total: int) -> dict[str, int]:
    """Largest-remainder split of `total` in proportion to `weights`; ties go to the smaller key."""
    if any(w < 0 for w in weights.values()):
        raise ValueError("weights must be non-negative")
    mass = sum(weights.values())
    if mass == 0:
        raise ValueError("nothing to apportion")
    out = {k: w * total // mass for k, w in weights.items()}
    left = total - sum(out.values())
    for k in sorted(weights, key=lambda k: (-(weights[k] * total % mass), k))[:left]:
        out[k] += 1
    return out
