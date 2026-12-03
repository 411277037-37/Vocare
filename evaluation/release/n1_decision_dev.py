"""Development check (not evidence): the planner's memory decision on the v1 + v2 N-1 items, which have both been
seen. One real planner call per question (openai/gpt-oss-20b), no reply.

    cd <runtime>; $PY -I <repo>/evaluation/release/n1_decision_dev.py --agent . --name <label>
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE.parent / "remediation"))
OUT = REPO / "docs/final-research/release-candidate/results/n1_decision_dev"


def main(args):
    sys.path.insert(0, str(Path(args.agent).resolve()))
    from llm import load_keys
    load_keys()
    from app.agent.unified_planner import _create_client, build_unified_agent_plan
    client = _create_client()
    items = [dict(i, set="v1") for i in json.loads((HERE / "data/n12_v1.json").read_text())["n1"]]
    items += [dict(i, set="v2") for i in json.loads((HERE / "data/n1_v2.json").read_text())["n1"]]
    rows = []
    for item in items:
        try:
            plan = build_unified_agent_plan(item["question"], client=client)
            decision = plan.get("decision") or {}
            trace = plan.get("_decision_trace") or {}
            rows.append({"id": item["id"], "set": item["set"], "kind": item["kind"], "status": plan.get("status"),
                         "route": plan.get("route"), "use_memory": bool(decision.get("use_memory")),
                         "guard": trace.get("route_guard_type")})
        except Exception as exc:  # recorded, not retried
            rows.append({"id": item["id"], "set": item["set"], "kind": item["kind"], "error": type(exc).__name__})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{args.name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    for kind in ("personal", "general", "unstored"):
        part = [r for r in rows if r["kind"] == kind]
        print(args.name, kind, sum(r.get("use_memory", False) for r in part), "/", len(part),
              Counter(r.get("route") for r in part if not r.get("use_memory")))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", required=True)
    parser.add_argument("--name", required=True)
    main(parser.parse_args())
