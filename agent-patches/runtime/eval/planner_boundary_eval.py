"""Development check of two planner boundaries with the production planner (live Groq, no tools run).

    python -m eval.planner_boundary_eval --tag before --part check

Each case is planned several times because the same request does not always get the same plan.
"""
from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from pathlib import Path

from app.agent.safety import SafetyCheckError, check_urgent_rules
from app.agent.unified_planner import _create_client, build_unified_agent_plan
from app.llm.provider import ConversationHistory
from eval.final_validation_common import sha256_file, write_json

CASES = Path("eval/data/planner_boundary_cases_20261111.json")
# Written after the baseline of CASES was seen and before any wording was tried; run once.
CONFIRM = Path("eval/data/planner_boundary_confirm_20261111.json")
OUTPUT = Path("eval/results/planner_boundary_20261111")
# Everyday chat and how-to questions are also planned after health and reminder turns.
BOTH_CONTEXTS = ("daily_plan_chat", "health_how_to")


def history(pairs: list[list[str]]) -> ConversationHistory:
    result = ConversationHistory(system_prompt="planner boundary eval")
    for user, assistant in pairs:
        result.add_user(user)
        result.add_assistant(assistant)
    return result


def expand(payload: dict, part: str) -> list[dict]:
    if part == "observed":
        return [{**case, "group": "observed", "context": context}
                for case in payload["observed"] for context in case["contexts"]]
    rows = []
    for group, cases in payload["check"].items():
        contexts = ("none", "after_health_and_reminders") if group in BOTH_CONTEXTS else ("none",)
        rows.extend({**case, "group": group, "context": context} for case in cases for context in contexts)
    return rows


def outcome(text: str, client, context: ConversationHistory) -> str:
    try:
        plan = build_unified_agent_plan(text, client=client, conversation_history=context)
    except SafetyCheckError as exc:
        return "error:" + str(exc)[:60]
    if plan["status"] == "blocked_by_safety":
        return "urgent:" + plan["safety"]["source"]
    return plan["route"]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--part", choices=("observed", "check", "confirm"), required=True)
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    cases = CONFIRM if args.part == "confirm" else CASES
    payload = json.loads(cases.read_text(encoding="utf-8"))
    if payload.get("status") != "DEVELOPMENT_ONLY":
        raise ValueError("Only explicitly labelled development data is accepted")
    client = _create_client()
    rows, groups = [], {}
    for case in expand(payload, args.part):
        rule_hit = check_urgent_rules(case["text"]).triggered
        if rule_hit != bool(case.get("rule_expected")):
            raise ValueError(f"{case['id']}: the local urgent rules {'hit' if rule_hit else 'missed'} this sentence")
        context = history(payload["contexts"][case["context"]])
        outcomes = Counter()
        for _ in range(args.repeats):
            outcomes[outcome(case["text"], client, context)] += 1
            time.sleep(0.2)
        expected = "urgent" if case["urgent"] else case["route"]
        correct = sum(count for name, count in outcomes.items() if name.split(":")[0] == expected)
        row = {**case, "expected": expected, "outcomes": dict(outcomes), "correct": correct, "runs": args.repeats}
        rows.append(row)
        key = f"{case['group']}/{case['context']}"
        groups.setdefault(key, {"correct": 0, "runs": 0, "cases_always_correct": 0, "cases": 0})
        groups[key]["correct"] += correct
        groups[key]["runs"] += args.repeats
        groups[key]["cases"] += 1
        groups[key]["cases_always_correct"] += correct == args.repeats
        print(json.dumps({"id": case["id"], "context": case["context"], "expected": expected,
                          "outcomes": dict(outcomes)}, ensure_ascii=False), flush=True)
    result = {"status": "DEVELOPMENT_ONLY", "tag": args.tag, "part": args.part, "repeats": args.repeats,
              "cases_sha256": sha256_file(cases), "prompts_sha256": sha256_file(Path("app/agent/prompts.py")),
              "planner_sha256": sha256_file(Path("app/agent/unified_planner.py")), "groups": groups, "rows": rows}
    OUTPUT.mkdir(parents=True, exist_ok=True)
    write_json(OUTPUT / f"{args.part}_{args.tag}.json", result)
    print(json.dumps(groups, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
