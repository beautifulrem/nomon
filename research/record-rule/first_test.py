"""The smallest gain that is worth sending, when the first test of an entry asks what X2 chose.

X15 measured it for one test that asks a wealth of 2,560 (bets.py). Since X2 an entry has one stake for all its tests
and puts half of it into the first, which therefore asks 5,120. These are the same runs with the same seeds at both
thresholds, for the bets 1 and 2 with screening and 3% of the noise in common. Writes first_test.json. Usage, from the
root of the repository:

    uv run --with numpy python research/record-rule/first_test.py
"""

import json

from bets import HERE, NEED, RULES, SHARED, TERM, TEXT, P, laws, smallest, table

from spec.formats import digest
from spec.records import goal


def main():
    needs, rows = (round(NEED), goal(P, 1)), []
    for i, law in enumerate(laws()):
        job = (3 * i + 1, law, SHARED[1], "a", True)  # the seed that bets.py gives this law at this share of noise
        rows.append({"law": law, "gain": {str(need): smallest(job, need)["gain"] for need in needs}})
    result = {"rules": {"version": RULES["meta"]["version"], "sha256": digest("rules", TEXT)}, "smallest_gain": rows}
    (HERE / "first_test.json").write_text(json.dumps(result) + "\n")
    title = f"Smallest gain that is proven within {TERM} rounds in 80% of the runs, by the wealth that the test asks"
    lines = [[r["law"], *(f"{r['gain'][str(need)]:.1%}" for need in needs)] for r in rows]
    table(title, ["Noise", *(f"{need:,}" for need in needs)], lines)
    print(f"\nrules: {json.dumps(result['rules'])}")


if __name__ == "__main__":
    main()
