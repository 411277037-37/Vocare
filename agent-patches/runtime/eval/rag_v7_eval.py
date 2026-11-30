"""Corpus v7: v6.1 plus nine pages on caregiving and common conditions vs production v6.1 (P).

Rule: eval/data/rag_v7_rule.md; held-out eval/data/rag_v7_holdout.json (both locked before any v7 document or
index existed, eval/results/rag_v7_lock_20261111.txt).

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v7_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v7_eval --phase confirm   # once, only if DEV passed
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

from app.rag.retriever import RAGRetriever
from app.rag.storage import RAGStore

from . import rag_v6_1_eval as v61
from . import rag_v6_eval as v6
from .rag_v2_fix_eval import V2, median, p95
from .rag_v2_rerank_eval import rejected, score_pos
from .rag_v3_cold_eval import run
from .rag_v4_headache_eval import summarize
from .rag_v5_elder_eval import elder_cases

RULE = Path("eval/data/rag_v7_rule.md")
HOLDOUT = Path("eval/data/rag_v7_holdout.json")
P_INDEX = v6.V6_INDEX
V7_INDEX = Path("data/rag/index/health_education_v7_c220.sqlite3")
THRESHOLD = -2.6
LOCK = {str(RULE): "51cec0e56847b311e481cdc4aae686d10d397471a87cc672c3b05b9caa1a4f2a",
        str(HOLDOUT): "6ba3f9780422933f7a9cb3d5486ebdae850d42f1bb76b58beebc3d6c519536d1",
        str(v6.ELDER_GOLD): "c7aea9e084c5ba3ab1d72dd7bcc870221cc0223a029985dccb3411a130ac4650",
        str(P_INDEX): "ca99ff2f8d3a37befff7b5f2d59ed1c4c47f34d3e57558f5d2312fc70cad094c"}
CHOICE = Path("eval/results/rag_v7_choice_20261111.json")
# Fixed in the rule by document content, before any v7 retrieval.
RELABEL_TO_ANSWERABLE = {"no09": ["736"], "ho08": ["957"], "neg_03": ["767"], "no06": ["767"], "ho06": ["767"],
                         "neg_10": ["999"], "ho07": ["999"], "neg_02": ["1014"], "ho10": ["1014"]}
ELDER_GOLD_EXPANSION = {"e56": ["433"]}
RELABELED = "v7_relabeled"


def check_lock():
    for p, d in LOCK.items():
        if hashlib.sha256(Path(p).read_bytes()).hexdigest() != d:
            raise SystemExit(f"{p} changed after locking")


def dev_sets():
    pos, ood, gold = v61.dev_sets()
    moved = []
    for name in ood:
        keep = []
        for c in ood[name]:
            if c["case_id"] in RELABEL_TO_ANSWERABLE:
                moved.append({**c, "gold_source_ids": RELABEL_TO_ANSWERABLE[c["case_id"]]})
            else:
                keep.append(c)
        ood[name] = keep
    if len(moved) != len(RELABEL_TO_ANSWERABLE):
        raise SystemExit("a relabelled question is missing from the DEV out-of-scope sets")
    pos[RELABELED] = moved
    for c in moved:
        gold[c["case_id"]] = c["gold_source_ids"]
    return pos, ood, gold


def elder_gold():
    gold = json.loads(v6.ELDER_GOLD.read_text(encoding="utf-8"))["gold"]
    for k, extra in ELDER_GOLD_EXPANSION.items():
        gold[k] = gold[k] + extra
    return gold


def earlier_total(summary, pos):
    """Top-1 / Top-3 / no-result over the 105 answerables that existed before this round."""
    groups = [name for name in pos if name != RELABELED]
    return {k: sum(summary[name][k] for name in groups) for k in ("top1", "top3", "no_result")}


def systems(e, rr):
    return {"P": v61.retriever(e, rr, P_INDEX, THRESHOLD), "V7": v61.retriever(e, rr, V7_INDEX, THRESHOLD)}


def phase_dev():
    check_lock()
    if CHOICE.exists():
        raise SystemExit("DEV result already recorded")
    pos, ood, gold = dev_sets()
    cases = [c for cs in pos.values() for c in cs] + [c for cs in ood.values() for c in cs]
    elder, egold = elder_cases(), elder_gold()
    e, rr = v61.models()
    _, a_times = run(RAGRetriever(RAGStore(V2), e), cases)
    a_med = median(a_times)
    out, res_by = {}, {}
    for name, ret in systems(e, rr).items():
        res, times = run(ret, cases)
        eres, _ = run(ret, elder)
        res_by[name] = res
        dev = summarize(res, pos, ood, gold)
        out[name] = {"dev": dev, "earlier": earlier_total(dev, pos), "elder": v6.elder_scores(eres, elder, egold),
                     "latency": {"median_ms": median(times), "p95_ms": p95(times)},
                     "ood_passing": [c["case_id"] for cs in ood.values() for c in cs if res[c["case_id"]]],
                     "relabeled_top_sources": {c["case_id"]: [r.chunk.source_id for r in res[c["case_id"]]][:3] for c in pos[RELABELED]}}
    P, V = out["P"], out["V7"]
    checks = {
        "D1": (V["earlier"]["top3"] >= P["earlier"]["top3"] and V["earlier"]["no_result"] <= P["earlier"]["no_result"]
               and V["earlier"]["top1"] >= P["earlier"]["top1"] - 1),
        "N1": V["dev"][RELABELED]["top3"] >= 7,
        "D2": V["dev"]["ood_rejected_total"] >= P["dev"]["ood_rejected_total"] - 3,
        "D3": V["latency"]["median_ms"] - a_med <= 150 and V["latency"]["p95_ms"] <= 300,
        "E1": V["elder"]["top3"] >= P["elder"]["top3"] and set(P["elder"]["hits"]) <= set(V["elder"]["hits"]),
        "E2": len(V["elder"]["no_gold_answered"]) <= len(P["elder"]["no_gold_answered"]) + 1,
    }
    changes = {k: (P["dev"][s]["ranks"][k], V["dev"][s]["ranks"][k]) for s in pos for k in P["dev"][s]["ranks"]
               if P["dev"][s]["ranks"][k] != V["dev"][s]["ranks"][k]}
    record = {"locked_at": datetime.now().astimezone().isoformat(), "a_median_ms": a_med, "threshold": THRESHOLD,
              "systems": out, "checks": checks, "feasible": all(checks.values()), "rank_changes": changes}
    CHOICE.write_text(json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, m in out.items():
        el = m["elder"]
        print(f"{name:3s} earlier 105: Top-1 {m['earlier']['top1']} Top-3 {m['earlier']['top3']} no-result {m['earlier']['no_result']} | "
              f"relabelled Top-3 {m['dev'][RELABELED]['top3']}/9 | OOD rejected {m['dev']['ood_rejected_total']}/{m['dev']['ood_n']} | "
              f"elder Top-3 {el['top3']}/{el['n']} no-gold answered {el['no_gold_answered']} | "
              f"median {m['latency']['median_ms']:.0f} P95 {m['latency']['p95_ms']:.0f}")
        print("    OOD passing:", m["ood_passing"])
    print("relabelled top sources (V7):", V["relabeled_top_sources"])
    print("rank changes (P, V7):", changes)
    print("elder lost:", sorted(set(P["elder"]["hits"]) - set(V["elder"]["hits"])), "| gained:", sorted(set(V["elder"]["hits"]) - set(P["elder"]["hits"])))
    print("checks:", checks, "FEASIBLE:", record["feasible"])
    return 0


def phase_confirm():
    check_lock()
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if not choice.get("feasible"):
        raise SystemExit("DEV not feasible: the held-out set must stay unused")
    if choice.get("confirmation"):
        raise SystemExit("confirmation already run")
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    new, reg, ood = hold["new_answerable"], hold["regression_answerable"], hold["unanswerable"]
    e, rr = v61.models()
    out = {}
    for name, ret in systems(e, rr).items():
        res, _ = run(ret, new + reg + ood)
        out[name] = {"new": score_pos(res, new), "regression": score_pos(res, reg), "ood_rejected": rejected(res, ood),
                     "ood_passing": [c["case_id"] for c in ood if res[c["case_id"]]],
                     "top_sources": {c["case_id"]: [r.chunk.source_id for r in res[c["case_id"]]][:3] for c in new + reg + ood}}
    P, V = out["P"], out["V7"]
    ok = (V["new"]["top3"] >= 9 and V["new"]["top3"] > P["new"]["top3"]
          and V["regression"]["top3"] >= P["regression"]["top3"] and V["regression"]["no_result"] <= P["regression"]["no_result"]
          and V["ood_rejected"] >= P["ood_rejected"] - 2)
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), **out, "passed": ok}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in out.items():
        print(f"{name}: new Top-3 {d['new']['top3']}/12 no-result {d['new']['no_result']} | regression Top-3 {d['regression']['top3']}/6 "
              f"no-result {d['regression']['no_result']} | unanswerable rejected {d['ood_rejected']}/10 passing {d['ood_passing']}")
        print("   ", d["top_sources"])
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
