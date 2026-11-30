"""Corpus v6.1: the v6 index with T_r re-selected on DEV (the elder set included) vs production v4.3 (P).

Rule: eval/data/rag_v6_1_rule.md (locked, eval/results/rag_v6_1_lock_20261025.txt); held-out
eval/data/rag_v6_holdout.json (locked with v6, never run before this round).

    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v6_1_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v6_1_eval --phase confirm   # once, only if DEV passed
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.reranker import CrossEncoderReranker
from app.rag.retriever import (
    PRODUCTION_RERANKER_DTYPE, PRODUCTION_RERANKER_MAX_LENGTH, RAGRetriever, build_health_rag_retriever,
)
from app.rag.storage import RAGStore

from . import rag_v6_eval as v6
from .rag_v2_fix_eval import V2, median, p95
from .rag_v2_rerank_eval import rejected, score_pos
from .rag_v3_cold_eval import run
from .rag_v4_headache_eval import summarize
from .rag_v5_elder_eval import elder_cases

RULE = Path("eval/data/rag_v6_1_rule.md")
LOCK = {str(RULE): "d62d2e877f0bbc7e5f732bd130919373f5a5c2649e6e0426f4c1c108c4965559",
        str(v6.HOLDOUT): "197346c8bf4b3ab2c8e059b5fc074966d1a4b5dc766a26ff9538283b94f9af3d",
        str(v6.ELDER_GOLD): "c7aea9e084c5ba3ab1d72dd7bcc870221cc0223a029985dccb3411a130ac4650",
        str(v6.V6_INDEX): "ca99ff2f8d3a37befff7b5f2d59ed1c4c47f34d3e57558f5d2312fc70cad094c",
        str(v6.P_INDEX): "5600c30d5ef43e7c1c38d63fbaa65f2f5e94ebc367b1a6d597739d55de52af41"}
THRESHOLDS = (-1.8, -2.0, -2.2, -2.4, -2.6, -2.8, -3.0)
P_THRESHOLD = -1.8
CHOICE = Path("eval/results/rag_v6_1_choice_20261025.json")
GOLD_CORRECTION = {"h04": ["919"]}  # found after the v6 run, fixed in this rule by content


def check_lock():
    for p, d in LOCK.items():
        if hashlib.sha256(Path(p).read_bytes()).hexdigest() != d:
            raise SystemExit(f"{p} changed after locking")


def dev_sets():
    pos, ood, gold = v6.dev_sets()
    for k, extra in GOLD_CORRECTION.items():
        gold[k] = gold[k] + extra
    return pos, ood, gold


def models():
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    rr = CrossEncoderReranker(device="mps", dtype=PRODUCTION_RERANKER_DTYPE, max_length=PRODUCTION_RERANKER_MAX_LENGTH)
    rr.load()
    return e, rr


def retriever(e, rr, index, threshold):
    return build_health_rag_retriever(RAGStore(index), e, use_reranker=True, reranker=rr, min_reranker_score=threshold)


def phase_dev():
    check_lock()
    if CHOICE.exists():
        raise SystemExit("DEV result already recorded")
    pos, ood, gold = dev_sets()
    cases = [c for cs in pos.values() for c in cs] + [c for cs in ood.values() for c in cs]
    elder = elder_cases()
    egold = json.loads(v6.ELDER_GOLD.read_text(encoding="utf-8"))["gold"]
    e, rr = models()
    _, a_times = run(RAGRetriever(RAGStore(V2), e), cases)
    a_med = median(a_times)
    systems = {"P": retriever(e, rr, v6.P_INDEX, P_THRESHOLD)}
    systems.update({f"V6@{t}": retriever(e, rr, v6.V6_INDEX, t) for t in THRESHOLDS})
    out = {}
    for name, ret in systems.items():
        res, times = run(ret, cases)
        eres, _ = run(ret, elder)
        out[name] = {"dev": summarize(res, pos, ood, gold), "elder": v6.elder_scores(eres, elder, egold),
                     "latency": {"median_ms": median(times), "p95_ms": p95(times)},
                     "ood_passing": [c["case_id"] for cs in ood.values() for c in cs if res[c["case_id"]]]}
    P = out["P"]
    pt, pe = P["dev"]["answerable_total"], P["elder"]
    admissible = {}
    for t in THRESHOLDS:
        m = out[f"V6@{t}"]
        vt, ve = m["dev"]["answerable_total"], m["elder"]
        admissible[t] = {
            "S1": vt["top1"] >= pt["top1"] and vt["top3"] >= pt["top3"] and vt["no_result"] <= pt["no_result"],
            "S2": m["dev"]["ood_rejected_total"] >= P["dev"]["ood_rejected_total"] - 2,
            "S3": len(ve["no_gold_answered"]) <= len(pe["no_gold_answered"]) + 1,
            "S4": m["latency"]["median_ms"] - a_med <= 150 and m["latency"]["p95_ms"] <= 300,
        }
    ok = [t for t in THRESHOLDS if all(admissible[t].values())]
    chosen = max(ok, key=lambda t: (out[f"V6@{t}"]["elder"]["top3"], t)) if ok else None
    feasible = False
    if chosen is not None:
        ce = out[f"V6@{chosen}"]["elder"]
        feasible = ce["top3"] >= pe["top3"] + 8 and set(pe["hits"]) <= set(ce["hits"])
    record = {"locked_at": datetime.now().astimezone().isoformat(), "a_median_ms": a_med, "systems": out,
              "admissible": {str(t): v for t, v in admissible.items()}, "chosen_threshold": chosen, "feasible": feasible}
    CHOICE.write_text(json.dumps(record, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, m in out.items():
        t, el = m["dev"]["answerable_total"], m["elder"]
        print(f"{name:9s} Top-1 {t['top1']} Top-3 {t['top3']}/{t['n']} no-result {t['no_result']} | OOD rejected "
              f"{m['dev']['ood_rejected_total']}/{m['dev']['ood_n']} | elder Top-3 {el['top3']}/{el['n']} no-gold answered "
              f"{len(el['no_gold_answered'])} | median {m['latency']['median_ms']:.0f} P95 {m['latency']['p95_ms']:.0f} | "
              f"OOD passing {m['ood_passing']}")
    print("admissible:", {t: all(v.values()) for t, v in admissible.items()})
    print("chosen:", chosen, "FEASIBLE:", feasible)
    if chosen is not None:
        ce = out[f"V6@{chosen}"]["elder"]
        print("elder newly answered vs P:", sorted(set(ce["hits"]) - set(pe["hits"])), "| lost:", sorted(set(pe["hits"]) - set(ce["hits"])),
              "| no-gold answered:", ce["no_gold_answered"])
    return 0


def phase_confirm():
    check_lock()
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if not choice.get("feasible"):
        raise SystemExit("DEV not feasible: the held-out set must stay unused")
    if choice.get("confirmation"):
        raise SystemExit("confirmation already run")
    t = choice["chosen_threshold"]
    hold = json.loads(v6.HOLDOUT.read_text(encoding="utf-8"))
    new, reg, ood = hold["new_answerable"], hold["regression_answerable"], hold["unanswerable"]
    e, rr = models()
    out = {}
    for name, ret in (("P", retriever(e, rr, v6.P_INDEX, P_THRESHOLD)), ("V61", retriever(e, rr, v6.V6_INDEX, t))):
        res, _ = run(ret, new + reg + ood)
        out[name] = {"new": score_pos(res, new), "regression": score_pos(res, reg), "ood_rejected": rejected(res, ood),
                     "ood_passing": [c["case_id"] for c in ood if res[c["case_id"]]],
                     "top_sources": {c["case_id"]: [r.chunk.source_id for r in res[c["case_id"]]][:3] for c in new + reg + ood}}
    P, V = out["P"], out["V61"]
    ok = (V["new"]["top3"] >= 7 and V["new"]["top3"] > P["new"]["top3"]
          and V["regression"]["top3"] >= P["regression"]["top3"] and V["regression"]["no_result"] <= P["regression"]["no_result"]
          and V["ood_rejected"] >= P["ood_rejected"] - 1)
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "threshold": t, **out, "passed": ok}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in out.items():
        print(f"{name}: new Top-3 {d['new']['top3']}/10 no-result {d['new']['no_result']} | regression Top-3 "
              f"{d['regression']['top3']}/6 no-result {d['regression']['no_result']} | OOD rejected {d['ood_rejected']}/10 "
              f"passing {d['ood_passing']}")
        print("   ", d["top_sources"])
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
