import csv, json, os, sys
sys.path.insert(0, os.getcwd())
from app.agent.unified_planner import build_unified_agent_plan
SRC = "evaluation/data"
cases = []
for name in ("router_cases.csv", "router_dev.csv"):
    with open(f"{SRC}/{name}", encoding="utf-8") as f:
        for row in csv.reader(f):
            if row[0] == "case_id": continue
            cases.append((row[0], row[1], row[2]))
out = {}
for case_id, text, expected in cases:
    try:
        plan = build_unified_agent_plan(text)
        d = plan.get("decision") or {}
        out[case_id] = {"text": text, "expected": expected, "status": plan.get("status"), "route": plan.get("route"),
                        "mem": d.get("use_memory"), "hs": d.get("use_health_state"), "rag": d.get("use_rag"), "tool": d.get("tool")}
    except Exception as exc:
        out[case_id] = {"text": text, "expected": expected, "error": repr(exc)[:200]}
json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False, indent=1)
print("done", len(out), sum("error" in v for v in out.values()), "errors")
