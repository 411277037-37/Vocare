"""Memory relation-retrieval check: does the shortlist contain the right memory?

This measures the *retrieval stage only* — whether the embedding shortlist hands
the LLM the memory a known update/conflict case is supposed to be compared
against. It deliberately computes no relation accuracy: the relation decision
still belongs to the LLM and to `MemoryStore.apply_candidate()`, and no LLM is
called here.
"""

from __future__ import annotations

import argparse
import json
import time

from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np

from app.memory.semantic import (
    DEFAULT_MEMORY_RELATION_MIN_SCORE,
    DEFAULT_MEMORY_RELATION_TOP_K,
    MEMORY_EMBEDDING_KIND,
    MemorySemanticRetriever,
    is_code_only_request,
)
from app.memory.storage import MemoryStore
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder

from .common import (
    append_jsonl,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)
from .memory import DEFAULT_CASES, load_memory_cases


# Topic labels for the cases in `evaluation/data/memory_cases.json`. These are
# annotations over the existing fixture, not new evaluation data: several cases
# deliberately share a topic (three cases are about walking), so a cross-case
# retrieval is only a real error when the topics differ too.
CASE_TOPICS: dict[str, str] = {
    "insert_01_routine_walk": "walk",
    "insert_02_music_preference": "music",
    "insert_03_background": "career",
    "insert_04_family": "family",
    "insert_05_health_routine": "blood_pressure",
    "duplicate_01_walk": "walk",
    "duplicate_02_salty": "taste_salty",
    "duplicate_03_teacher": "career",
    "duplicate_04_warm_water": "warm_water",
    "duplicate_05_music": "music",
    "update_01_medication_confidence": "medication",
    "update_02_walk_detail": "walk",
    "update_03_food_confidence": "taste_spicy",
    "update_04_water_detail": "warm_water",
    "update_05_family_detail": "family",
    "conflict_01_walk_knee": "walk",
    "conflict_02_coffee": "coffee",
    "conflict_03_sleep": "sleep",
    "conflict_04_breakfast": "breakfast",
    "conflict_05_music": "music",
    "expire_01_knee": "walk",
    "expire_02_cold": "cold",
    "expire_03_fuzzy_event": "appointment",
    "expire_04_exact_event": "appointment",
    "expire_05_appetite": "appetite",
}
QUERY_KINDS = ("duplicate", "update", "conflict")
CALIBRATION_GLOB = "memory_2*/raw.jsonl"

# Sanity probes, not a benchmark: the fixture is entirely about one older
# adult's daily life, so nothing in it is truly unrelated. These four
# out-of-domain questions check the retrieval policy (similarity floor plus
# conservative task-only intent filtering), not embedding quality alone.
OUT_OF_DOMAIN_PROBES = (
    "請問台北到高雄的高鐵票價是多少？",
    "幫我把這段程式碼的變數改成駝峰命名。",
    "今天新台幣對美元的匯率是多少？",
    "第二次世界大戰是哪一年結束的？",
)


def _seed_and_query_steps(
    cases: list[dict[str, Any]],
    case_topics: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Every case seeds one memory; multi-step cases also contribute a query."""
    seeds: list[dict[str, Any]] = []
    queries: list[dict[str, Any]] = []
    for case in cases:
        case_id = case["case_id"]
        topic = case_topics.get(case_id)
        if topic is None:
            raise ValueError(f"Case {case_id!r} has no topic annotation")
        steps = [step for step in case["steps"] if step["action"] == "extract"]
        if not steps:
            continue
        seeds.append({"case_id": case_id, "topic": topic, "text": steps[0]["text"]})
        if case["kind"] in QUERY_KINDS and len(steps) > 1:
            queries.append(
                {
                    "case_id": case_id,
                    "kind": case["kind"],
                    "topic": topic,
                    "text": steps[1]["text"],
                }
            )
    return seeds, queries


def _seed_store(
    store: MemoryStore,
    seeds: list[dict[str, Any]],
    *,
    now: datetime,
) -> dict[int, dict[str, Any]]:
    """Insert one active memory per case using the fixture's own sentence."""
    store.initialize(now=now)
    by_row: dict[int, dict[str, Any]] = {}
    for seed in seeds:
        row_id = store.save_memory(
            {
                "type": "fact",
                "content": seed["text"],
                "personalization": {"score": 2, "reason": "fixture seed"},
                "future_relevance": {"score": 2, "reason": "fixture seed"},
                "persistence": {"score": 2, "reason": "fixture seed"},
                "confidence": "high",
                "sensitive": "none",
                "event_time": None,
                "relation": "new",
                "target_memory_id": None,
            },
            6,
            seed["text"],
            now=now,
        )
        by_row[row_id] = seed
    return by_row


def _calibration_pairs(results_root: Path) -> tuple[list[dict], list[dict]]:
    """Recover real LLM-written memory contents from recorded evaluation runs."""
    by_case: dict[tuple[str, str, str], dict[int, dict]] = {}
    for run in sorted(results_root.glob(CALIBRATION_GLOB)):
        for line in run.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if record.get("status") != "ok" or record.get("action") != "extract":
                continue
            key = (run.parent.name, record["case_id"], record["case_kind"])
            by_case.setdefault(key, {})[record["step"]] = record

    positives: list[dict] = []
    pool: list[tuple[str, str]] = []
    for (_run, case_id, kind), steps in by_case.items():
        first = steps.get(1)
        if first is None:
            continue
        contents = [
            row["content"]
            for row in first["snapshot"]["rows"]
            if row["status"] == "active"
        ]
        pool.extend((case_id, content) for content in contents)
        if 2 in steps and kind in QUERY_KINDS:
            positives.extend(
                {
                    "case_id": case_id,
                    "kind": kind,
                    "query": steps[2]["text"],
                    "content": content,
                }
                for content in contents
            )

    seen: set[tuple[str, str]] = set()
    unique_positives = []
    for item in positives:
        key = (item["query"], item["content"])
        if key in seen:
            continue
        seen.add(key)
        unique_positives.append(item)

    negatives = []
    seen_negative: set[tuple[str, str]] = set()
    for item in unique_positives:
        for case_id, content in pool:
            if case_id == item["case_id"]:
                continue
            key = (item["query"], content)
            if key in seen_negative:
                continue
            seen_negative.add(key)
            negatives.append(
                {"query": item["query"], "content": content, "case_id": case_id}
            )
    return unique_positives, negatives


def _score_distribution(
    embedder: MultilingualE5Embedder,
    pairs: list[dict],
) -> tuple[list[float], dict[str, Any]]:
    if not pairs:
        return [], latency_statistics([])
    texts = sorted({pair["query"] for pair in pairs} | {pair["content"] for pair in pairs})
    vectors = embedder.encode(texts, kind=MEMORY_EMBEDDING_KIND)
    index = dict(zip(texts, vectors, strict=True))
    scores = [
        float(np.dot(index[pair["query"]], index[pair["content"]])) for pair in pairs
    ]
    return scores, latency_statistics(scores)


DEFAULT_DISTRACTORS = Path("evaluation/data/memory_distractors.json")


def load_distractors(path: Path | None, count: int) -> list[str]:
    """The first `count` synthetic distractor memories, in file order.

    File order is fixed, so a larger store always contains every distractor of
    a smaller one: the crowding sweep adds memories, it never swaps them.
    """
    if count < 0:
        raise ValueError("distractor_count cannot be negative")
    if count == 0:
        return []
    source = path or DEFAULT_DISTRACTORS
    memories = json.loads(source.read_text(encoding="utf-8"))["memories"]
    if count > len(memories):
        raise ValueError(f"only {len(memories)} distractors available, asked for {count}")
    return list(memories[:count])


def evaluate_memory_retrieval(
    *,
    cases_path: Path = DEFAULT_CASES,
    output_root: Path = Path("evaluation/results"),
    top_k: int = DEFAULT_MEMORY_RELATION_TOP_K,
    min_score: float = DEFAULT_MEMORY_RELATION_MIN_SCORE,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
    device: str | None = None,
    embedder: Any | None = None,
    case_topics: dict[str, str] | None = None,
    probes: tuple[str, ...] = OUT_OF_DOMAIN_PROBES,
    distractors_path: Path | None = None,
    distractor_count: int = 0,
) -> tuple[Path, dict[str, Any]]:
    base_now, cases = load_memory_cases(cases_path)
    seeds, queries = _seed_and_query_steps(cases, case_topics or CASE_TOPICS)
    distractors = load_distractors(distractors_path, distractor_count)
    # Distractors only enlarge the store. The relation cases and their
    # queries are unchanged, so any drop in recall comes from crowding alone.
    seeds = seeds + [
        {"case_id": f"distractor_{index:03d}", "topic": "distractor", "text": text}
        for index, text in enumerate(distractors, start=1)
    ]
    if not queries:
        raise ValueError("The case file contains no update/conflict/duplicate query")

    run_dir = create_run_dir("memory_retrieval", output_root)
    raw_path = run_dir / "raw.jsonl"
    if embedder is None:
        embedder = MultilingualE5Embedder(model_name, device=device)
        embedder.load()
    retriever = MemorySemanticRetriever(embedder, top_k=top_k, min_score=min_score)

    store = MemoryStore(run_dir / "memories.sqlite3")
    by_row = _seed_store(store, seeds, now=base_now)
    with store.transaction() as connection:
        indexed = retriever.backfill(connection, now=base_now)

    write_run_metadata(
        run_dir,
        metric="memory_relation_retrieval",
        configuration={
            "cases_path": str(cases_path.resolve()),
            "seeded_memory_count": len(seeds),
            "distractor_count": len(distractors),
            "distractors_path": (
                str(distractors_path.resolve()) if distractors_path else None
            ),
            "query_count": len(queries),
            "top_k": top_k,
            "min_score": min_score,
            "embedding_model": embedder.model_name,
            "embedding_kind": MEMORY_EMBEDDING_KIND,
            "code_task_intent_guard": True,
            "device": embedder.device,
            "claim": (
                "retrieval-stage check only; no LLM is called and no relation "
                "accuracy is computed"
            ),
        },
    )

    hits = 0
    cross_topic_failures: list[dict[str, Any]] = []
    misses: list[dict[str, Any]] = []
    candidate_counts: list[float] = []
    durations: list[float] = []
    for query in queries:
        started = time.perf_counter()
        with store.transaction() as connection:
            # At the fixture's own clock, like seeding and backfill above: with the wall clock an expiring
            # fixture would silently drop out once that date has passed.
            matches = retriever.search([query["text"]], connection=connection, now=base_now)
        duration_ms = (time.perf_counter() - started) * 1000
        durations.append(duration_ms)
        candidate_counts.append(float(len(matches)))

        retrieved = [
            {
                "memory_id": int(match.memory["id"]),
                "case_id": by_row[int(match.memory["id"])]["case_id"],
                "topic": by_row[int(match.memory["id"])]["topic"],
                "content": match.memory["content"],
                "score": round(match.score, 4),
            }
            for match in matches
        ]
        expected = [item for item in retrieved if item["case_id"] == query["case_id"]]
        cross_topic = [item for item in retrieved if item["topic"] != query["topic"]]
        if expected:
            hits += 1
        else:
            misses.append({**query, "retrieved": retrieved})
        if cross_topic:
            cross_topic_failures.append({**query, "cross_topic": cross_topic})

        append_jsonl(
            raw_path,
            {
                "case_id": query["case_id"],
                "kind": query["kind"],
                "topic": query["topic"],
                "query": query["text"],
                "recorded_at": iso_now(),
                "duration_ms": duration_ms,
                "candidate_count": len(matches),
                "within_top_k": len(matches) <= top_k,
                "expected_memory_retrieved": bool(expected),
                "expected_rank": (
                    retrieved.index(expected[0]) + 1 if expected else None
                ),
                "cross_topic_count": len(cross_topic),
                "retrieved": retrieved,
            },
        )

    probe_results = []
    for probe in probes:
        with store.transaction() as connection:
            matches = retriever.search([probe], connection=connection, now=base_now)
            unfiltered = retriever.search(
                [probe], connection=connection, min_score=-1.0, top_k=len(seeds), now=base_now
            )
        probe_results.append(
            {
                "probe": probe,
                "intent_filtered": is_code_only_request(probe),
                "retrieved_count": len(matches),
                "best_score": (
                    round(max(match.score for match in unfiltered), 4)
                    if unfiltered
                    else None
                ),
            }
        )

    positives, negatives = _calibration_pairs(Path(output_root))
    positive_scores, positive_stats = _score_distribution(embedder, positives)
    negative_scores, negative_stats = _score_distribution(embedder, negatives)
    sweep = [
        {
            "min_score": round(threshold, 2),
            "positive_recall": (
                round(float(np.mean(np.asarray(positive_scores) >= threshold)), 4)
                if positive_scores
                else None
            ),
            "unrelated_pool_kept": (
                round(float(np.mean(np.asarray(negative_scores) >= threshold)), 4)
                if negative_scores
                else None
            ),
        }
        for threshold in np.arange(0.80, 0.95, 0.01)
    ]

    summary = {
        "metric": "memory_relation_retrieval",
        "completed_at": iso_now(),
        "interpretation": (
            "Retrieval-stage check. Seeded memory contents are the fixture's raw "
            "user sentences, not LLM-normalized memory text, and no relation is "
            "decided here. This is not a Memory accuracy estimate."
        ),
        "seeded_memory_count": len(seeds),
        "distractor_count": len(distractors),
        "indexed_memory_count": indexed,
        "query_count": len(queries),
        "top_k": top_k,
        "min_score": min_score,
        "retrieval_hit_count": hits,
        "retrieval_hit_rate": round(hits / len(queries), 4),
        "hit_rate_by_kind": {
            kind: {
                "query_count": sum(item["kind"] == kind for item in queries),
                "misses": sum(item["kind"] == kind for item in misses),
            }
            for kind in sorted({item["kind"] for item in queries})
        },
        "candidate_count": latency_statistics(candidate_counts),
        "candidate_count_within_top_k": all(
            count <= top_k for count in candidate_counts
        ),
        "shortlist_reduction": {
            "seeded_active_memories": len(seeds),
            "max_candidates_sent_to_llm": int(max(candidate_counts)),
            "previous_bounded_window": 50,
        },
        "retrieval_ms": latency_statistics(durations),
        "out_of_domain_probe": {
            "note": (
                "Sanity probes for cosine floor plus task-only code intent guard; four "
                "hand-written out-of-domain questions, not a benchmark."
            ),
            "probe_count": len(probe_results),
            "all_correctly_empty": all(
                item["retrieved_count"] == 0 for item in probe_results
            ),
            "probes": probe_results,
        },
        "failure_cases": {
            "missed_expected_memory": misses,
            "cross_topic_retrieval": cross_topic_failures,
        },
        "threshold_calibration": {
            "source": f"{output_root}/{CALIBRATION_GLOB}",
            "note": (
                "Positives are recorded duplicate/update/conflict pairs with real "
                "LLM-written memory contents. The unrelated pool is built across "
                "cases and still contains topical near-duplicates, so the kept "
                "fraction is an upper bound, not a false-positive rate."
            ),
            "positive_pair_count": len(positives),
            "unrelated_pair_count": len(negatives),
            "positive_score": positive_stats,
            "unrelated_score": negative_stats,
            "sweep": sweep,
        },
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    parser.add_argument("--top-k", type=int, default=DEFAULT_MEMORY_RELATION_TOP_K)
    parser.add_argument(
        "--min-score", type=float, default=DEFAULT_MEMORY_RELATION_MIN_SCORE
    )
    parser.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--device", choices=("mps", "cpu"), default=None)
    parser.add_argument("--distractors", type=Path, default=None)
    parser.add_argument(
        "--distractor-count",
        type=int,
        default=0,
        help="add this many synthetic distractor memories to the store",
    )
    args = parser.parse_args()
    run_dir, summary = evaluate_memory_retrieval(
        cases_path=args.cases,
        output_root=args.output_root,
        top_k=args.top_k,
        min_score=args.min_score,
        model_name=args.embedding_model,
        device=args.device,
        distractors_path=args.distractors,
        distractor_count=args.distractor_count,
    )
    print(f"Results: {run_dir.resolve()}")
    print(
        "Memory relation retrieval: "
        f"{summary['retrieval_hit_count']}/{summary['query_count']} queries "
        f"retrieved the expected memory (retrieval stage only, not accuracy); "
        f"max {summary['shortlist_reduction']['max_candidates_sent_to_llm']} "
        f"candidates from {summary['seeded_memory_count']} active memories."
    )
    print(
        "Out-of-domain probes returned no memory: "
        f"{summary['out_of_domain_probe']['all_correctly_empty']}"
    )
    failed = summary["failure_cases"]["missed_expected_memory"]
    return 0 if not failed and summary["out_of_domain_probe"]["all_correctly_empty"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
