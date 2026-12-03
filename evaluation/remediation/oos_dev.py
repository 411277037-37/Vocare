"""Out-of-scope retrieval: design on the development set only (second-stage E1), PROTOCOL.md §4.

    HF_HUB_OFFLINE=1 $PY evaluation/remediation/oos_dev.py --work <scratch> [--set dev|holdout]

For every query, the production search's similarity to every valid memory is recorded (search with no K limit and no
floor), so candidate rules can be compared offline: the current rule (cosine >= 0.86, top 16) and query-relative rules
that keep a candidate only when it stands out from this query's own score distribution (z = (s - mean) / sd).
The held-out set is only scored with the rule fixed here (written into PROTOCOL.md before that run).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "agent-patches" / "runtime"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "evaluation" / "extended"))

SETS = {"dev": REPO / "evaluation/extended/data/memory_scale_v1.json", "holdout": HERE / "data/memory_holdout_v2.json"}
OUT = REPO / "docs/final-research/final-remediation/results/oos"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", required=True)
    parser.add_argument("--set", choices=list(SETS), default="dev")
    parser.add_argument("--sizes", nargs="+", default=["211", "1000", "5000"])
    args = parser.parse_args()
    import memory_scale as ms
    from app.memory.semantic import MemorySemanticRetriever
    from app.memory.storage import MemoryStore
    from app.rag.embedder import MultilingualE5Embedder
    data = json.loads(SETS[args.set].read_text())
    out = OUT / args.set / "scores.jsonl"
    if out.exists():
        raise SystemExit(f"{out} exists")
    out.parent.mkdir(parents=True, exist_ok=True)
    base_now = datetime.fromisoformat(data["base_now"])
    lookup = {i["id"]: i for i in data["core"] + data["expired"] + data["general"]}
    retriever = MemorySemanticRetriever(MultilingualE5Embedder(device="mps"))
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as handle:
        for size in args.sizes:
            db = work / f"oos_{args.set}_{size}.sqlite3"
            db.unlink(missing_ok=True)
            store, key_by_row, _ = ms.build_store(db, data["stores"][size], lookup, base_now, retriever, MemoryStore)
            for q in data["queries"]:
                if q["kind"] not in ("positive", "update", "oos"):
                    continue
                with store.transaction() as c:
                    matches = retriever.search([q["text"]], connection=c, now=base_now, top_k=100000, min_score=-1.0)
                scores = [round(float(m.score), 5) for m in matches]
                keys = [key_by_row[int(m.memory["id"])] for m in matches]
                gold_ranks = [keys.index(g) for g in q["gold"] if g in keys]
                handle.write(json.dumps({"size": int(size), "id": q["id"], "kind": q["kind"], "subtype": q.get("subtype"),
                                         "filtered": not matches, "mean": statistics.fmean(scores) if scores else None,
                                         "sd": statistics.pstdev(scores) if len(scores) > 1 else None,
                                         "top": scores[:20], "gold_rank": min(gold_ranks) if gold_ranks else None,
                                         "gold_score": scores[min(gold_ranks)] if gold_ranks else None}) + "\n")
            print(args.set, size, "done", flush=True)
            db.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
