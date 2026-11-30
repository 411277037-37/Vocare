"""Development check of the 'is this a health question?' second opinion (live Groq, production class).

    python -m eval.everyday_judge_eval --part check
    python -m eval.everyday_judge_eval --part confirm     # once, on the adopted prompt

Cases come from the planner-boundary files; still_urgent sentences never reach this judge and are skipped.
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path

from app.agent.unified_planner import _create_client
from app.rag.rewrite import HealthQuestionJudge
from eval.final_validation_common import sha256_file, write_json
from eval.planner_boundary_eval import CASES, CONFIRM, OUTPUT, history


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--part", choices=("check", "confirm"), required=True)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    cases = CONFIRM if args.part == "confirm" else CASES
    payload = json.loads(cases.read_text(encoding="utf-8"))
    judge = HealthQuestionJudge(_create_client())
    rows, groups = [], {}
    for group, items in payload["check"].items():
        if group == "still_urgent":
            continue
        expected = group != "daily_plan_chat"
        for case in items:
            for context in payload["contexts"]:
                turns = history(payload["contexts"][context]).turns
                answers = Counter()
                for _ in range(args.repeats):
                    answers[judge(case["text"], turns)] += 1
                    time.sleep(0.15)
                rows.append({"id": case["id"], "text": case["text"], "context": context, "expected_health": expected,
                             "health": answers[True], "not_health": answers[False]})
                key = f"{group}/{context}"
                groups.setdefault(key, {"correct": 0, "runs": 0})
                groups[key]["correct"] += answers[expected]
                groups[key]["runs"] += args.repeats
    result = {"status": "DEVELOPMENT_ONLY", "part": args.part, "repeats": args.repeats, "cases_sha256": sha256_file(cases),
              "rewrite_sha256": sha256_file(Path("app/rag/rewrite.py")), "groups": groups, "rows": rows}
    write_json(OUTPUT / f"judge_{args.part}.json", result)
    print(json.dumps(groups, ensure_ascii=False, indent=1))
    for row in rows:
        if (row["health"] if not row["expected_health"] else row["not_health"]):
            print("不一致:", json.dumps(row, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
