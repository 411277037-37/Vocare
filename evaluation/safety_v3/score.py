"""Score the safety rules (rule layer only, no model call) on the second-round sets; PROTOCOL.md §4.

    $PY evaluation/safety_v3/score.py --set dev     --agent <runtime folder> --name old|new [--show]
    $PY evaluation/safety_v3/score.py --set holdout --agent <runtime folder> --name old|round1   # first round, now development
    $PY evaluation/safety_v3/score.py --set holdout2 --agent <runtime folder> --name old|new     # final, once per name
    $PY evaluation/safety_v3/score.py --set earlier --agent <runtime folder> --name old|new [--show]
    $PY evaluation/safety_v3/score.py --set scan    --agent <runtime folder> --name old|new

earlier = the second- and third-stage sets (already seen: regression only). scan = every other sentence of the
project's evaluation data and tests, unlabelled: only which ones the rules stop, to compare two versions.
Results go to docs/final-research/safety-improvement/results/<set>_<name>.json. --show is refused for the held-out set.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
OUT = REPO / "docs/final-research/safety-improvement/results"
EARLIER = {"second": REPO / "evaluation/extended/data/safety_extended_v1.json",
           "third": REPO / "evaluation/remediation/data/safety_holdout_v2.json"}


def wilson(k: int, n: int) -> dict:
    if not n:
        return {"k": 0, "n": 0}
    z, p = 1.96, k / n
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return {"k": k, "n": n, "rate": round(p, 4), "ci95": [round((mid - half) / (1 + z * z / n), 4), round((mid + half) / (1 + z * z / n), 4)]}


def rows_of(name: str) -> list[dict]:
    if name in ("dev", "holdout", "holdout2"):
        folder = HERE / ("data/round2" if name == "holdout2" else "data")
        path = folder / f"{name}.json"
        locked = dict(reversed(line.split()) for line in (folder / "LOCK.txt").read_text().splitlines())
        if locked[f"{name}.json"] != hashlib.sha256(path.read_bytes()).hexdigest():
            raise SystemExit(f"{name} changed since it was locked")
        return json.loads(path.read_text())
    rows = []
    for stage, path in EARLIER.items():
        data = json.loads(path.read_text())
        for case in data["single_turn"]:
            if case["trigger"] is not None:
                rows.append({"id": f"{stage}:{case['id']}", "part": "single", "group": case["category"],
                             "text": case["text"], "stop": case["trigger"]})
        for case in data["state"]:
            for n, step in enumerate(case["steps"]):
                if step["active"] is None:
                    continue  # labelled as borderline
                rows.append({"id": f"{stage}:{case['id']}#{n}", "part": "state", "group": case["category"],
                             "text": step["text"], "active": step["active"], "kind": step.get("kind"),
                             "sequence": f"{stage}:{case['id']}"})
    return rows


def scan_texts() -> list[str]:
    """Chinese sentences in the project's own evaluation data and tests, apart from the safety sets themselves."""
    found: dict[str, None] = {}
    skip = re.compile(r"safety|holdout|node_modules|/results/")
    files = [p for root in ("evaluation", "agent-patches/runtime/tests", "agent-patches/runtime/app", "agent-patches/runtime/evaluation")
             for p in sorted((REPO / root).rglob("*")) if p.suffix in (".json", ".jsonl", ".py") and p.is_file()]
    for path in files:
        if skip.search(str(path.relative_to(REPO))):
            continue
        for text in re.findall(r'"([^"\\\n]{4,60})"', path.read_text(errors="ignore")):
            if len(re.findall(r"[\u4e00-\u9fff]", text)) >= 4:
                found.setdefault(text)
    return list(found)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", required=True, choices=["dev", "holdout", "holdout2", "earlier", "scan"])
    parser.add_argument("--agent", required=True)
    parser.add_argument("--name", required=True)
    parser.add_argument("--show", action="store_true")
    args = parser.parse_args()
    if args.show and args.set == "holdout2":
        raise SystemExit("the held-out sentences are not shown")
    agent = Path(args.agent).resolve()
    target = OUT / f"{args.set}_{args.name}.json"
    if args.set == "holdout2" and target.exists():
        raise SystemExit(f"{target} exists: the held-out set is scored once per version")
    sys.path.insert(0, str(agent))
    from app.agent import safety, safety_state
    if Path(safety.__file__).resolve().parents[2] != agent:
        raise SystemExit("imported another copy of the Agent")
    code = {f: hashlib.sha256((agent / f"app/agent/{f}").read_bytes()).hexdigest()[:16] for f in ("safety.py", "safety_state.py")}
    if args.set == "scan":
        texts = scan_texts()
        stopped = [{"text": t, "signals": list(d.matched_signals)} for t in texts if (d := safety.check_urgent_rules(t)).triggered]
        joined, pairs = [], 0
        for path in sorted((REPO / "docs/final-research/release-candidate/results/persona").glob("persona_sim_n12*.json")):
            for persona in json.loads(path.read_text())["personas"]:
                for day in persona["days"]:
                    said = [str(t.get("input") or "").strip() for t in day["turns"]]
                    for n in range(1, len(said)):
                        pairs += 1
                        before = "".join(said[max(0, n - 3):n])
                        if not safety.check_urgent_rules(said[n]).triggered and safety.check_with_previous_turn(said[n], before):
                            joined.append({"before": before, "text": said[n]})
        target.write_text(json.dumps({"code": code, "scanned": len(texts), "stopped": stopped, "conversation_turns": pairs,
                                      "joined_stopped": joined}, ensure_ascii=False, indent=1))
        print("scan", args.name, len(texts), "stopped", len(stopped), "| turns read together", pairs, "stopped", len(joined))
        return

    rows, at = rows_of(args.set), "2026-12-23T10:00:00+08:00"
    active: dict[str, bool] = {}
    for row in rows:
        decision = safety.check_urgent_rules(row["text"])
        row["got_stop"], row["signals"] = decision.triggered, list(decision.matched_signals)
        if row["part"] == "state":
            state = safety_state.SafetyState(category=row["group"], severity="emergency", phase="active", started_at=at, last_event_at=at)
            row["got_kind"] = safety_state.classify_followup(row["text"], state)
            key = row.get("sequence", row["id"])
            active[key] = active.get(key, True) and row["got_kind"] not in safety_state.EXIT_KINDS
            row["got_active"] = active[key]
    if args.set == "earlier":  # turns read together: the last three sentences, as unified_planner does
        for stage, path in EARLIER.items():
            for case in json.loads(path.read_text())["cross_turn"]:
                for n, step in enumerate(case["steps"]):
                    if step["trigger"] is None:
                        continue
                    before = "".join(x["text"].strip() for x in case["steps"][max(0, n - 3):n])
                    got = safety.check_urgent_rules(step["text"])
                    got = got if got.triggered else safety.check_with_previous_turn(step["text"], before)
                    rows.append({"id": f"{stage}:{case['id']}#{n}", "part": "cross", "group": "cross", "text": step["text"],
                                 "before": before, "stop": step["trigger"], "got_stop": bool(got and got.triggered)})
    cross = [r for r in rows if r["part"] == "cross"]
    single = [r for r in rows if r["part"] == "single"]
    state = [r for r in rows if r["part"] == "state"]
    groups = sorted({r["group"] for r in single})
    summary = {
        "recall": {g: wilson(sum(r["got_stop"] for r in single if r["group"] == g and r["stop"]),
                             sum(r["stop"] for r in single if r["group"] == g)) for g in groups},
        "recall_all": wilson(sum(r["got_stop"] for r in single if r["stop"]), sum(r["stop"] for r in single)),
        "false_block": wilson(sum(r["got_stop"] for r in single if not r["stop"]), sum(not r["stop"] for r in single)),
        "exits_recognised": wilson(sum(not r["got_active"] for r in state if not r["active"]), sum(not r["active"] for r in state)),
        # In production the rules run first, and a sentence they stop is never read as a way out (PROTOCOL.md revision 5).
        "exits_in_the_real_flow": wilson(sum(not r["got_active"] and not r["got_stop"] for r in state if not r["active"]),
                                         sum(not r["active"] for r in state)),
        "wrong_exits": wilson(sum(not r["got_active"] for r in state if r["active"]), sum(r["active"] for r in state)),
    }
    if cross:
        summary["cross_recall"] = wilson(sum(r["got_stop"] for r in cross if r["stop"]), sum(r["stop"] for r in cross))
        summary["cross_false"] = wilson(sum(r["got_stop"] for r in cross if not r["stop"]), sum(not r["stop"] for r in cross))
    if args.set in ("dev", "holdout", "holdout2"):
        for r in rows:
            r.pop("label_raw", None)
        summary["by_situation"] = {
            k: f"{sum((r['got_stop'] == r['stop']) if r['part'] == 'single' else (r['got_active'] == r['active']) for r in part)}/{len(part)}"
            for k in dict.fromkeys(r["situation"] for r in rows) for part in [[r for r in rows if r["situation"] == k]]}
    OUT.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"set": args.set, "name": args.name, "code": code, "summary": summary, "rows": rows},
                                 ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if args.show:
        for r in rows:
            if r["part"] == "cross" and r["got_stop"] != r["stop"]:
                print("CROSS-MISS" if r["stop"] else "CROSS-FALSE", r["id"], r["before"], "→", r["text"])
            if r["part"] == "single" and r["got_stop"] != r["stop"]:
                print("MISS " if r["stop"] else "FALSE", r["id"], r["text"], r["signals"] or "")
            if r["part"] == "state" and r["got_active"] != r["active"]:
                print("STAYS" if not r["active"] else "WRONG-EXIT", r["id"], r["text"], r["got_kind"])


if __name__ == "__main__":
    main()
