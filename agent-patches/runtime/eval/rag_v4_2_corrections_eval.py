"""Corpus v4.2 (deletions from the content audit) vs v4.1: checks B1-B3 of eval/data/rag_v4_2_corrections_rule.md.

Run from the project root (writes eval/results/rag_v4_2_corrections_choice_20261025.json once):
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v4_2_corrections_eval
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.loader import OUTDATED_TEXT
from app.rag.reranker import CrossEncoderReranker
from app.rag.retriever import (
    PRODUCTION_RERANKER_DTYPE, PRODUCTION_RERANKER_MAX_LENGTH, build_health_rag_retriever,
)
from app.rag.storage import RAGStore

from .rag_v2_rerank_eval import rejected, score_pos
from .rag_v3_cold_eval import run
from .rag_v4_headache_eval import HOLDOUT as V4_HOLDOUT, dev_sets, summarize

RULE = Path("eval/data/rag_v4_2_corrections_rule.md")
RULE_SHA = "0c4670a36d45b5813020a9f453f040f12ae41af6f8ed2979f24efd3f647b02e4"
V41 = Path("data/rag/index/health_education_v4_1_c220.sqlite3")
V42 = Path("data/rag/index/health_education_v4_2_c220.sqlite3")
CHOICE = Path("eval/results/rag_v4_2_corrections_choice_20261025.json")
EXPECTED_TO_CHANGE = {"v07", "h10"}  # they asked for the deleted content (fixed in the rule)


def chunks(path):
    with sqlite3.connect(path) as c:
        return {row[0]: (row[1], row[2]) for row in c.execute("SELECT chunk_id, source_id, content FROM rag_chunks")}


def main() -> int:
    if hashlib.sha256(RULE.read_bytes()).hexdigest() != RULE_SHA:
        raise SystemExit("rule changed after locking")
    if CHOICE.exists():
        raise SystemExit("already recorded")
    a, b = chunks(V41), chunks(V42)
    ruled = set(OUTDATED_TEXT)
    deleted = [found for rules in OUTDATED_TEXT.values() for found, kept in rules]
    leftover = [k for k, (_, text) in b.items() if any(found in text for found in deleted)]
    unchanged_docs_ok = all(a.get(k) == v for k, v in b.items() if v[0] not in ruled) and all(
        b.get(k) == v for k, v in a.items() if v[0] not in ruled)
    changed = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
    b1 = not leftover and unchanged_docs_ok and all((a.get(k) or b.get(k))[0] in ruled for k in changed)

    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    rr = CrossEncoderReranker(device="mps", dtype=PRODUCTION_RERANKER_DTYPE, max_length=PRODUCTION_RERANKER_MAX_LENGTH)
    rr.load()
    rets = {name: build_health_rag_retriever(RAGStore(p), e, use_reranker=True, reranker=rr) for name, p in (("v4.1", V41), ("v4.2", V42))}
    pos, ood, gold = dev_sets()
    cases = [c for cs in pos.values() for c in cs] + [c for cs in ood.values() for c in cs]
    hold = json.loads(V4_HOLDOUT.read_text(encoding="utf-8"))
    hcases = hold["headache_answerable"] + hold["regression_answerable"] + hold["unanswerable"]
    out = {}
    for name, ret in rets.items():
        res, _ = run(ret, cases)
        hres, _ = run(ret, hcases)
        out[name] = {"dev": summarize(res, pos, ood, gold),
                     "holdout": {"headache": score_pos(hres, hold["headache_answerable"]),
                                 "regression": score_pos(hres, hold["regression_answerable"]),
                                 "ood_rejected": rejected(hres, hold["unanswerable"])},
                     "top_sources": {c["case_id"]: [r.chunk.source_id for r in res[c["case_id"]]][:3] for c in cases}}
    A, B = out["v4.1"]["dev"], out["v4.2"]["dev"]
    rank_changes = {k: (A[s]["ranks"][k], B[s]["ranks"][k]) for s in pos for k in A[s]["ranks"] if A[s]["ranks"][k] != B[s]["ranks"][k]}
    b2 = set(rank_changes) <= EXPECTED_TO_CHANGE and A["ood"] == B["ood"] and A["ood_rejected_total"] == B["ood_rejected_total"]
    HA, HB = out["v4.1"]["holdout"], out["v4.2"]["holdout"]
    b3 = (HA["headache"]["ranks"] == HB["headache"]["ranks"] and HA["regression"]["ranks"] == HB["regression"]["ranks"]
          and HA["ood_rejected"] == HB["ood_rejected"])
    report = {"run_at": datetime.now().astimezone().isoformat(), "checks": {"B1": b1, "B2": b2, "B3": b3},
              "passed": b1 and b2 and b3, "changed_chunks": changed, "leftover": leftover,
              "rank_changes": rank_changes, "allowed_changes": {k: rank_changes.get(k) for k in EXPECTED_TO_CHANGE},
              "expected_case_results_v4_2": {k: out["v4.2"]["top_sources"][k] for k in EXPECTED_TO_CHANGE},
              "dev_totals": {n: out[n]["dev"]["answerable_total"] for n in out},
              "ood_rejected": {n: out[n]["dev"]["ood_rejected_total"] for n in out},
              "dev_ranks_v4_2": {s: B[s]["ranks"] for s in pos}, "holdout": {n: out[n]["holdout"] for n in out}}
    CHOICE.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print("changed chunks:", changed)
    print("leftover deleted text:", leftover)
    print("rank changes v4.1 -> v4.2:", rank_changes)
    print("v07/h10 on v4.2:", report["expected_case_results_v4_2"])
    for n in out:
        t = out[n]["dev"]["answerable_total"]
        print(f"{n}: Top-1 {t['top1']} Top-3 {t['top3']} MRR {t['mrr']:.4f} no-result {t['no_result']} | OOD rejected {out[n]['dev']['ood_rejected_total']}/79")
    print("checks:", report["checks"], "PASSED:", report["passed"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
