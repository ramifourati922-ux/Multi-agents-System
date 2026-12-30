"""Manual check of the judge.

python -m eval.manual sample   writes eval/manual/sample.csv: fill the column `my_verdict` with
                               supported, partial, unsupported or contradicted
python -m eval.manual score    compares the filled file with the judge

The verdicts of the judge are kept in another file, so they cannot influence the reviewer.
"""

import csv
import json
import random
import sys
from pathlib import Path
from typing import Any

from eval.run import RESULTS, Evaluation
from settings import ROOT, get_settings

FOLDER = ROOT / "eval" / "manual"
SIZE = 30


def draw(records: list[dict[str, Any]], size: int = SIZE) -> list[dict[str, str]]:
    """Spread over reports and variants, with half of the sample from claims the judge doubted.

    Without this, a sample of mostly supported claims would show agreement by chance alone.
    """
    rng = random.Random(7)
    claims = [{**v, "topic": r["topic"], "variant": r["variant"]}
              for r in records for v in r["score"]["verdicts"]]  # fmt: skip
    rng.shuffle(claims)
    doubted = [c for c in claims if c["verdict"] != "supported"][: size // 2]
    accepted = [c for c in claims if c["verdict"] == "supported"][: size - len(doubted)]
    sample = doubted + accepted
    rng.shuffle(sample)
    return sample


def agreement(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    """On the question that precision asks: fully supported, or not."""
    yes = [(a == "supported", b == "supported") for a, b in pairs]
    n = len(yes)
    observed = sum(a == b for a, b in yes) / n
    p, q = sum(a for a, _ in yes) / n, sum(b for _, b in yes) / n
    chance = p * q + (1 - p) * (1 - q)
    kappa = None if chance == 1 else (observed - chance) / (1 - chance)
    return {"n": n, "agreement": observed, "kappa": kappa}


def write_sample(records: list[dict[str, Any]], folder: Path = FOLDER) -> int:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "sample.csv"
    if path.exists():
        print(f"{path} exists. Rename it first, so that your verdicts are not lost.")
        return 1
    sample = draw(records)
    with path.open("w", encoding="utf-8-sig", newline="") as file:  # the BOM helps Excel
        writer = csv.writer(file)
        writer.writerow(["id", "claim", "source_text", "url", "my_verdict"])
        for i, c in enumerate(sample, 1):
            writer.writerow([i, c["claim"], c["evidence"], c["url"], ""])
    judge = {str(i): c["verdict"] for i, c in enumerate(sample, 1)}
    (folder / "judge.json").write_text(json.dumps(judge), "utf-8")
    print(f"{len(sample)} claims to check in {path}")
    return 0


def score(folder: Path = FOLDER, results: Path = RESULTS) -> int:
    judge = json.loads((folder / "judge.json").read_text("utf-8"))
    with (folder / "sample.csv").open(encoding="utf-8-sig", newline="") as file:
        rows = [(r["id"], r["my_verdict"].strip().lower()) for r in csv.DictReader(file)]
    known = {"supported", "partial", "unsupported", "contradicted"}
    pairs = [(v, judge[i]) for i, v in rows if v in known]
    if len(pairs) < len(rows):
        print(f"{len(rows) - len(pairs)} of {len(rows)} claims have no valid verdict yet")
        return 1
    result = agreement(pairs)
    (results / "manual.json").write_text(json.dumps(result, indent=2), "utf-8")
    print(result)
    return 0


def main() -> int:
    if sys.argv[1:] == ["score"]:
        return score()
    if sys.argv[1:] == ["sample"]:
        folder = Evaluation(get_settings()).folder
        records = [json.loads(p.read_text("utf-8")) for p in sorted(folder.glob("*.score.json"))]
        return write_sample(records)
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main())
