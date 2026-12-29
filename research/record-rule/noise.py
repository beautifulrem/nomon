"""Noise between two real methods of similar strength, per task, from the domain study.

Writes noise.json. The saving is relative and capped as in spec/records.py; simulate.py centres it.
"""

import json
import pathlib
import statistics

HERE = pathlib.Path(__file__).resolve().parent
CAP = 0.25
PAIRS = {
    "native": ("g1", "g2", {"deb", "wheelnat", "native", "container"}),
    "android": ("hdiff", "bsdiff", {"apk"}),
    "weights": ("ulp2", "xor2", {"ai_finetune", "ai_step"}),
}


def main():
    rows = [json.loads(x) for x in (HERE.parent / "domain-study/results/sizes.jsonl").read_text().splitlines()]
    out = {}
    for domain, (a, b, kinds) in PAIRS.items():
        ratios = [r["size"][b] / r["size"][a] for r in rows if r["kind"] in kinds and a in r["size"] and b in r["size"]]
        # Dividing by the median ratio removes the difference in strength and leaves the noise.
        mid = statistics.median(ratios)
        saving = [max(-CAP, min(CAP, 1 - x / mid)) for x in ratios]
        out[domain] = {"methods": [a, b], "tasks": 24, "saving": [round(s, 4) for s in saving]}
        print(
            f"{domain}: {len(saving)} tasks, spread {statistics.stdev(saving):.1%}, {sum(abs(s) == CAP for s in saving)} at the cap"
        )
    (HERE / "noise.json").write_text(json.dumps(out) + "\n")


if __name__ == "__main__":
    main()
