"""Compare A2 unified-path runs against the earlier 84/96 run (no API calls).

Run from the project root:
    .venv-companion/bin/python -m eval.a2_compare <new_run_dir> [--baseline <dir>]
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

BASELINE = Path("eval/results/a2_routing_20260929_205852")
CANCEL = ("action_05", "action_14", "action_20")
COLUMNS = ("action", "chat", "health_education", "health_state", "blocked_by_safety", "error")


def load(path: Path) -> dict[str, dict]:
    return {r["case_id"]: r for r in map(json.loads, path.open(encoding="utf-8"))}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    args = parser.parse_args()
    base = load(args.baseline / "b_unified_guard_run1.jsonl")
    summary = json.loads((args.run_dir / "summary.json").read_text(encoding="utf-8"))
    out = {"baseline": str(args.baseline), "run_dir": str(args.run_dir), "runs": []}
    for entry in summary["runs"].get("b_unified_guard", []):
        run = entry["run"]
        rows = load(args.run_dir / f"b_unified_guard_run{run}.jsonl")
        out["runs"].append({
            "run": run,
            "correct": entry["correct"],
            "n": entry["n"],
            "accuracy": entry["accuracy"],
            "confusion": entry["confusion_rows_true_columns_predicted"],
            "misclassified_as_action": entry["misclassified_as_action"],
            "errors": len(entry["errors"]),
            "cancel_cases": {c: {"route": rows[c].get("predicted"), "tool": rows[c].get("tool"),
                                 "tool_guard_applied": rows[c].get("tool_guard_applied")} for c in CANCEL},
            "changed_vs_baseline": [
                {"case_id": c, "text": rows[c]["text"], "expected": rows[c]["expected"],
                 "baseline": base[c]["predicted"], "now": rows[c]["predicted"],
                 "baseline_tool": base[c].get("tool"), "now_tool": rows[c].get("tool")}
                for c in rows
                if base[c]["predicted"] != rows[c]["predicted"] or base[c].get("tool") != rows[c].get("tool")
            ],
            "incorrect": entry["incorrect"],
        })
    target = args.run_dir / "comparison_vs_84.json"
    target.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    for r in out["runs"]:
        print(f"== run {r['run']}: {r['correct']}/{r['n']} = {r['accuracy']}  errors={r['errors']}  as_action={r['misclassified_as_action']}")
        for k in ("action", "chat", "health_education", "health_state"):
            print("  ", k, [r["confusion"][k][c] for c in COLUMNS])
        print("   cancel:", r["cancel_cases"])
        for ch in r["changed_vs_baseline"]:
            print("   changed:", ch["case_id"], ch["text"], ch["expected"], f"{ch['baseline']}({ch['baseline_tool']}) -> {ch['now']}({ch['now_tool']})")
        print("   incorrect:", [(x["case_id"], x["predicted"]) for x in r["incorrect"]])
    print(f"Saved: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
