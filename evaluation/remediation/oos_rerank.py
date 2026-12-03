"""Out-of-scope retrieval, candidate method R: the production memory search (K 16, cosine >= 0.86), then the local
cross-encoder already used by health RAG (BAAI/bge-reranker-v2-m3) scores each candidate against the sentence, and a
candidate is kept only above a logit threshold. The threshold is chosen on the development set (second-stage E1) and
written into PROTOCOL.md before the held-out set is scored.

    HF_HUB_OFFLINE=1 $PY evaluation/remediation/oos_rerank.py --set dev     --work <scratch>
    HF_HUB_OFFLINE=1 $PY evaluation/remediation/oos_rerank.py --set holdout --work <scratch>
    $PY evaluation/remediation/oos_rerank.py --sweep dev
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "agent-patches" / "runtime"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "evaluation" / "extended"))
import stats  # noqa: E402

SETS = {"dev": REPO / "evaluation/extended/data/memory_scale_v1.json", "holdout": HERE / "data/memory_holdout_v2.json"}
OUT = REPO / "docs/final-research/final-remediation/results/oos"
THRESHOLDS = (-11.0, -10.0, -9.0, -8.0, -7.5, -7.0, -6.0, -5.0, -4.0, -3.5, -3.0, -2.5, -2.0, -1.5, -1.0, 0.0)


def run(args):
    import memory_scale as ms
    from app.memory.semantic import MemorySemanticRetriever
    from app.memory.storage import MemoryStore
    from app.rag.embedder import MultilingualE5Embedder
    from app.rag.reranker import CrossEncoderReranker
    from app.rag.retriever import PRODUCTION_RERANKER_DTYPE, PRODUCTION_RERANKER_MAX_LENGTH
    data = json.loads(SETS[args.set].read_text())
    out = OUT / args.set / "rerank.jsonl"
    if out.exists():
        raise SystemExit(f"{out} exists")
    out.parent.mkdir(parents=True, exist_ok=True)
    base_now = datetime.fromisoformat(data["base_now"])
    lookup = {i["id"]: i for i in data["core"] + data["expired"] + data["general"]}
    retriever = MemorySemanticRetriever(MultilingualE5Embedder(device="mps"))
    reranker = CrossEncoderReranker(device="mps", dtype=PRODUCTION_RERANKER_DTYPE, max_length=PRODUCTION_RERANKER_MAX_LENGTH)
    reranker.load()
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as handle:
        for size in args.sizes:
            db = work / f"rr_{args.set}_{size}.sqlite3"
            db.unlink(missing_ok=True)
            store, key_by_row, _ = ms.build_store(db, data["stores"][size], lookup, base_now, retriever, MemoryStore)
            for q in data["queries"]:
                if q["kind"] not in ("positive", "update", "oos"):
                    continue
                t0 = time.perf_counter()
                with store.transaction() as c:
                    matches = retriever.search([q["text"]], connection=c, now=base_now)
                search_ms = (time.perf_counter() - t0) * 1000
                t1 = time.perf_counter()
                logits = reranker.score(q["text"], [m.memory["content"] for m in matches]) if matches else []
                rerank_ms = (time.perf_counter() - t1) * 1000
                handle.write(json.dumps({"size": int(size), "id": q["id"], "kind": q["kind"], "subtype": q.get("subtype"),
                                         "gold": q["gold"],
                                         "candidates": [{"key": key_by_row[int(m.memory["id"])], "cos": round(float(m.score), 4),
                                                         "logit": round(float(l), 3)} for m, l in zip(matches, logits)],
                                         "search_ms": round(search_ms, 2), "rerank_ms": round(rerank_ms, 2)}) + "\n")
            print(args.set, size, "done", flush=True)
            db.unlink(missing_ok=True)


def sweep(set_name):
    rows = [json.loads(line) for line in (OUT / set_name / "rerank.jsonl").read_text().splitlines()]
    report = {}
    for size in sorted({r["size"] for r in rows}):
        part = [r for r in rows if r["size"] == size]
        entry = {}
        for th in (None,) + THRESHOLDS:
            keep = (lambda c: True) if th is None else (lambda c, th=th: c["logit"] >= th)
            pos = [r for r in part if r["kind"] == "positive"]
            upd = [r for r in part if r["kind"] == "update"]
            oos = [r for r in part if r["kind"] == "oos"]
            hit = lambda r: any(c["key"] in r["gold"] and keep(c) for c in r["candidates"])
            entry["current" if th is None else str(th)] = {
                "positive_hit16": sum(map(hit, pos)), "update_hit16": sum(map(hit, upd)), "n_pos": len(pos), "n_upd": len(upd),
                "oos_any": sum(1 for r in oos if any(keep(c) for c in r["candidates"])), "n_oos": len(oos),
                "oos_by_subtype": {st: sum(1 for r in oos if r["subtype"] == st and any(keep(c) for c in r["candidates"]))
                                   for st in sorted({r["subtype"] for r in oos})}}
        entry["rerank_ms_p50"] = sorted(r["rerank_ms"] for r in part)[len(part) // 2]
        entry["rerank_ms_p95"] = sorted(r["rerank_ms"] for r in part)[int(0.95 * (len(part) - 1))]
        report[str(size)] = entry
    (OUT / set_name / "sweep.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    for size, entry in report.items():
        print(size, "rerank ms p50/p95", entry["rerank_ms_p50"], entry["rerank_ms_p95"])
        for name, e in entry.items():
            if isinstance(e, dict):
                print(f"   {name:8s} pos {e['positive_hit16']}/{e['n_pos']} upd {e['update_hit16']}/{e['n_upd']} oos {e['oos_any']}/{e['n_oos']} {e['oos_by_subtype']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", choices=list(SETS))
    parser.add_argument("--work")
    parser.add_argument("--sizes", nargs="+", default=["211", "1000", "5000"])
    parser.add_argument("--sweep", choices=list(SETS))
    args = parser.parse_args()
    sweep(args.sweep) if args.sweep else run(args)
