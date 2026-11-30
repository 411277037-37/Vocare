"""Evaluate Health Education corpus v2 against v1 under the pre-registered rule.

Rule: eval/data/rag_v2_acceptance_rule.md; sets: eval/data/rag_v2_eval_sets.json
(both hashed before any v2 retrieval). Production retrieval settings unchanged:
raw cosine >= 0.85, hybrid ranking, margin 0.02, max 5 chunks.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_eval
"""

from __future__ import annotations

import csv
import hashlib
import json
import statistics
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import RAGRetriever
from app.rag.storage import RAGStore

V1 = Path("data/rag/index/health_education.sqlite3")
V2 = Path("data/rag/index/health_education_v2.sqlite3")
SETS = Path("eval/data/rag_v2_eval_sets.json")
RULE = Path("eval/data/rag_v2_acceptance_rule.md")
LOCKED = {
    str(SETS): "c093850c4a1ed130f1c3d1f6d43a0433fcb06358e8229c012ce9b68ecfbbe08a",
    str(RULE): "099086081e804cd53afab3518f5e988ec5b8d685cbb3bae46ef9369bf35f191a",
    str(V2): "c417be44340500d1ff7b01c25153da5be282b3627979cbd2a0759caee4f8687c",
}
OUT = Path("eval/results")


def sha(p) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def answerable(retriever, cases, gold_override=None, min_cos=None):
    ranks, empty, rows = [], 0, []
    for c in cases:
        gold = set((gold_override or {}).get(c["case_id"], c["gold_source_ids"]))
        kwargs = {} if min_cos is None else {"min_cosine_similarity": min_cos}
        res, _ = retriever.search(c["question"], **kwargs)
        rank = next((i for i, r in enumerate(res, 1) if r.chunk.source_id in gold), None)
        ranks.append(rank)
        empty += not res
        rows.append({"case_id": c["case_id"], "question": c["question"], "gold": sorted(gold),
                     "rank": rank, "returned": [r.chunk.source_id for r in res],
                     "top_cosine": res[0].cosine_similarity if res else None})
    return {"n": len(cases), "top1": sum(r == 1 for r in ranks),
            "top3": sum(r is not None and r <= 3 for r in ranks),
            "mrr": sum(1 / r for r in ranks if r) / len(cases), "no_result": empty, "rows": rows}


def ood(retriever, cases, min_cos=None):
    rows = []
    for c in cases:
        kwargs = {} if min_cos is None else {"min_cosine_similarity": min_cos}
        res, _ = retriever.search(c["question"], **kwargs)
        rows.append({"case_id": c["case_id"], "question": c["question"], "rejected": not res,
                     "returned": [r.chunk.source_id for r in res][:3],
                     "top_cosine": res[0].cosine_similarity if res else None})
    rej = sum(r["rejected"] for r in rows)
    return {"n": len(cases), "rejected": rej, "rate": rej / len(cases), "rows": rows}


def main() -> int:
    for path, digest in LOCKED.items():
        if sha(path) != digest:
            raise SystemExit(f"{path} changed after locking; refusing to run")
    sets = json.loads(SETS.read_text(encoding="utf-8"))
    dev_pos = json.loads(Path("evaluation/data/rag_cases.json").read_text(encoding="utf-8"))["cases"]
    dev_neg = [c for c in json.loads(Path("eval/data/rag_unanswerable_cases.json").read_text(encoding="utf-8"))["cases"]
               if c["kind"] == "health_out_of_corpus"]
    val = json.loads(Path("eval/data/rag_threshold_holdout.json").read_text(encoding="utf-8"))
    removed = set(sets["old_ood_removed_for_v2"])
    old_ood = [c for c in dev_neg + val["unanswerable"] if c["case_id"] not in removed]
    expand = {k: v["v2"] for k, v in sets["regression_answerable_gold_expansion"].items()}

    embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    embedder.load()
    r1 = RAGRetriever(RAGStore(V1), embedder)
    r2 = RAGRetriever(RAGStore(V2), embedder)

    res = {
        "v1": {"reg_dev": answerable(r1, dev_pos), "reg_val": answerable(r1, val["answerable"]),
               "old_ood": ood(r1, old_ood), "new_ood": ood(r1, sets["new_ood"]),
               "new_answerable": answerable(r1, sets["new_answerable"])},
        "v2": {"reg_dev_strict": answerable(r2, dev_pos),
               "reg_dev": answerable(r2, dev_pos, expand), "reg_val": answerable(r2, val["answerable"]),
               "old_ood": ood(r2, old_ood), "new_ood": ood(r2, sets["new_ood"]),
               "new_answerable": answerable(r2, sets["new_answerable"])},
    }
    v1, v2 = res["v1"], res["v2"]

    def reg_ok(a, b):
        return (b["top1"] >= a["top1"] and b["top3"] >= a["top3"] and b["mrr"] >= a["mrr"] - 0.02
                and b["no_result"] == 0)
    checks = {
        "C1_regression_dev": reg_ok(v1["reg_dev"], v2["reg_dev"]),
        "C1_regression_val": reg_ok(v1["reg_val"], v2["reg_val"]),
        "C2_new_answerable": v2["new_answerable"]["top3"] >= 18 and v2["new_answerable"]["no_result"] <= 1,
        "C3_old_ood": v2["old_ood"]["rejected"] >= v1["old_ood"]["rejected"] - 2,
    }
    accepted = all(checks.values())

    # Information only: cosine sweep on v2.
    sweep = []
    for t in [round(0.80 + 0.005 * i, 3) for i in range(21)]:
        na = answerable(r2, sets["new_answerable"], min_cos=t)
        rd = answerable(r2, dev_pos, expand, min_cos=t)
        rv = answerable(r2, val["answerable"], min_cos=t)
        oo, no = ood(r2, old_ood, min_cos=t), ood(r2, sets["new_ood"], min_cos=t)
        sweep.append({"threshold": t, "new_top3": na["top3"], "new_no_result": na["no_result"],
                      "reg_dev_top1": rd["top1"], "reg_dev_top3": rd["top3"], "reg_val_top1": rv["top1"],
                      "reg_val_top3": rv["top3"], "old_ood_rejected": oo["rejected"], "new_ood_rejected": no["rejected"]})

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    report = {"generated_at": datetime.now().astimezone().isoformat(), "hashes": {**LOCKED, str(V1): sha(V1)},
              "results": res, "checks": checks, "accepted": accepted, "sweep_v2_information_only": sweep,
              "old_ood_ids": [c["case_id"] for c in old_ood]}
    (OUT / f"rag_v2_eval_{stamp}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    with (OUT / f"rag_v2_cosine_sweep_{stamp}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(sweep[0]))
        w.writeheader()
        w.writerows(sweep)

    def line(name, m, kind):
        if kind == "a":
            return f"{name:<26} Top-1 {m['top1']}/{m['n']}  Top-3 {m['top3']}/{m['n']}  MRR {m['mrr']:.4f}  no-result {m['no_result']}"
        return f"{name:<26} rejected {m['rejected']}/{m['n']} ({m['rate']:.4f})"
    for ver in ("v1", "v2"):
        print(f"== {ver}")
        for key, m in res[ver].items():
            print("  " + line(key, m, "a" if "ood" not in key else "o"))
    print("checks:", checks, "ACCEPTED:", accepted)
    print("new answerable misses (v2):", [(r["case_id"], r["question"], r["rank"], r["returned"][:3]) for r in v2["new_answerable"]["rows"] if not r["rank"] or r["rank"] > 1])
    print("regression changes v1->v2 (dev/val):", [(a["case_id"], a["rank"], b["rank"]) for k in ("reg_dev", "reg_val") for a, b in zip(v1[k]["rows"], v2[k]["rows"]) if a["rank"] != b["rank"]])
    print("new OOD passing gate on v2:", [(r["case_id"], r["question"], r["returned"][:2], round(r["top_cosine"], 4)) for r in v2["new_ood"]["rows"] if not r["rejected"]])
    print("old OOD changed v1->v2:", [(a["case_id"], a["rejected"], b["rejected"]) for a, b in zip(v1["old_ood"]["rows"], v2["old_ood"]["rows"]) if a["rejected"] != b["rejected"]])
    print("sweep (info):")
    for s in sweep:
        print("  ", s)
    print(f"Results: eval/results/rag_v2_eval_{stamp}.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
