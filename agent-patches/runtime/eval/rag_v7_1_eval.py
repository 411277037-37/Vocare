"""Corpus v7.1: the v7 pages without 1010 vs production v6.1 (P).

Rule: eval/data/rag_v7_1_rule.md (locked, eval/results/rag_v7_1_lock_20261111.txt, written after v7's DEV result);
held-out eval/data/rag_v7_holdout.json (locked with v7, never run before this round).

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v7_1_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v7_1_eval --phase confirm   # once, only if DEV passed
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from . import rag_v6_1_eval as v61
from . import rag_v7_eval as v7
from .rag_v2_rerank_eval import rejected, score_pos
from .rag_v3_cold_eval import run

RULE = Path("eval/data/rag_v7_1_rule.md")
V71_INDEX = Path("data/rag/index/health_education_v7_1_c220.sqlite3")
CHOICE = Path("eval/results/rag_v7_1_choice_20261111.json")
# Their page (1010) is not in this candidate: a rejection is the correct result.
NOW_UNANSWERABLE = ("n07", "n08")

v7.LOCK = {**{k: v for k, v in v7.LOCK.items() if k != str(v7.RULE)},
           str(v7.RULE): "51cec0e56847b311e481cdc4aae686d10d397471a87cc672c3b05b9caa1a4f2a",
           str(RULE): "5925b6bbde071d939f04e58cfd5e42b9042bd823aec92b046ced592fb4ee3fb1"}
v7.V7_INDEX = V71_INDEX
v7.CHOICE = CHOICE


def phase_confirm():
    v7.check_lock()
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if not choice.get("feasible"):
        raise SystemExit("DEV not feasible: the held-out set must stay unused")
    if choice.get("confirmation"):
        raise SystemExit("confirmation already run")
    hold = json.loads(v7.HOLDOUT.read_text(encoding="utf-8"))
    new = [c for c in hold["new_answerable"] if c["case_id"] not in NOW_UNANSWERABLE]
    ood = hold["unanswerable"] + [c for c in hold["new_answerable"] if c["case_id"] in NOW_UNANSWERABLE]
    reg = hold["regression_answerable"]
    e, rr = v61.models()
    out = {}
    for name, ret in v7.systems(e, rr).items():
        res, _ = run(ret, new + reg + ood)
        out[name] = {"new": score_pos(res, new), "regression": score_pos(res, reg), "ood_rejected": rejected(res, ood),
                     "ood_passing": [c["case_id"] for c in ood if res[c["case_id"]]],
                     "top_sources": {c["case_id"]: [r.chunk.source_id for r in res[c["case_id"]]][:3] for c in new + reg + ood}}
    P, V = out["P"], out["V7"]
    ok = (V["new"]["top3"] >= 8 and V["new"]["top3"] > P["new"]["top3"]
          and V["regression"]["top3"] >= P["regression"]["top3"] and V["regression"]["no_result"] <= P["regression"]["no_result"]
          and V["ood_rejected"] >= P["ood_rejected"] - 2)
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), **out, "passed": ok}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in out.items():
        print(f"{'V7.1' if name == 'V7' else name}: new Top-3 {d['new']['top3']}/{len(new)} no-result {d['new']['no_result']} | "
              f"regression Top-3 {d['regression']['top3']}/6 no-result {d['regression']['no_result']} | "
              f"unanswerable rejected {d['ood_rejected']}/{len(ood)} passing {d['ood_passing']}")
        print("   ", d["top_sources"])
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(v7.phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
