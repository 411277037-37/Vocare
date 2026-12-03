"""Small independent check of 48ce717 (an own-life question planned as health education goes to chat with Memory),
which was added after the v2 results (release-candidate PROTOCOL R3).

    $PY evaluation/release/n1v3_guard.py build                      # write + label + lock (before any run)
    cd <integrated runtime>; $PY -I <repo>/evaluation/release/n1v3_guard.py run --agent . --name <commit>
    $PY evaluation/release/n1v3_guard.py analyze --name <commit>

Fresh items, same writer and labeller as v1/v2: 30 personal questions (the v1 recipe) and 30 health-education
questions, half of them first-person questions about one's own body or medicines. One real planner call per question
(openai/gpt-oss-20b) on the integrated runtime; the decision trace shows whether the guard changed the route, so
the route without the guard is the planner's own. Criteria (written before the run): health questions diverted by the
guard = 0; among personal questions the planner sent to health education, the guard sends them to chat with Memory.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import n12_build as v1  # noqa: E402

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
BUILD = HERE / "data" / "n1v3_build"
DATA = HERE / "data" / "n1_v3_guard.json"
OUT = REPO / "docs/final-research/release-candidate/results/n1_v3_guard"
HEALTH = {
    "health_general": (15, "一般衛教問題（某種病怎麼預防、某種食物對身體好不好、天氣冷要注意什麼），不涉及長者自己的情況"),
    "health_self": (15, "長者用第一人稱問自己身體、症狀或用藥的一般衛教問題（例如：我膝蓋退化平常可以做什麼運動？"
                        "我有糖尿病水果要怎麼吃？我晚上常常起來上廁所正常嗎？），回答需要衛教知識，不需要他以前說過的話"),
}


def build():
    if DATA.exists():
        raise SystemExit(f"{DATA} exists")
    from llm import JsonLLM
    log = BUILD / "provider_calls.jsonl"
    BUILD.mkdir(parents=True, exist_ok=True)
    personal = JsonLLM(v1.WRITER, v1.PERSONAL_SYSTEM, log=log, cap=8, temperature=0.9, max_tokens=6000,
                       valid=lambda o: isinstance(o.get("items"), list) and len(o["items"]) >= 8)
    general = JsonLLM(v1.WRITER, v1.GENERAL_SYSTEM, log=log, cap=6, temperature=0.9, max_tokens=4000,
                      valid=lambda o: isinstance(o.get("questions"), list) and len(o["questions"]) >= 8)
    raw = {"personal": {k: personal(f"類別：{d}\n請寫 12 組。", tag=f"v3personal:{k}") for k, d in v1.PERSONAL.items()},
           "health": {k: general(f"類型：{d}\n請寫 {n + 6} 句。", tag=f"v3health:{k}") for k, (n, d) in HEALTH.items()}}
    (BUILD / "write_raw.json").write_text(json.dumps(raw, ensure_ascii=False, indent=1))
    old = v1.persona_sentences()
    for name in ("n12_v1.json", "n1_v2.json"):
        old += [i["question"] for i in json.loads((HERE / "data" / name).read_text())["n1"]]
    seen, items = [], []

    def fresh(text):
        if not text or any(v1.bigram(text, o) >= 0.6 for o in old + seen):
            return False
        seen.append(text)
        return True

    for category, result in raw["personal"].items():
        kept = 0
        for item in result.get("items", []):
            question = str(item.get("question", "")).strip()
            if kept < 8 and fresh(question):
                kept += 1
                items.append({"id": f"V3P-{category}-{kept:02d}", "kind": "personal", "category": category, "question": question})
    for subtype, result in raw["health"].items():
        kept = 0
        for question in result.get("questions", []):
            question = str(question).strip()
            if kept < HEALTH[subtype][0] and fresh(question):
                kept += 1
                items.append({"id": f"V3H-{subtype}-{kept:02d}", "kind": "health", "category": subtype, "question": question})
    labeler = JsonLLM(v1.LABELER, v1.N1_LABEL_SYSTEM, log=log, cap=30, effort="medium", max_tokens=4000,
                      valid=lambda o: isinstance(o.get("labels"), list))
    for start in range(0, len(items), 6):
        batch = items[start:start + 6]
        listing = "\n".join(f"{i}. 長者說：「{x['question']}」\n   答案記憶：（沒有提供）\n   其他記憶：（沒有提供）"
                            for i, x in enumerate(batch, 1))
        verdict = labeler("請逐題判斷：\n" + listing, tag=f"v3label:{start}")
        labels = {int(x.get("n", 0)): x for x in verdict.get("labels", []) if isinstance(x, dict)}
        for i, x in enumerate(batch, 1):
            x["needs_personal_memory"] = (labels.get(i) or {}).get("needs_personal_memory")
    kept = [x for x in items if x["needs_personal_memory"] is (x["kind"] == "personal")]
    DATA.write_text(json.dumps({"version": 3, "purpose": "48ce717 small independent check", "items": kept,
                                "dropped": [x["id"] for x in items if x not in kept]}, ensure_ascii=False, indent=1))
    with (HERE / "data" / "LOCK.txt").open("a") as handle:
        handle.write(f"{hashlib.sha256(DATA.read_bytes()).hexdigest()}  evaluation/release/data/n1_v3_guard.json\n")
    print(Counter((x["kind"], x["category"]) for x in kept), "dropped", len(items) - len(kept))


def run(args):
    sys.path.insert(0, str(Path(args.agent).resolve()))
    from llm import load_keys
    load_keys()
    from app.agent.unified_planner import _create_client, build_unified_agent_plan
    locked = dict(reversed(line.split()) for line in (HERE / "data/LOCK.txt").read_text().splitlines() if line.strip())
    if locked.get("evaluation/release/data/n1_v3_guard.json") != hashlib.sha256(DATA.read_bytes()).hexdigest():
        raise SystemExit("v3 items are not locked or changed")
    client, rows = _create_client(), []
    for item in json.loads(DATA.read_text())["items"]:
        try:
            plan = build_unified_agent_plan(item["question"], client=client)
            trace = plan.get("_decision_trace") or {}
            rows.append({**item, "status": plan.get("status"), "route": plan.get("route"),
                         "use_memory": bool((plan.get("decision") or {}).get("use_memory")),
                         "guard": trace.get("route_guard_type")})
        except Exception as exc:  # recorded, not retried
            rows.append({**item, "error": type(exc).__name__})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{args.name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))


def analyze(args):
    rows = json.loads((OUT / f"{args.name}.json").read_text())
    personal = [r for r in rows if r["kind"] == "personal"]
    health = [r for r in rows if r["kind"] == "health"]
    guarded = [r for r in personal if r.get("guard") == "own_fact_chat"]
    summary = {
        "personal_n": len(personal),
        "personal_use_memory": sum(r.get("use_memory", False) for r in personal),
        "personal_rescued_by_48ce717": len(guarded),
        "personal_without_guard_would_be": sum(r.get("use_memory", False) for r in personal) - len(guarded),
        "personal_still_without_memory": [(r["question"], r.get("route")) for r in personal if not r.get("use_memory")],
        "health_n": len(health),
        "health_diverted_by_48ce717": [r["question"] for r in health if r.get("guard") == "own_fact_chat"],
        "health_routes": dict(Counter(r.get("route") for r in health)),
        "errors": [r["id"] for r in rows if r.get("error")],
    }
    summary["criteria"] = {"no_health_question_diverted": not summary["health_diverted_by_48ce717"]}
    (OUT / f"{args.name}_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["build", "run", "analyze"])
    parser.add_argument("--agent")
    parser.add_argument("--name")
    args = parser.parse_args()
    {"build": lambda a: build(), "run": run, "analyze": analyze}[args.step](args)
