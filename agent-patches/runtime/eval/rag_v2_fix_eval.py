"""v2 retrieval fix: DEV grid over candidates A/B, choose by rule, confirm once.

Rule: eval/data/rag_v2_fix_rule.md; held-out: eval/data/rag_v2_fix_holdout.json
(both hashed before the fixes were implemented, eval/results/rag_v2_fix_lock_20260930.txt).
Candidate C (float16 reranker, max_length 512) was measured before this script:
total P95 375.3 ms / added median 267.6 ms -> fails F4 -> dropped by the rule.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_fix_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_fix_eval --phase confirm
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import RAGRetriever
from app.rag.storage import RAG_INDEX_V1, RAGStore

V2 = Path("data/rag/index/health_education_v2.sqlite3")
RULE = Path("eval/data/rag_v2_fix_rule.md")
HOLDOUT = Path("eval/data/rag_v2_fix_holdout.json")
LOCK = {str(RULE): "2317f536bbc532dbd497faa8c294e94ffc330359d75546f8b5fe3ddd5b9be9d8",
        str(HOLDOUT): "d6765c3fef60f9a5df6764bfc8cc586dd7a318ce83349d92736333b05a81c139"}
CHOICE = Path("eval/results/rag_v2_fix_choice_20260930.json")
C_LATENCY = {"dtype": "float16", "max_length": 512, "total_p95_ms": 375.3, "added_median_ms": 267.6,
             "passes_F4": False, "note": "max_length 256 met latency (P95 151.3 ms) but was not pre-registered"}


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def run(retriever, cases, opts, gold_override=None):
    ranks, empty, times = [], 0, []
    for c in cases:
        res, _ = retriever.search(c["question"], **opts)
        times.append(retriever.last_timings["total_ms"])
        if "gold_source_ids" in c:
            gold = set((gold_override or {}).get(c["case_id"], c["gold_source_ids"]))
            ranks.append(next((i for i, r in enumerate(res, 1) if r.chunk.source_id in gold), None))
        empty += not res
    out = {"n": len(cases), "no_result": empty, "times": times}
    if ranks:
        out.update(top1=sum(r == 1 for r in ranks), top3=sum(r is not None and r <= 3 for r in ranks),
                   mrr=sum(1 / r for r in ranks if r) / len(ranks),
                   ranks={c["case_id"]: r for c, r in zip(cases, ranks)})
    else:
        out["rejected"] = empty
    return out


def candidates():
    yield "A", {}
    for t in (0.85, 0.855, 0.86):
        for cap in (None, 2):
            for mn in (0, 3):
                yield "B", {"min_cosine_similarity": t, "max_chunks_per_source": cap, "min_chunks": mn}


def load_dev():
    sets = json.loads(Path("eval/data/rag_v2_eval_sets.json").read_text(encoding="utf-8"))
    dev_pos = json.loads(Path("evaluation/data/rag_cases.json").read_text(encoding="utf-8"))["cases"]
    val = json.loads(Path("eval/data/rag_threshold_holdout.json").read_text(encoding="utf-8"))
    dev_neg = [c for c in json.loads(Path("eval/data/rag_unanswerable_cases.json").read_text(encoding="utf-8"))["cases"]
               if c["kind"] == "health_out_of_corpus"]
    removed = set(sets["old_ood_removed_for_v2"])
    old_ood = [c for c in dev_neg + val["unanswerable"] if c["case_id"] not in removed]
    expand = {k: v["v2"] for k, v in sets["regression_answerable_gold_expansion"].items()}
    return dev_pos, val["answerable"], sets["new_answerable"], old_ood, sets["new_ood"], expand


def median(v):
    return statistics.median(v)


def p95(v):
    v = sorted(v)
    k = (len(v) - 1) * 0.95
    lo = int(k)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def phase_dev():
    for p, d in LOCK.items():
        if sha(p) != d:
            raise SystemExit(f"{p} changed after locking")
    if CHOICE.exists():
        raise SystemExit("DEV choice already locked")
    dev_pos, val_pos, new_pos, old_ood, new_ood, expand = load_dev()
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    v1 = RAGRetriever(RAGStore(RAG_INDEX_V1), e)
    v2 = RAGRetriever(RAGStore(V2), e)
    for c in dev_pos[:5]:
        v2.search(c["question"])
    ref = {"dev": run(v1, dev_pos, {}), "val": run(v1, val_pos, {}), "old_ood": run(v1, old_ood, {})}
    rows = []
    for fam, opts in candidates():
        r = {"dev": run(v2, dev_pos, opts, expand), "val": run(v2, val_pos, opts), "new": run(v2, new_pos, opts),
             "old_ood": run(v2, old_ood, opts), "new_ood": run(v2, new_ood, opts)}
        times = [t for k in r for t in r[k]["times"]]
        base_times = rows[0]["times"] if rows else times

        def reg(a, b):
            return b["top1"] >= a["top1"] and b["top3"] >= a["top3"] and b["mrr"] >= a["mrr"] - 0.02 and b["no_result"] == 0
        f = {"F1_dev": reg(ref["dev"], r["dev"]), "F1_val": reg(ref["val"], r["val"]),
             "F2_new": r["new"]["top3"] >= 18 and r["new"]["no_result"] <= 1,
             "F3_old_ood": r["old_ood"]["rejected"] >= ref["old_ood"]["rejected"] - 2,
             "F4_latency": median(times) - median(base_times) <= 150 and p95(times) <= 300}
        rows.append({"family": fam, "opts": opts, "feasible": all(f.values()), "checks": f,
                     "ood_total": r["old_ood"]["rejected"] + r["new_ood"]["rejected"],
                     "summary": {k: {kk: vv for kk, vv in v.items() if kk not in ("times", "ranks")} for k, v in r.items()},
                     "val_ranks": r["val"]["ranks"], "times": times})
    feasible = [r for r in rows if r["feasible"]]

    def complexity(r):
        o = r["opts"]
        return ({"A": 0, "B": 1}[r["family"]], o.get("min_cosine_similarity", 0.85),
                (o.get("max_chunks_per_source") is not None) + (o.get("min_chunks", 0) > 0))
    if feasible:
        best = max(r["ood_total"] for r in feasible)
        chosen = sorted([r for r in feasible if r["ood_total"] == best], key=complexity)[0]
    else:
        chosen = rows[0]
    out = {"locked_at": datetime.now().astimezone().isoformat(), "reference_v1": {k: {kk: vv for kk, vv in v.items() if kk not in ("times", "ranks")} for k, v in ref.items()},
           "candidate_C": C_LATENCY, "chosen": {"family": chosen["family"], "opts": chosen["opts"]},
           "any_feasible": bool(feasible),
           "grid": [{k: v for k, v in r.items() if k != "times"} | {"median_ms": median(r["times"]), "p95_ms": p95(r["times"])} for r in rows]}
    CHOICE.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("v1 reference:", {k: (v.get("top1"), v.get("top3"), round(v.get("mrr", 0), 4), v.get("rejected")) for k, v in out["reference_v1"].items()})
    for r in out["grid"]:
        s = r["summary"]
        print(f"{r['family']} {json.dumps(r['opts'])}: dev {s['dev']['top1']}/{s['dev']['top3']} val {s['val']['top1']}/{s['val']['top3']}/{s['val']['mrr']:.4f} "
              f"new {s['new']['top1']}/{s['new']['top3']} oldOOD {s['old_ood']['rejected']}/23 newOOD {s['new_ood']['rejected']}/16 "
              f"| med {r['median_ms']:.1f} p95 {r['p95_ms']:.1f} | feasible {r['feasible']} {'' if r['feasible'] else [k for k, v in r['checks'].items() if not v]}")
    print("CHOSEN:", out["chosen"], "| any feasible:", out["any_feasible"])
    return 0


def phase_confirm():
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if choice.get("confirmation"):
        raise SystemExit("confirmation already run")
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    v2 = RAGRetriever(RAGStore(V2), e)
    base = {"pos": run(v2, hold["answerable"], {}), "ood": run(v2, hold["unanswerable"], {})}
    ch = {"pos": run(v2, hold["answerable"], choice["chosen"]["opts"]), "ood": run(v2, hold["unanswerable"], choice["chosen"]["opts"])}
    ok = (ch["pos"]["top3"] >= 22 and ch["pos"]["no_result"] <= 1 and ch["pos"]["top1"] >= base["pos"]["top1"]
          and ch["ood"]["rejected"] >= base["ood"]["rejected"])
    strip = lambda d: {k: {kk: vv for kk, vv in v.items() if kk != "times"} for k, v in d.items()}
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "baseline_A": strip(base),
                              "chosen": strip(ch), "passed": ok,
                              "adopt": choice["chosen"] if ok else {"family": "A", "opts": {}}}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2), encoding="utf-8")
    for name, d in (("A (baseline)", base), ("chosen " + json.dumps(choice["chosen"]["opts"]), ch)):
        print(f"{name}: answerable Top-1 {d['pos']['top1']}/24 Top-3 {d['pos']['top3']}/24 MRR {d['pos']['mrr']:.4f} "
              f"no-result {d['pos']['no_result']} | OOD rejected {d['ood']['rejected']}/20")
    print("misses (chosen):", [(k, r) for k, r in ch["pos"]["ranks"].items() if r != 1])
    print("PASSED:", ok, "-> adopt", choice["confirmation"]["adopt"])
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
