"""Score frozen synthetic cases by layout and image effect."""
from argparse import ArgumentParser
from collections import Counter, defaultdict
import json
from pathlib import Path

from backend.experiments.medication_ocr.common.document_draft import build_draft
from backend.experiments.medication_ocr.common.recognize_medication_document import compact
from backend.experiments.medication_ocr.medication_bag.synthetic_realistic.candidate import evaluate_views

ROOT = Path(__file__).resolve().parent


def baseline(a, b):
    draft = build_draft(a, second_view=b)
    return draft["document_type"], [{k: f["candidate_value"] for k, f in row["fields"].items()}
                                     for row in draft["medications"]]


def equal(a, b):
    return a is not None and compact(str(a)).casefold() == compact(str(b)).casefold()


def count(stats, kind, rows, truth):
    stats["documents"] += 1
    stats["classified"] += kind == "medication_bag"
    stats["slots"] += sum(len(row) for row in truth)
    if len(truth) > 1:
        stats["multi"] += 1
        stats["paired"] += len(rows) == len(truth) and all(
            equal(p.get("name"), t["name"]) and equal(p.get("strength"), t["strength"]) and
            any(equal(p.get(k), t[k]) for k in ("dosage","frequency"))
            for p, t in zip(rows, truth))
    for i, row in enumerate(rows):
        for key, val in row.items():
            if val is not None:
                stats["filled"] += 1
                if i < len(truth):
                    stats["covered"] += 1
                    stats["exact"] += equal(val, truth[i][key])


def report(c):
    def rate(a, b):
        return round(c[a]/c[b], 6) if c[b] else None
    return {**dict(c), "classification":rate("classified","documents"), "accuracy":rate("exact","filled"),
            "coverage":rate("covered","slots"), "wrong_fill":round(1-rate("exact","filled"),6) if c["filled"] else None,
            "multi_pairing":rate("paired","multi")}


def main():
    p = ArgumentParser(description=__doc__)
    p.add_argument("split", choices=("train","val","test"))
    p.add_argument("cache", type=Path)
    p.add_argument("report", type=Path)
    args = p.parse_args()
    manifest = json.loads((ROOT/"manifests/dataset.json").read_text())
    bins = defaultdict(Counter)
    for item in manifest["images"]:
        if item["split"] != args.split:
            continue
        a,b = json.loads((args.cache/(Path(item["image"]).stem+".json")).read_text())
        gold = json.loads((ROOT/item["annotation"]).read_text())
        expected = [row["fields"] for row in gold["medications"]]
        existing = baseline(a,b)
        improved = evaluate_views(a,b)
        if improved == ("medication_bag", []) and existing[0] == "medication_bag":
            improved = existing
        for arm,(kind,rows) in (("baseline", existing), ("candidate", improved)):
            for label in ("overall",item["layout"],item["effect"]):
                count(bins[arm,label],kind,rows,expected)
    with args.report.open("x") as out:
        json.dump({arm:{label:report(c) for (which,label),c in bins.items() if which==arm}
                   for arm in ("baseline","candidate")}, out, indent=2)
        out.write("\n")


if __name__ == "__main__":
    main()
