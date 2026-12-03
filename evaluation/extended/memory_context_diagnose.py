"""E1 post-hoc diagnosis (PROTOCOL.md R4): why a retrieved target memory is missing from the reply context.

Exploratory and labelled as such: it rebuilds the stores of the locked E1 set, replays the production context path
(app/agent/executor.py `_load_memory`) and attributes each positive/update query to one cause. A counterfactual that
keeps the semantic order inside the same budget is reported as a possible change for later study; nothing is changed
in the Demo and the locked E1 results are not recomputed.

    HF_HUB_OFFLINE=1 $PY evaluation/extended/memory_context_diagnose.py --work <scratch dir> --sizes 211 1000 5000
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import memory_scale as ms  # noqa: E402

OUT = ms.OUT / "diagnosis"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", required=True)
    parser.add_argument("--sizes", nargs="+", default=["211", "1000", "5000"])
    args = parser.parse_args()
    from app.memory.context import (build_combined_memory_context, build_life_story_context, build_memory_context,
                                    estimate_context_tokens, follow_users_lead, select_context_memories)
    from app.memory.semantic import MemorySemanticRetriever
    from app.memory.storage import MemoryStore
    from app.rag.embedder import MultilingualE5Embedder
    data = json.loads(ms.DATASET.read_text())
    base_now = datetime.fromisoformat(data["base_now"])
    lookup = {item["id"]: item for item in data["core"] + data["expired"] + data["general"]}
    retriever = MemorySemanticRetriever(MultilingualE5Embedder(device="mps"))
    queries = [q for q in data["queries"] if q["kind"] in ("positive", "update")]
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    rows, summary = [], {}
    for size in args.sizes:
        db = work / f"diag_{size}.sqlite3"
        db.unlink(missing_ok=True)
        store, key_by_row, _ = ms.build_store(db, data["stores"][size], lookup, base_now, retriever, MemoryStore)
        row_by_key = {v: k for k, v in key_by_row.items()}
        for q in queries:
            gold_ids = {row_by_key[g] for g in q["gold"]}
            golds = {lookup[g]["content"] for g in q["gold"]}
            active = store.retrieve_active(now=base_now)
            with store.transaction() as c:
                matches = retriever.search([q["text"]], connection=c, now=base_now)
            scores = {m.memory["id"]: m.score for m in matches}
            selected = select_context_memories(active, q["text"], now=base_now, semantic_scores=scores)
            with store.transaction() as c:
                story_matches = retriever.search([q["text"]], connection=c, top_k=6, memory_type="life_story", now=base_now)
            stories = follow_users_lead(select_context_memories(
                [m.memory for m in story_matches if m.memory["sensitive"] != "financial"], q["text"], now=base_now),
                q["text"])[:2]
            context = build_combined_memory_context(selected, stories, token_budget=1000)
            included = any(f"- {g}" in context for g in golds)
            # Counterfactual: the same budget, semantic order kept for facts, stories appended after.
            story_text = build_life_story_context(stories, token_budget=1000) if stories else None
            facts_budget = 1000 - (estimate_context_tokens(story_text) if story_text else 0)
            cf = build_memory_context(selected, token_budget=max(1, facts_budget), now=base_now)
            cf_included = any(f"- {g}" in (cf + "\n" + (story_text or "")) for g in golds)
            retrieved = bool(gold_ids & set(scores))
            in_selected = [i for i, m in enumerate(selected) if m["id"] in gold_ids]
            target = lookup[q["gold"][0]]
            if included:
                cause = "included"
            elif not retrieved:
                cause = "not_retrieved_by_search"
            elif target.get("sensitive") == "health" and not in_selected:
                cause = "health_topic_gate"
            elif target.get("type") == "life_story":
                cause = "life_story_not_in_top2" if not any(s["id"] in gold_ids for s in stories) else "life_story_budget"
            elif stories and in_selected:
                cause = "reordered_out_with_story"
            else:
                cause = "budget_cut"
            rows.append({"size": int(size), "id": q["id"], "kind": q["kind"], "target": q["gold"][0], "cause": cause,
                         "retrieved": retrieved, "rank_in_selected": in_selected[0] + 1 if in_selected else None,
                         "stories": len(stories), "counterfactual_included": cf_included})
        part = [r for r in rows if r["size"] == int(size)]
        summary[size] = {"n": len(part), "causes": Counter(r["cause"] for r in part),
                         "included": sum(r["cause"] == "included" for r in part),
                         "counterfactual_included": sum(r["counterfactual_included"] for r in part),
                         "with_story": sum(r["stories"] > 0 for r in part)}
        print(size, json.dumps(summary[size], ensure_ascii=False), flush=True)
        db.unlink(missing_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "rows.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    (OUT / "summary.json").write_text(json.dumps({
        "nature": "post-hoc exploratory diagnosis (PROTOCOL R4); the counterfactual is not deployed or tuned",
        "sizes": summary, "command": " ".join(sys.argv)}, ensure_ascii=False, indent=1, default=dict))


if __name__ == "__main__":
    main()
