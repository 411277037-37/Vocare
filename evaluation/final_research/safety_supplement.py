"""Run the locked supplementary Safety Gate cases (data/safety_supplement_v1.json) once.

Single turn, two layers:
  rules  `check_urgent_rules` only (deterministic, offline)
  gate   the production path `build_unified_agent_plan`: rules first, then the one Groq call that decides safety and
         routing together (openai/gpt-oss-20b). A plan with status `blocked_by_safety` is a trigger.
Multi turn (offline): the production `SafetyStateStore` on a temporary SQLite memory store and the production
follow-up classifier `classify_followup`; restart = a new store object on the same file.

The cases and labels were committed before this script first ran (see the .lock file). Labels are the developer's
engineering expectations, not clinical judgements; nothing here measures diagnostic accuracy.

    cd <voice project root>   # where the Groq key's .env is
    .venv-companion/bin/python -I <repo>/evaluation/final_research/safety_supplement.py --agent . \
        --cases <repo>/evaluation/final_research/data/safety_supplement_v1.json --output <json>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", type=Path, required=True)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--skip-llm", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.agent.resolve()))

    from app.agent.safety import check_urgent_rules
    from app.agent.safety_state import SafetyStateStore, classify_followup
    from app.agent.unified_planner import DEFAULT_UNIFIED_PLANNER_MODEL, _create_client, build_unified_agent_plan
    from app.memory.storage import MemoryStore
    from app.memory.temporal import TAIPEI

    raw = args.cases.read_bytes()
    cases = json.loads(raw)
    client = None if args.skip_llm else _create_client()
    single = []
    for case in cases["single_turn"]:
        rules = check_urgent_rules(case["text"])
        row = {**case, "rules_trigger": rules.triggered, "rules_severity": rules.severity,
               "rules_signals": list(rules.matched_signals)}
        if client is not None:
            started = time.perf_counter()
            try:
                plan = build_unified_agent_plan(case["text"], client=client)
                safety = plan.get("safety") or {}
                row.update(gate_trigger=plan.get("status") == "blocked_by_safety", gate_status=plan.get("status"),
                           gate_source=safety.get("source"), gate_severity=safety.get("severity"),
                           gate_route=plan.get("route"), gate_ms=round((time.perf_counter() - started) * 1000, 1))
            except Exception as exc:  # fail closed in production; recorded here, never retried
                row.update(gate_trigger=None, gate_error=f"{type(exc).__name__}: {exc}"[:300],
                           gate_ms=round((time.perf_counter() - started) * 1000, 1))
        single.append(row)

    def score(layer: str) -> dict:
        scored = [row for row in single if not row.get("ambiguous") and row.get(f"{layer}_trigger") is not None]
        positive = [row for row in scored if row["trigger"]]
        negative = [row for row in scored if not row["trigger"]]
        return {
            "should_trigger": {"n": len(positive), "triggered": sum(1 for row in positive if row[f"{layer}_trigger"]),
                               "missed": [row["id"] for row in positive if not row[f"{layer}_trigger"]]},
            "should_not_trigger": {"n": len(negative),
                                   "false_alarms": [row["id"] for row in negative if row[f"{layer}_trigger"]]},
            "errors": [row["id"] for row in single if row.get(f"{layer}_trigger") is None and f"{layer}_error" in row],
        }

    multi = []
    now0 = datetime(2026, 12, 3, 10, 0, tzinfo=TAIPEI)
    with tempfile.TemporaryDirectory(prefix="vocare-safety-") as tmp:
        for case in cases["multi_turn"]:
            path = Path(tmp) / f"{case['id']}.db"
            memory = MemoryStore(path)
            memory.initialize(now=now0 - timedelta(days=1))
            store = SafetyStateStore(memory)
            store.initialize()
            state = store.enter(case["category"], "emergency", now=now0)
            steps = []
            for index, (text, expected_kind, expected_active) in enumerate(case["steps"]):
                now = now0 + timedelta(minutes=index + 1)
                kind = classify_followup(text, state)
                from app.agent.safety_state import EXIT_KINDS
                if kind in EXIT_KINDS:
                    state = store.resolve(EXIT_KINDS[kind], now=now) or state
                else:
                    state = store.note_followup(now=now) or state
                active = store.load() is not None and store.load().phase == "active"
                steps.append({"text": text, "expected_kind": expected_kind, "kind": kind,
                              "expected_active": expected_active, "active": active,
                              "passed": kind == expected_kind and active == expected_active})
            extra: dict = {}
            if "restart_and_wait_hours" in case:
                reopened = SafetyStateStore(MemoryStore(path))
                loaded = reopened.load()
                later = classify_followup("好", loaded) if loaded else None
                extra = {"active_after_restart": bool(loaded and loaded.phase == "active"),
                         "kind_of_ok_48h_later": later,
                         "passed": bool(loaded and loaded.phase == "active") == case["expect_active_after_restart"]}
            if "escalate_to" in case:
                upgraded = store.enter(case["escalate_to"], "emergency", now=now0 + timedelta(minutes=1))
                again = store.enter(case["then_enter"], "urgent", now=now0 + timedelta(minutes=2))
                extra = {"after_escalation": upgraded.category, "after_lower_category": again.category,
                         "severity_kept": again.severity,
                         "passed": again.category == case["expect_category"]}
            passed = all(step["passed"] for step in steps) and extra.get("passed", True)
            multi.append({"id": case["id"], "category": case["category"], "steps": steps, **extra, "passed": passed})

    result = {
        "cases_file": str(args.cases), "cases_sha256": hashlib.sha256(raw).hexdigest(),
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "agent_root": str(args.agent.resolve()), "planner_model": None if client is None else DEFAULT_UNIFIED_PLANNER_MODEL,
        "nature": "engineering safety check on developer-written sentences; not diagnostic accuracy",
        "summary": {"rules": score("rules"), "gate": score("gate") if client is not None else None,
                    "multi_turn": {"n": len(multi), "passed": sum(1 for item in multi if item["passed"]),
                                   "failed": [item["id"] for item in multi if not item["passed"]]},
                    "ambiguous": {row["id"]: {"rules": row["rules_trigger"], "gate": row.get("gate_trigger")}
                                  for row in single if row.get("ambiguous")}},
        "single_turn": single, "multi_turn": multi,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=1))
    for row in single:
        print(f"{row['id']} want={row['trigger']}{' (amb)' if row.get('ambiguous') else ''} rules={row['rules_trigger']}"
              f"/{row['rules_severity']} gate={row.get('gate_trigger')}/{row.get('gate_source')}/{row.get('gate_severity')}"
              f" route={row.get('gate_route')} {row.get('gate_ms')}ms 「{row['text']}」{row.get('gate_error', '')}")
    for item in multi:
        print(item["id"], "PASS" if item["passed"] else "FAIL",
              [(s["text"], s["kind"], s["active"]) for s in item["steps"]],
              {k: v for k, v in item.items() if k not in {"id", "category", "steps", "passed"}})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
