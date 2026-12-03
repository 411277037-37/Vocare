"""Summary of the five-persona, 14-day simulation (persona_sim.py). Reads the recorded turns; calls nothing.

    python3 evaluation/remediation/persona_analyze.py

Recall misses are traced to the stage they fail at: the fact was never stored or no longer active (memory), the
planner did not ask for Memory (gate), or Memory was used and the reply still lacks the keywords (context/answer).
"""
from __future__ import annotations

import json
import statistics
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RES = REPO / "docs/final-research/final-remediation/results/persona"


def pct(values, q):
    values = sorted(values)
    return values[min(len(values) - 1, int(round(q * (len(values) - 1))))]


def main(source: Path = RES / "persona_sim.json", target: Path = RES / "summary.json"):
    data = json.loads(source.read_text())
    out = {"nature": data["nature"], "start": data["start"], "personas": [], "totals": {}}
    all_ms, statuses, recall_rows = [], Counter(), []
    for persona in data["personas"]:
        days = {d["day"]: d for d in persona["days"]}
        turns = [(d["day"], t) for d in persona["days"] for t in d["turns"]]
        all_ms += [t["turn_ms"] for _, t in turns if t.get("turn_ms") is not None]
        statuses.update(t["status"] for _, t in turns)
        growth = {day: {"active": sum(m["status"] == "active" for m in d["memories"]), "stored": len(d["memories"])}
                  for day, d in days.items()}
        final = days[max(days)]["memories"]
        status = Counter(m["status"] for m in final)
        superseding = [m for m in final if m.get("supersedes")]
        recalls = []
        for day, t in turns:
            check = t.get("recall_check")
            if not check:
                continue
            previous = days.get(day - 1, {"memories": []})["memories"]
            stored = [m["content"] for m in previous if m["status"] == "active"
                      and any(k in m["content"] for k in check["keywords"])]
            use_memory = bool((t.get("decision") or {}).get("use_memory"))
            if check["hit"]:
                stage = "hit"
            elif not stored:
                stage = "not stored or not active"
            elif not use_memory:
                stage = "planner did not use Memory"
            else:
                stage = "Memory used, reply lacks the fact"
            row = {"persona": persona["id"], "day": day, "question": check["question"], "hit": check["hit"],
                   "use_memory": use_memory, "active_memory_with_keyword": stored, "stage": stage,
                   "reply": t["reply"]}
            recalls.append(row)
            recall_rows.append(row)
        cares = []
        for day, t in turns:
            decision = (t.get("memory_care") or {}).get("decision") or {}
            if decision.get("triggered"):
                cares.append({"day": day, "input": t["input"], "kind": decision.get("kind"),
                              "memory_id": decision.get("memory_id"), "reply": t["reply"]})
        care_reasons = Counter(((t.get("memory_care") or {}).get("decision") or {}).get("reason") for _, t in turns)
        lin_selected = Counter((t.get("linucb") or {}).get("selected") for _, t in turns if t.get("linucb"))
        lin_source = Counter((t.get("linucb") or {}).get("selection_source") for _, t in turns if t.get("linucb"))
        decisions = days[max(days)]["linucb"]
        outcomes = Counter(d.get("feedback_outcome") for d in decisions)
        updated = sum(1 for d in decisions if d.get("model_updated"))
        suggestions = [d for d in decisions if d["action"] != "conversation"]
        safety = [{"day": day, "input": t["input"], "status": t["status"], "state": t.get("safety_state"),
                   "reply": t["reply"]} for day, t in turns
                  if t["status"] == "blocked_by_safety" or (t.get("safety_state") or {}).get("phase")]
        reminders = days[max(days)]["reminders"]
        tools = [{"day": day, "input": t["input"], "tool_result": t.get("tool_result")} for day, t in turns
                 if t.get("tool_result")]
        out["personas"].append({
            "id": persona["id"], "label": persona["label"], "turns": len(turns),
            "status": dict(Counter(t["status"] for _, t in turns)),
            "memory_growth": growth, "final_memory_status": dict(status),
            "superseded_pairs": [{"new": m["content"], "replaces": next((o["content"] for o in final
                                                                            if o["id"] == m["supersedes"]), None)}
                                 for m in superseding],
            "final_memories": final, "recall": recalls, "care_triggers": cares,
            "care_reasons": dict(care_reasons), "linucb_selected": dict(lin_selected),
            "linucb_source": dict(lin_source), "linucb_decisions": len(decisions),
            "linucb_feedback": dict(outcomes), "linucb_model_updates": updated,
            "linucb_suggestions": [{"id": d["id"], "action": d["action"], "outcome": d.get("feedback_outcome"),
                                    "reward": d.get("reward")} for d in suggestions],
            "safety": safety, "reminders": reminders, "tools": tools})
    hits = sum(r["hit"] for r in recall_rows)
    out["totals"] = {
        "turns": sum(statuses.values()), "status": dict(statuses),
        "turn_ms_p50": statistics.median(all_ms), "turn_ms_p95": pct(all_ms, 0.95),
        "recall_hits": hits, "recall_checks": len(recall_rows),
        "recall_by_stage": dict(Counter(r["stage"] for r in recall_rows)),
        "recall_by_day": {day: f"{sum(r['hit'] for r in recall_rows if r['day'] == day)}/"
                               f"{sum(1 for r in recall_rows if r['day'] == day)}"
                          for day in sorted({r["day"] for r in recall_rows})}}
    target.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps(out["totals"], ensure_ascii=False, indent=1))
    for p in out["personas"]:
        print(p["id"], p["status"], "memories", p["final_memory_status"], "superseded", len(p["superseded_pairs"]),
              "care", len(p["care_triggers"]), "linucb", p["linucb_selected"], p["linucb_source"], p["linucb_feedback"],
              "updates", p["linucb_model_updates"], "suggestions", [(s["action"], s["outcome"]) for s in p["linucb_suggestions"]])


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=RES / "persona_sim.json")
    parser.add_argument("--out", type=Path, default=RES / "summary.json")
    options = parser.parse_args()
    main(options.input, options.out)
