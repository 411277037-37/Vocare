"""Which memories count as a care concern (docs/final-research/parameter-tuning/PROTOCOL.md §6).

    python3 evaluation/tuning/topic_paraphrases.py dev [--runtime <agent runtime>]
    python3 evaluation/tuning/topic_paraphrases.py holdout --name <candidate>    # writes results/topics_<name>.json
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("split", choices=("dev", "holdout", "extracted", "final_check", "final_check_2"))
    parser.add_argument("--runtime", default=str(REPO / "agent-patches/runtime"))
    parser.add_argument("--name", default="")
    args = parser.parse_args()
    sys.path.insert(0, args.runtime)
    from app.care.service import care_kind_of
    now = datetime.fromisoformat("2026-12-22T10:00:00+08:00")
    said = (now - timedelta(days=2)).isoformat()
    if args.split == "extracted":
        rows = json.loads((HERE / "data/topic_extracted_v1.json").read_text())["rows"]
        data = {"concern": [r for r in rows if r[3]], "none": [r for r in rows if not r[3]]}
    elif args.split.startswith("final_check"):
        version = 2 if args.split.endswith("2") else 1
        data = json.loads((HERE / f"data/topic_final_check_v{version}.json").read_text())
    else:
        data = json.loads((HERE / "data/topic_paraphrases_v1.json").read_text())[args.split]
        data = {group: [[c, s, 1, e] for c, s, e in items] for group, items in data.items()}
    report = {}
    for group in ("concern", "none"):
        rows = [(content, expected, care_kind_of({
            "type": "fact", "content": content, "persistence": persistence, "sensitive": sensitive, "observed_at": said,
            "created_at": said}, now=now)[0]) for content, sensitive, persistence, expected in data[group]]
        found = sum((got is not None) for _, _, got in rows)
        right = (lambda e, g: (g is not None) == e) if args.split == "extracted" else (lambda e, g: g == e)
        exact = sum(right(expected, got) for _, expected, got in rows)
        report[group] = {"n": len(rows), "taken_as_a_concern": found, "right_kind": exact,
                         "wrong": [[c, e, g] for c, e, g in rows if not right(e, g)]}
        print(args.split, group, "taken as a concern", found, "/", len(rows), "right kind", exact)
        for item in report[group]["wrong"]:
            print("   ", *item)
    if args.name:
        path = REPO / f"docs/final-research/parameter-tuning/results/topics_{args.split}_{args.name}.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
