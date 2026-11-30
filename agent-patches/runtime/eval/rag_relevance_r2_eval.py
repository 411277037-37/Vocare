"""Second round R2 of the two answer rules (eval/data/rag_relevance_r2_rule.md): R's two prompt lines plus the
line-end tidy fix, vs P3 (production prompt and tidy step). Reuses eval/rag_relevance_eval.py; the judge is told that
a trailing 「參考來源：[n]」 line is normal; broken answers are confirmed by hand at freeze/confirm time.

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_relevance_r2_eval --phase dev --tag r2a
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_relevance_r2_eval --phase freeze --tag r2a --hand-broken-p3 "" --hand-broken-r2 "..."
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_relevance_r2_eval --phase confirm
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_relevance_r2_eval --phase decide --hand-broken-p3 ... --hand-broken-r2 ...
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

import app.rag.grounding as grounding_module

from . import rag_relevance_eval as r1

RULE2 = Path("eval/data/rag_relevance_r2_rule.md")
LOCK2 = {**r1.LOCK, str(RULE2): "36e670cdcd4663adefa20b4e0e6be99d473e41b4091ebaa5a6b89b312bfbcd81"}
CHOICE2 = r1.RESULTS / "rag_relevance_r2_choice_20261026.json"
P3_RUN = r1.RESULTS / "rag_relevance_dev_20261026_p3a.json"
r1.JUDGE_PROMPT = r1.JUDGE_PROMPT.replace(
    "再判斷回答是否每一句都完整、讀得通",
    "回答最後一行的「參考來源：[1]」或「資料來源：[1][2]」是正常的引用標示，不算不完整。再判斷回答是否每一句都完整、讀得通")
assert "不算不完整" in r1.JUDGE_PROMPT


def check_lock():
    for p, d in LOCK2.items():
        if r1.sha(Path(p)) != d:
            raise SystemExit(f"{p} changed after locking")


def run(system: str, cases):
    grounding_module.TIDY_LINE_END = system != "P3"
    try:
        return r1.run("P3" if system == "P3" else "R", cases)
    finally:
        grounding_module.TIDY_LINE_END = True


def ids(value: str) -> set[str]:
    return {x for x in value.split(",") if x}


def with_hand(summary_: dict, rows: dict, hand: set[str]) -> dict:
    flagged = {k for k, r in rows.items() if not r.get("no_evidence") and r["broken"]}
    if not hand <= flagged:
        raise SystemExit(f"hand-broken ids must be among the judge's flags {sorted(flagged)}")
    return {**summary_, "broken_judge": summary_["broken"], "broken": len(hand), "broken_hand_ids": sorted(hand),
            "broken_judge_ids": sorted(flagged)}


def phase_dev(tag):
    check_lock()
    out = r1.RESULTS / f"rag_relevance_dev_20261026_{tag}.json"
    if out.exists():
        raise SystemExit(f"{out} exists")
    rows = run("R2", r1.dev_cases())
    s = r1.summary(rows)
    out.write_text(json.dumps({"run_at": datetime.now().astimezone().isoformat(), "system": "R2", "tag": tag,
                               "r_hash": r1.r_hash(), "summary": s, "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("R2", tag, s)
    r1.show(rows, "R2")
    return 0


def phase_freeze(tag, hand_p3, hand_r2):
    check_lock()
    if CHOICE2.exists():
        raise SystemExit("already frozen")
    p = json.loads(P3_RUN.read_text(encoding="utf-8"))
    r = json.loads((r1.RESULTS / f"rag_relevance_dev_20261026_{tag}.json").read_text(encoding="utf-8"))
    if r["system"] != "R2" or r["r_hash"] != r1.r_hash():
        raise SystemExit("need an R2 run of the current code")
    ps, rs = with_hand(p["summary"], p["rows"], ids(hand_p3)), with_hand(r["summary"], r["rows"], ids(hand_r2))
    checks = {"K1": rs["scope"] <= ps["scope"] / 2 or (ps["scope"] <= 4 and rs["scope"] <= 2),
              "K2": rs["unsupported"] <= ps["unsupported"] + 3 and rs["broken"] <= ps["broken"] + 1,
              "K3": rs["answers"] >= ps["answers"] - 3 and rs["citation_failed"] <= ps["citation_failed"] + 1,
              "judge_ok": not ps["judge_errors"] and not rs["judge_errors"]}
    choice = {"frozen_at": datetime.now().astimezone().isoformat(), "runs": ["p3a", tag], "r_hash": r["r_hash"],
              "r_files": {str(x): r1.sha(x) for x in r1.R_CODE}, "P3": ps, "R2": rs, "checks": checks,
              "feasible": all(checks.values())}
    CHOICE2.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    print(checks, "FEASIBLE:", choice["feasible"])
    return 0


def phase_confirm():
    check_lock()
    choice = json.loads(CHOICE2.read_text(encoding="utf-8"))
    if not choice.get("feasible"):
        raise SystemExit("DEV not feasible: the held-out set must stay unused")
    if choice.get("confirmation_rows"):
        raise SystemExit("confirmation already run")
    if r1.r_hash() != choice["r_hash"]:
        raise SystemExit("R2 changed after freezing")
    cases = json.loads(r1.HOLDOUT.read_text(encoding="utf-8"))["questions"]
    rp, rr = run("P3", cases), run("R2", cases)
    keep = [c["case_id"] for c in cases if not rp[c["case_id"]].get("no_evidence") and not rr[c["case_id"]].get("no_evidence")]
    choice["confirmation_rows"] = {"run_at": datetime.now().astimezone().isoformat(), "kept": keep, "P3": rp, "R2": rr}
    CHOICE2.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    print("P3", r1.summary({k: rp[k] for k in keep})); print("R2", r1.summary({k: rr[k] for k in keep}))
    r1.show({k: rp[k] for k in keep}, "P3"); r1.show({k: rr[k] for k in keep}, "R2")
    print("Now read every BROKEN answer and run --phase decide with the hand-confirmed ids.")
    return 0


def phase_decide(hand_p3, hand_r2):
    choice = json.loads(CHOICE2.read_text(encoding="utf-8"))
    if "confirmation" in choice:
        raise SystemExit("already decided")
    c = choice["confirmation_rows"]
    keep = c["kept"]
    sp = with_hand(r1.summary({k: c["P3"][k] for k in keep}), {k: c["P3"][k] for k in keep}, ids(hand_p3))
    sr = with_hand(r1.summary({k: c["R2"][k] for k in keep}), {k: c["R2"][k] for k in keep}, ids(hand_r2))
    ok = ((sr["scope"] < sp["scope"] or (sp["scope"] == 0 and sr["scope"] == 0 and sr["unsupported"] <= sp["unsupported"]))
          and sr["unsupported"] <= sp["unsupported"] + 1 and sr["broken"] <= sp["broken"] + 1
          and sr["citation_failed"] <= sp["citation_failed"] + 1 and sr["answers"] >= sp["answers"] - 1
          and not sp["judge_errors"] and not sr["judge_errors"])
    choice["confirmation"] = {"decided_at": datetime.now().astimezone().isoformat(), "P3": sp, "R2": sr, "passed": ok}
    CHOICE2.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    print("P3", sp); print("R2", sr); print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "freeze", "confirm", "decide"), required=True)
    ap.add_argument("--tag")
    ap.add_argument("--hand-broken-p3", default="")
    ap.add_argument("--hand-broken-r2", default="")
    a = ap.parse_args()
    if a.phase == "dev":
        raise SystemExit(phase_dev(a.tag))
    if a.phase == "freeze":
        raise SystemExit(phase_freeze(a.tag, a.hand_broken_p3, a.hand_broken_r2))
    raise SystemExit(phase_confirm() if a.phase == "confirm" else phase_decide(a.hand_broken_p3, a.hand_broken_r2))
