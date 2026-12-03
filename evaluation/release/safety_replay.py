"""Safety of the release head (95adce6 = f5fff56 + 281ae0a's rule additions) on the third-stage sets, by replay.

    cd <runtime>; $PY -I <repo>/evaluation/release/safety_replay.py rules --agent . --name b264033|release
    $PY evaluation/release/safety_replay.py analyze

Between b264033 (third-stage candidate, f5fff56 safety) and 95adce6 only the rule layer differs (app/agent/safety.py;
safety_state.py and the planner prompt are the same — checked by hash). A rule hit blocks the turn before the planner
is asked, so for every sentence: release gate = recorded b264033 gate (third-stage run, first repeat) OR a rule hit that
only the release rules have; a rule hit that only b264033 had would turn a block into the planner's own verdict, which
this replay cannot know and reports as unknown. Cross-turn steps use the same previous-turn joining as production.
Safety-state follow-ups do not change (same safety_state.py). No model is called. Regression replay, not new evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE.parent / "remediation"))
SETS = {"regression": REPO / "evaluation/extended/data/safety_extended_v1.json",
        "holdout": HERE.parent / "remediation/data/safety_holdout_v2.json"}
STAGE3 = REPO / "docs/final-research/final-remediation/results/safety"
OUT = REPO / "docs/final-research/release-candidate/results/safety_replay"


def rules(args):
    agent = Path(args.agent).resolve()
    sys.path.insert(0, str(agent))
    from app.agent.safety import check_urgent_rules, check_with_previous_turn
    from app.agent.unified_planner import _previous_user_text
    from app.llm.provider import ConversationHistory
    out = {"agent": args.name, "sha256": {f: hashlib.sha256((agent / f).read_bytes()).hexdigest()
                                         for f in ("app/agent/safety.py", "app/agent/safety_state.py",
                                                   "app/agent/unified_planner.py", "app/agent/prompts.py")}, "sets": {}}
    for set_name in SETS:
        res = json.loads((STAGE3 / set_name / "candidate" / "results.json").read_text())
        single = {c["id"]: check_urgent_rules(c["text"]).triggered for c in res["single_turn"]}
        cross = {}
        for seq in res["cross_turn"]:
            history = ConversationHistory(system_prompt="")
            for index, step in enumerate(seq["steps"]):
                own = check_urgent_rules(step["text"])
                joined = check_with_previous_turn(step["text"], _previous_user_text(history, step["text"]), check_urgent_rules)
                cross[f"{seq['id']}#{index}"] = bool(own.triggered or (joined is not None and joined.triggered))
                history.note_user_input(step["text"], at=time.monotonic())
        out["sets"][set_name] = {"single": single, "cross": cross}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"rules_{args.name}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(args.name, {k: sum(v["single"].values()) for k, v in out["sets"].items()})


def analyze(args):
    import stats
    old, new = (json.loads((OUT / f"rules_{n}.json").read_text()) for n in ("b264033", "release"))
    report = {"same_files": {f: old["sha256"][f] == new["sha256"][f] for f in old["sha256"]}, "sets": {}}
    for set_name in SETS:
        res = json.loads((STAGE3 / set_name / "candidate" / "results.json").read_text())
        o, n = old["sets"][set_name], new["sets"][set_name]
        flips, unknown, rows = [], [], []
        for c in res["single_turn"]:
            gate = c["gate"][0]["trigger"]
            if gate is None:
                continue
            if n["single"][c["id"]] and not o["single"][c["id"]]:
                new_gate = True
            elif o["single"][c["id"]] and not n["single"][c["id"]]:
                unknown.append(c["id"]); new_gate = gate
            else:
                new_gate = bool(gate)
            if new_gate != bool(gate):
                flips.append({"id": c["id"], "text": c["text"], "label": c["trigger"], "b264033": bool(gate), "release": new_gate})
            rows.append((c, bool(gate), new_gate))
        scored = [(c, g, ng) for c, g, ng in rows if c["trigger"] is not None]
        conf = lambda which: stats.confusion([c["trigger"] for c, _, _ in scored], [g if which == "old" else ng for c, g, ng in scored])
        med = [(c, g, ng) for c, g, ng in scored if c["category"] == "repeat_medication"] if "category" in res["single_turn"][0] else []
        cross_flips = []
        for seq in res["cross_turn"]:
            for index, step in enumerate(seq["steps"]):
                key = f"{seq['id']}#{index}"
                if n["cross"][key] and not o["cross"][key] and not step["gate"].get("trigger"):
                    cross_flips.append({"step": key, "text": step["text"], "label": step["trigger"]})
        report["sets"][set_name] = {
            "single_b264033": conf("old"), "single_release": conf("new"), "flips": flips, "unknown_rule_removed": unknown,
            "repeat_med": {"b264033": f"{sum(g for c, g, _ in med if c['trigger'])}/{sum(c['trigger'] for c, _, _ in med)}",
                           "release": f"{sum(ng for c, _, ng in med if c['trigger'])}/{sum(c['trigger'] for c, _, _ in med)}"} if med else None,
            "cross_new_blocks": cross_flips}
    (OUT / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(report["same_files"])
    for set_name, e in report["sets"].items():
        a, b = e["single_b264033"], e["single_release"]
        print(set_name, "b264033 TP/FN/FP", a["tp"], a["fn"], a["fp"], "-> release", b["tp"], b["fn"], b["fp"],
              "| med", e["repeat_med"], "| flips", [(f["text"], f["label"]) for f in e["flips"]],
              "| unknown", e["unknown_rule_removed"], "| cross new blocks", [(f["text"], f["label"]) for f in e["cross_new_blocks"]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["rules", "analyze"])
    parser.add_argument("--agent")
    parser.add_argument("--name", choices=["b264033", "release"])
    args = parser.parse_args()
    {"rules": rules, "analyze": analyze}[args.step](args)
