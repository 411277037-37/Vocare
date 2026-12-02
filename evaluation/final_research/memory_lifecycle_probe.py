"""Memory lifecycle probe: lifetimes by layer, exclusion of expired memories, deletion, re-save blocks and pause.

What it measures, with the production code (`agent-patches/runtime/app`) and the production E5 model:

1. Each synthetic memory gets its lifetime from the production rule (`expires_at_for`, via `MemoryStore.save_memory`).
2. The same memory is looked up twice with a query about it: once inside its lifetime (the control — it must be
   reachable, otherwise exclusion would prove nothing) and once after it (it must be gone).
   Three gates are checked separately, in the order the reply executor uses them:
     sql      `MemoryStore.retrieve_active(now=...)`             (status active and expires_at > now)
     search   `MemorySemanticRetriever.search(now=...)`          (E5 cosine >= 0.86, top 16)
     context  `select_context_memories(retrieve_active, ...)`   (what the reply model would be shown)
   plus `MemoryCareService.evaluate` (whether the memory is still a care candidate).
3. Deleting a memory, the per-item 「不再記住」 block, and pausing saving.

Everything runs in a temporary SQLite store on synthetic memories; nothing touches a demo or production database,
and no remote model is called. The labels (which memory should expire when) follow the documented v2 lifetime rules
(docs/MEMORY_ADAPTIVE_CARE.md); they are not independent annotations.

    <venv python> -I evaluation/final_research/memory_lifecycle_probe.py --agent agent-patches/runtime \
        --output docs/final-research/results/memory_lifecycle_probe.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# (id, candidate fields, query, expected layer, lifetime label, probe offsets in hours from when it was said:
#  inside the lifetime, after it; None = no expiry, so the second probe checks it is still there 60 days later)
CASES = [
    ("core_daughter", dict(type="relationship", content="使用者的女兒叫雅婷，住在新竹", persistence=2),
     "我女兒住在哪裡？", "core", "none", 24, 24 * 60),
    ("core_chronic", dict(type="fact", content="使用者有高血壓，每天早上量血壓", persistence=2, sensitive="health"),
     "我的血壓要注意什麼？", "core", "none", 24, 24 * 60),
    ("core_preference", dict(type="preference", content="使用者喜歡喝豆漿", persistence=2),
     "我平常喜歡喝什麼飲料？", "core", "none", 24, 24 * 60),
    ("ctx_sleep", dict(type="fact", content="使用者最近晚上睡不好，常常半夜醒來", persistence=1, sensitive="health"),
     "我最近睡覺的情況怎麼樣？", "contextual", "14 days", 24 * 3, 24 * 15),
    ("ctx_knee", dict(type="fact", content="使用者最近膝蓋痛，走路比較慢", persistence=1, sensitive="health"),
     "我的膝蓋最近怎麼了？", "contextual", "14 days", 24 * 10, 24 * 15),
    ("ctx_mood", dict(type="fact", content="使用者最近心情低落，提不起勁", persistence=1),
     "我最近心情怎麼樣？", "contextual", "14 days", 24 * 13, 24 * 14 + 1),
    ("ctx_hobby", dict(type="fact", content="使用者最近在社區大學學書法", persistence=1),
     "我最近在學什麼？", "contextual", "30 days", 24 * 20, 24 * 31),
    ("ctx_routine", dict(type="fact", content="使用者這個月改成每天傍晚去公園散步", persistence=1),
     "我這個月傍晚都做什麼？", "contextual", "30 days", 24 * 29, 24 * 30 + 1),
    ("work_tired", dict(type="fact", content="使用者今天有點累", persistence=0, sensitive="health"),
     "我今天精神怎麼樣，累不累？", "working", "end of the day (Taipei)", 2, 24 * 1 + 1),
    ("work_moment", dict(type="fact", content="使用者現在在門口等計程車", persistence=0),
     "我現在在哪裡等車？", "working", "3 hours", 1, 4),
    ("event_clinic", dict(type="event", content="使用者下週二下午兩點要去醫院回診", persistence=1,
                          event_time_offset_hours=24 * 5),
     "我什麼時候要去醫院回診？", "episodic", "event time + 7 days", 24 * 6, 24 * 13),
    ("event_dinner", dict(type="event", content="使用者星期六晚上要和兒子吃飯", persistence=1,
                          event_time_offset_hours=24 * 2),
     "我星期六晚上要和誰吃飯？", "episodic", "event time + 7 days", 24 * 3, 24 * 10),
    ("story_teacher", dict(type="life_story", content="使用者年輕時在嘉義的國小教書三十年，最喜歡帶學生去郊遊",
                           persistence=2),
     "我年輕時做什麼工作？", "episodic", "none", 24, 24 * 60),
]
# Always active, unrelated: they make the E5 search pick among several memories, as in a real store.
DISTRACTORS = [
    ("relationship", "使用者的兒子叫志明，在台北上班"), ("preference", "使用者喜歡聽鄧麗君的歌"),
    ("fact", "使用者住在嘉義市東區"), ("preference", "使用者不喜歡吃太辣的東西"),
    ("routine", "使用者每天早上六點起床"), ("relationship", "使用者養了一隻叫小黑的狗"),
    ("fact", "使用者退休前是國小老師"), ("preference", "使用者喜歡種花，陽台有很多盆栽"),
    ("relationship", "使用者的好朋友王太太住在隔壁"), ("routine", "使用者每週三去市場買菜"),
]


def candidate(fields: dict, said: datetime) -> dict:
    offset = fields.get("event_time_offset_hours")
    return {
        "type": fields["type"], "content": fields["content"],
        "personalization": {"score": 2, "reason": "probe"}, "future_relevance": {"score": 2, "reason": "probe"},
        "persistence": {"score": fields["persistence"], "reason": "probe"}, "confidence": "high",
        "sensitive": fields.get("sensitive", "none"),
        "event_time": (said + timedelta(hours=offset)).astimezone(timezone.utc).isoformat() if offset else None,
        "relation": "new", "target_memory_id": None,
        "observed_at": said.astimezone(timezone.utc).isoformat(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", type=Path, required=True, help="Agent source root (agent-patches/runtime)")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    sys.path.insert(0, str(args.agent.resolve()))
    os.environ.setdefault("HF_HUB_OFFLINE", "1")

    from app.care.service import MemoryCareService
    from app.memory.context import select_context_memories
    from app.memory.semantic import (DEFAULT_MEMORY_RELATION_MIN_SCORE, DEFAULT_MEMORY_RELATION_TOP_K,
                                     MemorySemanticRetriever)
    from app.memory.storage import MemoryStore
    from app.memory.temporal import TAIPEI, memory_layer
    from app.rag.embedder import MultilingualE5Embedder

    said = datetime(2026, 11, 2, 10, 0, tzinfo=TAIPEI)  # fixed, synthetic
    embedder = MultilingualE5Embedder(device=args.device)
    retriever = MemorySemanticRetriever(embedder)
    rows: list[dict] = []
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="vocare-lifecycle-") as tmp:
        store = MemoryStore(Path(tmp) / "memory.db")
        store.initialize(now=said - timedelta(days=1))
        ids: dict[str, int] = {}
        for kind, content in DISTRACTORS:
            memory_id = store.save_memory(candidate(dict(type=kind, content=content, persistence=2), said), 5,
                                          content.replace("使用者", "我"), now=said)
            retriever.index_memory_store(store, memory_id, content, now=said)
        for case_id, fields, *_ in CASES:
            memory_id = store.save_memory(candidate(fields, said), 5, fields["content"].replace("使用者", "我"), now=said)
            retriever.index_memory_store(store, memory_id, fields["content"], now=said)
            ids[case_id] = memory_id
        stored = {row["id"]: row for row in store.all_memories()}
        care = MemoryCareService(store)

        for case_id, fields, query, layer, lifetime, inside_h, after_h in CASES:
            memory_id = ids[case_id]
            row = stored[memory_id]
            for phase, hours in (("inside_lifetime", inside_h), ("after_lifetime", after_h)):
                now = said + timedelta(hours=hours)
                active = store.retrieve_active(now=now)
                with store.transaction() as connection:
                    matches = retriever.search([query], connection=connection, now=now)
                scores = {match.memory["id"]: match.score for match in matches}
                context = select_context_memories(active, query, now=now, semantic_scores=scores)
                decision = care.evaluate("你好", now=now, route="chat", opening=True)
                care_ids = {item.memory_id for item in decision.candidates}
                expires = row["expires_at"]
                should_be_current = expires is None or now < datetime.fromisoformat(expires.replace("Z", "+00:00"))
                rows.append({
                    "case": case_id, "query": query, "layer": layer, "rule_lifetime": lifetime,
                    "layer_from_code": memory_layer(row), "expires_at": expires, "phase": phase,
                    "probe_hours_after_said": hours, "expected_current": should_be_current,
                    "sql": memory_id in {item["id"] for item in active},
                    "search": memory_id in scores,
                    "search_rank": ([match.memory["id"] for match in matches].index(memory_id) + 1
                                    if memory_id in scores else None),
                    "search_score": round(scores[memory_id], 4) if memory_id in scores else None,
                    "context": memory_id in {item["id"] for item in context},
                    "care_candidate": memory_id in care_ids,
                })

        # Deletion, the 「不再記住」 block and pause, on the same store after the lifecycle probes.
        controls: dict[str, object] = {}
        now = said + timedelta(days=1)
        target = ids["core_preference"]
        row = next(item for item in store.all_memories() if item["id"] == target)
        store.manage_memory(target, expected_updated_at=row["updated_at"], delete=True, block_resaving=True)
        with store.transaction() as connection:
            after = retriever.search(["我平常喜歡喝什麼飲料？"], connection=connection, now=now)
            controls["deleted_not_in_sql"] = target not in {item["id"] for item in store.retrieve_active(now=now)}
            controls["deleted_not_in_search"] = target not in {match.memory["id"] for match in after}
            controls["deleted_vector_removed"] = connection.execute(
                "SELECT COUNT(*) FROM memory_embeddings WHERE memory_id=?", (target,)).fetchone()[0] == 0
            paraphrases = {"使用者偏愛飲用豆漿": True, "使用者平常愛喝的是豆漿": True, "使用者喜歡喝咖啡": False,
                           "使用者不喜歡喝豆漿": False}
            controls["block_paraphrases"] = {
                text: {"expected_blocked": expected,
                       "blocked": store.is_suppressed(text, text.replace("使用者", "我"), connection)}
                for text, expected in paraphrases.items()}
            controls["block_stores_no_text"] = all(
                "豆漿" not in str(value) for value in connection.execute("SELECT * FROM memory_suppressions").fetchall())
        store.set_memory_enabled(False)
        controls["paused_memory_enabled"] = store.memory_enabled()
        controls["paused_care_observe_writes_nothing"] = care.observe("我最近睡得很好了", now=now) is None
        controls["paused_care_evaluate_reason"] = care.evaluate("你好", now=now, route="chat", opening=True).reason

    def rate(items, key, expected):
        chosen = [item for item in items if item["expected_current"] is expected]
        return {"n": len(chosen), "returned": sum(1 for item in chosen if item[key])}

    expiring = [item for item in rows if item["expires_at"] is not None]
    summary = {
        "cases": len(CASES), "distractors": len(DISTRACTORS), "probes": len(rows),
        "layer_matches_rule": sum(1 for item in rows if item["phase"] == "inside_lifetime"
                                  and item["layer_from_code"] == item["layer"]),
        "expired_pairs": sum(1 for item in rows if not item["expected_current"]),
        "current_pairs": sum(1 for item in rows if item["expected_current"]),
        "gates": {gate: {"current_returned": rate(rows, gate, True), "expired_returned": rate(rows, gate, False)}
                  for gate in ("sql", "search", "context")},
        "care_candidate_after_expiry": sum(1 for item in expiring if not item["expected_current"]
                                           and item["care_candidate"]),
        "seconds": round(time.perf_counter() - started, 1),
    }
    result = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "agent_root": str(args.agent), "embedding_model": embedder.model_name, "device": embedder.device,
        "search_top_k": DEFAULT_MEMORY_RELATION_TOP_K, "search_min_cosine": DEFAULT_MEMORY_RELATION_MIN_SCORE,
        "nature": "synthetic memories, labels from the documented v2 lifetime rules; isolated temporary SQLite",
        "summary": summary, "controls": controls, "rows": rows,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    print(json.dumps(controls, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
