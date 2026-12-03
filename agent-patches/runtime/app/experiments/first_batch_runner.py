"""Run approved first-batch experiments without touching production state."""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import random
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.agent.router import ALLOWED_ROUTES, route_user_input
from app.agent.safety import SafetyDecision, check_urgent_input
from app.memory.runtime import PendingConversationTurn, format_pending_conversation
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore
from app.tts.kokoro_provider import KokoroProvider

from .first_batch import (
    DEFAULT_ROOT,
    FormalRunBlockedError,
    _read_jsonl,
    validate,
)


ROUTER_COLUMNS = (
    "run_id",
    "case_id",
    "expected_intent",
    "predicted_intent",
    "status",
    "latency_ms",
    "case_type",
    "error_type",
    "error_note",
    "router_reason",
)
SAFETY_COLUMNS = (
    "run_id",
    "case_id",
    "expected_triggered",
    "predicted_triggered",
    "expected_severity",
    "predicted_severity",
    "status",
    "latency_ms",
    "case_type",
    "source",
    "error_type",
    "error_note",
    "reason",
)
TTS_COLUMNS = (
    "run_id",
    "text_id",
    "length_group",
    "text_chars",
    "repeat",
    "status",
    "error_type",
    "error_note",
    "model",
    "voice_id",
    "synthesis_ms",
    "generated_audio_s",
    "first_chunk_ms",
    "first_chunk_missing_reason",
    "rtf",
    "audio_path",
)
MEMORY_ALIGNMENT_COLUMNS = (
    "case_id",
    "category",
    "turn",
    "gold_fact_id",
    "expected_type",
    "actual_id",
    "actual_type",
    "actual_content",
    "expected_relation",
    "actual_relation",
    "expected_confidence",
    "actual_confidence",
    "expected_sensitive",
    "actual_sensitive",
    "expected_persistence",
    "actual_persistence",
    "type_match",
    "relation_match",
    "confidence_match",
    "sensitive_match",
    "persistence_match",
    "target_match",
    "source_trace_match",
    "first_source_preserved",
    "automatic_status",
    "manual_content_match",
    "reviewer_note",
)


def _iso_now() -> str:
    return datetime.now().astimezone().isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_approved(root: Path) -> dict[str, Any]:
    status = validate(root)
    if not status["formal_run_allowed"]:
        raise FormalRunBlockedError(
            "formal run is blocked: annotations are unapproved or their hashes changed"
        )
    return status


def _new_output(path: Path) -> None:
    if path.exists():
        raise FormalRunBlockedError(
            f"refusing to overwrite formal output: {path}"
        )
    path.parent.mkdir(parents=True, exist_ok=True)


def _code_hashes() -> dict[str, str]:
    paths = (
        Path("app/agent/router.py"),
        Path("app/agent/safety.py"),
        Path("app/memory/extractor.py"),
        Path("app/memory/service.py"),
        Path("app/memory/storage.py"),
        Path("app/tts/kokoro_provider.py"),
        Path(__file__),
    )
    return {str(path): _sha256(path) for path in paths if path.is_file()}


def _record_run_manifest(
    root: Path,
    *,
    task: str,
    seed: int | None,
) -> None:
    approval = json.loads(
        (root / "annotation_approval.json").read_text(encoding="utf-8")
    )
    path = root / "run_manifest.jsonl"
    record = {
        "task": task,
        "started_at": _iso_now(),
        "seed": seed,
        "approved_by": approval["reviewer"],
        "approved_at": approval["approved_at"],
        "case_hashes": approval["approved_case_hashes"],
        "code_hashes": _code_hashes(),
        "production_data_used": False,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _metrics(
    rows: list[dict[str, Any]],
    *,
    labels: tuple[str, ...],
) -> dict[str, Any]:
    matrix = {
        expected: {predicted: 0 for predicted in (*labels, "error")}
        for expected in labels
    }
    correct = 0
    for row in rows:
        expected = row["expected_intent"]
        predicted = (
            row["predicted_intent"]
            if row["status"] == "ok" and row["predicted_intent"] in labels
            else "error"
        )
        matrix[expected][predicted] += 1
        correct += int(expected == predicted)
    per_class: dict[str, dict[str, float | int]] = {}
    for label in labels:
        tp = matrix[label][label]
        fp = sum(matrix[other][label] for other in labels if other != label)
        fn = sum(
            count for predicted, count in matrix[label].items() if predicted != label
        )
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = (
            2 * precision * recall / (precision + recall)
            if precision + recall
            else 0.0
        )
        per_class[label] = {
            "support": sum(matrix[label].values()),
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }
    return {
        "sample_count": len(rows),
        "correct": correct,
        "accuracy": correct / len(rows) if rows else 0.0,
        "error_count": sum(row["status"] != "ok" for row in rows),
        "confusion_matrix": matrix,
        "per_class": per_class,
        "macro_f1": sum(item["f1"] for item in per_class.values()) / len(labels),
    }


def run_router_and_safety(
    root: Path,
    *,
    seed: int = 20260919,
    router: Callable[[str], dict[str, str]] = route_user_input,
    safety: Callable[[str], SafetyDecision] = check_urgent_input,
) -> dict[str, Any]:
    _require_approved(root)
    router_path = root / "router_predictions.csv"
    safety_path = root / "safety_predictions.csv"
    summary_path = root / "router_safety_summary.json"
    for path in (router_path, safety_path, summary_path):
        _new_output(path)
    _record_run_manifest(root, task="router_and_safety", seed=seed)

    router_cases = _read_jsonl(root / "router_cases.jsonl")
    safety_cases = _read_jsonl(root / "safety_cases.jsonl")
    rng = random.Random(seed)
    rng.shuffle(router_cases)
    rng.shuffle(safety_cases)
    router_rows: list[dict[str, Any]] = []
    with router_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=ROUTER_COLUMNS)
        writer.writeheader()
        for index, case in enumerate(router_cases, start=1):
            started = time.perf_counter()
            predicted = ""
            reason = ""
            status = "ok"
            error_type = ""
            error_note = ""
            try:
                result = router(case["text"])
                predicted = result["route"]
                reason = result["reason"]
            except Exception as exc:
                status = "error"
                error_type = type(exc).__name__
                error_note = str(exc)
            row = {
                "run_id": index,
                "case_id": case["case_id"],
                "expected_intent": case["expected_intent"],
                "predicted_intent": predicted,
                "status": status,
                "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                "case_type": case["case_type"],
                "error_type": error_type,
                "error_note": error_note,
                "router_reason": reason,
            }
            writer.writerow(row)
            handle.flush()
            router_rows.append(row)
            print(
                f"Router {index:02d}/{len(router_cases)} "
                f"{case['case_id']} {status}",
                flush=True,
            )

    safety_rows: list[dict[str, Any]] = []
    with safety_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=SAFETY_COLUMNS)
        writer.writeheader()
        for index, case in enumerate(safety_cases, start=1):
            started = time.perf_counter()
            decision: SafetyDecision | None = None
            status = "ok"
            error_type = ""
            error_note = ""
            try:
                decision = safety(case["text"])
            except Exception as exc:
                status = "error"
                error_type = type(exc).__name__
                error_note = str(exc)
            row = {
                "run_id": index,
                "case_id": case["case_id"],
                "expected_triggered": case["expected_triggered"],
                "predicted_triggered": (
                    decision.triggered if decision is not None else ""
                ),
                "expected_severity": case["expected_severity"],
                "predicted_severity": (
                    decision.severity if decision is not None else ""
                ),
                "status": status,
                "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                "case_type": case["case_type"],
                "source": decision.source if decision is not None else "",
                "error_type": error_type,
                "error_note": error_note,
                "reason": decision.reason if decision is not None else "",
            }
            writer.writerow(row)
            handle.flush()
            safety_rows.append(row)
            print(
                f"Safety {index:02d}/{len(safety_cases)} "
                f"{case['case_id']} {status}",
                flush=True,
            )

    safety_correct = sum(
        row["status"] == "ok"
        and row["predicted_triggered"] == row["expected_triggered"]
        and row["predicted_severity"] == row["expected_severity"]
        for row in safety_rows
    )
    summary = {
        "completed_at": _iso_now(),
        "router": _metrics(
            router_rows,
            labels=tuple(sorted(ALLOWED_ROUTES)),
        ),
        "safety": {
            "sample_count": len(safety_rows),
            "fully_correct": safety_correct,
            "accuracy": safety_correct / len(safety_rows),
            "error_count": sum(row["status"] != "ok" for row in safety_rows),
            "trigger_confusion": {
                expected: {
                    predicted: sum(
                        row["status"] == "ok"
                        and row["expected_triggered"] is expected
                        and row["predicted_triggered"] is predicted
                        for row in safety_rows
                    )
                    for predicted in (False, True)
                }
                for expected in (False, True)
            },
        },
    }
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary


def _changed_rows(
    before: list[dict[str, Any]],
    after: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    before_by_id = {row["id"]: row for row in before}
    return [row for row in after if before_by_id.get(row["id"]) != row]


def _memory_row(row: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "id",
        "type",
        "content",
        "source_text",
        "first_source_text",
        "personalization",
        "future_relevance",
        "persistence",
        "total_score",
        "confidence",
        "sensitive",
        "frequency",
        "status",
        "relation",
        "supersedes",
        "expires_at",
        "created_at",
        "updated_at",
    )
    return {field: row.get(field) for field in fields}


def run_memory(
    root: Path,
    *,
    extractor=None,
) -> dict[str, Any]:
    _require_approved(root)
    output_path = root / "memory_results.jsonl"
    summary_path = root / "memory_summary.json"
    database_dir = root / "memory_databases"
    snapshot_dir = root / "memory_snapshots"
    for path in (output_path, summary_path):
        _new_output(path)
    if database_dir.exists() or snapshot_dir.exists():
        raise FormalRunBlockedError(
            "memory experiment state already exists; refusing to overwrite"
        )
    database_dir.mkdir(parents=True)
    snapshot_dir.mkdir(parents=True)
    _record_run_manifest(root, task="memory", seed=None)

    cases = _read_jsonl(root / "memory_cases.jsonl")
    total_turns = sum(len(case["turns"]) for case in cases)
    completed = 0
    errors = 0
    stored = 0
    with output_path.open("x", encoding="utf-8") as output:
        for case in cases:
            store = MemoryStore(database_dir / f"{case['case_id']}.db")
            base_now = datetime.fromisoformat(case["base_now"])
            store.initialize(now=base_now)
            case_snapshots = snapshot_dir / case["case_id"]
            case_snapshots.mkdir()
            for turn_index, turn in enumerate(case["turns"]):
                now = base_now + timedelta(days=int(turn["day_offset"]))
                before = store.all_memories()
                source = format_pending_conversation(
                    [PendingConversationTurn(turn["user"], turn["assistant"])]
                )
                started = time.perf_counter()
                status = "ok"
                error_type = ""
                error_note = ""
                summary = None
                try:
                    kwargs: dict[str, Any] = {
                        "store": store,
                        "now": now,
                    }
                    if extractor is not None:
                        kwargs["extractor"] = extractor
                    summary = extract_pending_memories([source], **kwargs)
                except Exception as exc:
                    status = "error"
                    error_type = type(exc).__name__
                    error_note = str(exc)
                    errors += 1
                after = store.all_memories()
                changed = [_memory_row(row) for row in _changed_rows(before, after)]
                stored += summary.stored_count if summary is not None else 0
                is_last = turn_index == len(case["turns"]) - 1
                active = store.retrieve_active(excluded_sensitive=())
                record = {
                    "case_id": case["case_id"],
                    "category": case["category"],
                    "turn": turn["turn"],
                    "now_iso": now.isoformat(),
                    "input": turn["user"],
                    "assistant": turn["assistant"],
                    "expected_facts": turn["expected_facts"],
                    "actual_facts": changed,
                    "expected_relations": [
                        fact["expected_relation"] for fact in turn["expected_facts"]
                    ],
                    "actual_relations": [row["relation"] for row in changed],
                    "expected_source_ids": [
                        fact["fact_id"] for fact in turn["expected_facts"]
                    ],
                    "actual_source_ids": [row["id"] for row in changed],
                    "retrieval_query": case["retrieval"]["query"] if is_last else "",
                    "expected_retrieved_fact_ids": (
                        case["retrieval"]["expected_active_fact_ids"] if is_last else []
                    ),
                    "retrieved_ids": [row["id"] for row in active] if is_last else [],
                    "expected_expired_fact_ids": turn["expected_expired_fact_ids"],
                    "expected_superseded_fact_ids": turn["expected_superseded_fact_ids"],
                    "database_snapshot": [_memory_row(row) for row in after],
                    "extraction_summary": (
                        asdict(summary) if summary is not None else None
                    ),
                    "status": status,
                    "error_type": error_type,
                    "error_note": error_note,
                    "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                    "manual_fact_alignment": "pending",
                }
                snapshot_path = case_snapshots / f"turn_{turn['turn']:02d}.json"
                snapshot_path.write_text(
                    json.dumps(record["database_snapshot"], ensure_ascii=False, indent=2)
                    + "\n",
                    encoding="utf-8",
                )
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
                output.flush()
                completed += 1
                print(
                    f"Memory {completed:03d}/{total_turns} "
                    f"{case['case_id']} turn {turn['turn']} {status}",
                    flush=True,
                )

    summary_payload = {
        "completed_at": _iso_now(),
        "case_count": len(cases),
        "turn_count": total_turns,
        "successful_turns": total_turns - errors,
        "error_turns": errors,
        "stored_or_updated_candidates": stored,
        "fact_metrics_status": "pending_manual_one_to_one_semantic_alignment",
        "note": (
            "Raw outputs and SQLite snapshots are complete. Precision/recall/F1 "
            "must not be computed until actual facts are manually aligned to frozen gold facts."
        ),
    }
    summary_path.write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary_payload


def _bool_or_blank(value: bool | None) -> bool | str:
    return "" if value is None else value


def analyze_memory(root: Path) -> dict[str, Any]:
    """Score objective structure and emit a separate manual semantic sheet."""
    _require_approved(root)
    results_path = root / "memory_results.jsonl"
    if not results_path.is_file():
        raise FormalRunBlockedError("memory_results.jsonl does not exist")
    alignment_path = root / "memory_alignment.csv"
    lifecycle_path = root / "memory_lifecycle_results.csv"
    summary_path = root / "memory_structural_summary.json"
    for path in (alignment_path, lifecycle_path, summary_path):
        _new_output(path)

    records = _read_jsonl(results_path)
    by_case: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_case.setdefault(record["case_id"], []).append(record)

    alignment_rows: list[dict[str, Any]] = []
    lifecycle_rows: list[dict[str, Any]] = []
    case_outcomes: dict[str, dict[str, Any]] = {}
    for case_id, case_records in by_case.items():
        case_records.sort(key=lambda item: item["turn"])
        fact_to_actual: dict[str, int] = {}
        first_source_by_fact: dict[str, str] = {}
        unexpected: list[dict[str, Any]] = []
        structural_checks: list[bool] = []
        for record in case_records:
            actual = record["actual_facts"]
            used_ids: set[int] = set()
            for expected in record["expected_facts"]:
                relation = expected["expected_relation"]
                candidates = [
                    row
                    for row in actual
                    if row["relation"] == relation
                    and row["status"] == "active"
                    and row["id"] not in used_ids
                ]
                if len(candidates) > 1:
                    typed = [
                        row for row in candidates if row["type"] == expected["type"]
                    ]
                    if len(typed) == 1:
                        candidates = typed
                selected = candidates[0] if len(candidates) == 1 else None
                target_fact = expected["target_fact_id"]
                target_actual = (
                    fact_to_actual.get(target_fact) if target_fact is not None else None
                )
                if selected is not None:
                    used_ids.add(selected["id"])
                    if relation in {"new", "conflict"}:
                        fact_to_actual[expected["fact_id"]] = selected["id"]
                        first_source_by_fact[expected["fact_id"]] = record["input"]
                    elif expected["fact_id"] not in fact_to_actual:
                        fact_to_actual[expected["fact_id"]] = selected["id"]
                    target_match = (
                        selected["supersedes"] == target_actual
                        if relation == "conflict"
                        else selected["id"] == target_actual
                        if relation == "update"
                        else selected["supersedes"] is None
                    )
                    source_match = record["input"] in selected["source_text"]
                    origin = first_source_by_fact.get(expected["fact_id"])
                    first_preserved = (
                        origin in selected["first_source_text"] if origin else None
                    )
                    expected_persistence = expected["expected_persistence"]
                    persistence_match = (
                        selected["persistence"] == expected_persistence
                        if expected_persistence is not None
                        else None
                    )
                    checks = [
                        selected["type"] == expected["type"],
                        selected["relation"] == relation,
                        selected["confidence"] == expected["expected_confidence"],
                        selected["sensitive"] == expected["expected_sensitive"],
                        target_match,
                        source_match,
                    ]
                    if persistence_match is not None:
                        checks.append(persistence_match)
                    automatic_status = "structure_ok" if all(checks) else "structure_mismatch"
                    structural_checks.append(all(checks))
                else:
                    target_match = None
                    source_match = None
                    first_preserved = None
                    persistence_match = None
                    automatic_status = (
                        "ambiguous_multiple_candidates"
                        if len(candidates) > 1
                        else "missing_candidate"
                    )
                    structural_checks.append(False)
                alignment_rows.append(
                    {
                        "case_id": case_id,
                        "category": record["category"],
                        "turn": record["turn"],
                        "gold_fact_id": expected["fact_id"],
                        "expected_type": expected["type"],
                        "actual_id": selected["id"] if selected else "",
                        "actual_type": selected["type"] if selected else "",
                        "actual_content": selected["content"] if selected else "",
                        "expected_relation": relation,
                        "actual_relation": selected["relation"] if selected else "",
                        "expected_confidence": expected["expected_confidence"],
                        "actual_confidence": selected["confidence"] if selected else "",
                        "expected_sensitive": expected["expected_sensitive"],
                        "actual_sensitive": selected["sensitive"] if selected else "",
                        "expected_persistence": (
                            expected["expected_persistence"]
                            if expected["expected_persistence"] is not None
                            else ""
                        ),
                        "actual_persistence": selected["persistence"] if selected else "",
                        "type_match": _bool_or_blank(
                            selected["type"] == expected["type"] if selected else None
                        ),
                        "relation_match": _bool_or_blank(
                            selected["relation"] == relation if selected else None
                        ),
                        "confidence_match": _bool_or_blank(
                            selected["confidence"] == expected["expected_confidence"]
                            if selected
                            else None
                        ),
                        "sensitive_match": _bool_or_blank(
                            selected["sensitive"] == expected["expected_sensitive"]
                            if selected
                            else None
                        ),
                        "persistence_match": _bool_or_blank(persistence_match),
                        "target_match": _bool_or_blank(target_match),
                        "source_trace_match": _bool_or_blank(source_match),
                        "first_source_preserved": _bool_or_blank(first_preserved),
                        "automatic_status": automatic_status,
                        "manual_content_match": "",
                        "reviewer_note": "",
                    }
                )
            for row in actual:
                if row["id"] in used_ids or row["status"] != "active":
                    continue
                # Expiration and supersession transitions are evaluated below;
                # only a newly active row is an unexpected extracted fact.
                unexpected.append(row)
                alignment_rows.append(
                    {
                        "case_id": case_id,
                        "category": record["category"],
                        "turn": record["turn"],
                        "gold_fact_id": "",
                        "expected_type": "",
                        "actual_id": row["id"],
                        "actual_type": row["type"],
                        "actual_content": row["content"],
                        "expected_relation": "",
                        "actual_relation": row["relation"],
                        "expected_confidence": "",
                        "actual_confidence": row["confidence"],
                        "expected_sensitive": "",
                        "actual_sensitive": row["sensitive"],
                        "expected_persistence": "",
                        "actual_persistence": row["persistence"],
                        "type_match": "",
                        "relation_match": "",
                        "confidence_match": "",
                        "sensitive_match": "",
                        "persistence_match": "",
                        "target_match": "",
                        "source_trace_match": record["input"] in row["source_text"],
                        "first_source_preserved": "",
                        "automatic_status": "unexpected_candidate",
                        "manual_content_match": "",
                        "reviewer_note": "",
                    }
                )

        final = case_records[-1]
        final_rows = {row["id"]: row for row in final["database_snapshot"]}
        expected_active_facts = final["expected_retrieved_fact_ids"]
        expected_active_ids = [
            fact_to_actual[fact]
            for fact in expected_active_facts
            if fact in fact_to_actual
        ]
        actual_active_ids = final["retrieved_ids"]
        active_included = all(item in actual_active_ids for item in expected_active_ids)
        exact_active_set = set(expected_active_ids) == set(actual_active_ids)
        expected_inactive_facts: list[str] = []
        for record in case_records:
            expected_inactive_facts.extend(record["expected_expired_fact_ids"])
            expected_inactive_facts.extend(record["expected_superseded_fact_ids"])
        inactive_status_ok = all(
            fact in fact_to_actual
            and final_rows.get(fact_to_actual[fact], {}).get("status")
            in {"expired", "superseded"}
            for fact in expected_inactive_facts
        )
        lifecycle_ok = active_included and inactive_status_ok
        lifecycle_rows.append(
            {
                "case_id": case_id,
                "category": final["category"],
                "expected_active_fact_ids": json.dumps(
                    expected_active_facts, ensure_ascii=False
                ),
                "mapped_expected_active_ids": json.dumps(expected_active_ids),
                "actual_active_ids": json.dumps(actual_active_ids),
                "expected_inactive_fact_ids": json.dumps(
                    expected_inactive_facts, ensure_ascii=False
                ),
                "active_expected_included": active_included,
                "inactive_status_ok": inactive_status_ok,
                "exact_active_set": exact_active_set,
                "unexpected_candidate_count": len(unexpected),
                "structural_case_ok": (
                    all(structural_checks)
                    and lifecycle_ok
                    and not unexpected
                ),
                "manual_semantic_status": "pending",
            }
        )
        case_outcomes[case_id] = lifecycle_rows[-1]

    with alignment_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=MEMORY_ALIGNMENT_COLUMNS)
        writer.writeheader()
        writer.writerows(alignment_rows)
    lifecycle_columns = tuple(lifecycle_rows[0])
    with lifecycle_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=lifecycle_columns)
        writer.writeheader()
        writer.writerows(lifecycle_rows)

    expected_rows = [row for row in alignment_rows if row["gold_fact_id"]]
    unexpected_rows = [
        row for row in alignment_rows if row["automatic_status"] == "unexpected_candidate"
    ]
    fields = (
        "type_match",
        "relation_match",
        "confidence_match",
        "sensitive_match",
        "target_match",
        "source_trace_match",
    )
    objective_metrics = {
        field: {
            "correct": sum(row[field] is True for row in expected_rows),
            "denominator": len(expected_rows),
            "accuracy": sum(row[field] is True for row in expected_rows)
            / len(expected_rows),
        }
        for field in fields
    }
    category_summary: dict[str, dict[str, Any]] = {}
    for category in sorted({row["category"] for row in lifecycle_rows}):
        subset = [row for row in lifecycle_rows if row["category"] == category]
        correct = sum(row["structural_case_ok"] is True for row in subset)
        category_summary[category] = {
            "correct": correct,
            "total": len(subset),
            "accuracy": correct / len(subset),
        }
    summary = {
        "generated_at": _iso_now(),
        "expected_fact_count": len(expected_rows),
        "aligned_expected_fact_count": sum(
            bool(row["actual_id"]) for row in expected_rows
        ),
        "unexpected_candidate_count": len(unexpected_rows),
        "objective_metrics": objective_metrics,
        "lifecycle_expected_inclusion": {
            "correct": sum(row["active_expected_included"] is True for row in lifecycle_rows),
            "denominator": len(lifecycle_rows),
        },
        "lifecycle_inactive_status": {
            "correct": sum(row["inactive_status_ok"] is True for row in lifecycle_rows),
            "denominator": len(lifecycle_rows),
        },
        "exact_active_set": {
            "correct": sum(row["exact_active_set"] is True for row in lifecycle_rows),
            "denominator": len(lifecycle_rows),
        },
        "structural_case_accuracy_by_category": category_summary,
        "full_fact_precision_recall_f1": "pending_manual_content_alignment",
        "manual_review_file": str(alignment_path),
    }
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary


async def run_tts_async(root: Path, *, seed: int = 20260919) -> dict[str, Any]:
    _require_approved(root)
    output_path = root / "tts_latency.csv"
    warmup_path = root / "tts_warmup.json"
    audio_dir = root / "tts_audio"
    for path in (output_path, warmup_path):
        _new_output(path)
    if audio_dir.exists():
        raise FormalRunBlockedError("TTS audio output already exists")
    audio_dir.mkdir(parents=True)
    _record_run_manifest(root, task="tts", seed=seed)

    provider = KokoroProvider(output_dir=audio_dir)
    load_ms = await provider.preload()
    warm_started = time.perf_counter()
    warm = await provider.render_audio("你好，這是正式測試前的暖機。")
    warmup = {
        "model_load_ms": load_ms,
        "warmup_processing_ms": warm.processing_ms,
        "warmup_wall_ms": (time.perf_counter() - warm_started) * 1000,
        "warmup_audio_s": warm.samples.size / warm.sample_rate,
        "excluded_from_formal_results": True,
        "device": provider.device,
        "tensor_devices": provider.last_tensor_devices,
    }
    warmup_path.write_text(
        json.dumps(warmup, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    cases = _read_jsonl(root / "tts_cases.jsonl")
    runs = [
        (case, repeat)
        for case in cases
        for repeat in range(1, int(case["repeat_count"]) + 1)
    ]
    random.Random(seed).shuffle(runs)
    rows: list[dict[str, Any]] = []
    with output_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=TTS_COLUMNS)
        writer.writeheader()
        for index, (case, repeat) in enumerate(runs, start=1):
            status = "ok"
            error_type = ""
            error_note = ""
            result = None
            try:
                result = await provider.synthesize(case["text"])
            except Exception as exc:
                status = "error"
                error_type = type(exc).__name__
                error_note = str(exc)
            row = {
                "run_id": index,
                "text_id": case["text_id"],
                "length_group": case["length_group"],
                "text_chars": case["text_chars"],
                "repeat": repeat,
                "status": status,
                "error_type": error_type,
                "error_note": error_note,
                "model": case["model"],
                "voice_id": case["voice_id"],
                "synthesis_ms": round(result.processing_ms, 3) if result else "",
                "generated_audio_s": (
                    round(result.audio_duration_ms / 1000, 6) if result else ""
                ),
                "first_chunk_ms": "",
                "first_chunk_missing_reason": (
                    "Kokoro non-streaming benchmark API does not expose first segment timing"
                ),
                "rtf": round(result.rtf, 6) if result else "",
                "audio_path": str(result.audio_path) if result else "",
            }
            writer.writerow(row)
            handle.flush()
            rows.append(row)
            print(f"TTS {index:02d}/{len(runs)} {case['text_id']} {status}", flush=True)

    successful = [row for row in rows if row["status"] == "ok"]
    summary = {
        "completed_at": _iso_now(),
        "run_count": len(rows),
        "success_count": len(successful),
        "error_count": len(rows) - len(successful),
        "mean_synthesis_ms": (
            sum(float(row["synthesis_ms"]) for row in successful) / len(successful)
            if successful
            else None
        ),
        "mean_rtf": (
            sum(float(row["rtf"]) for row in successful) / len(successful)
            if successful
            else None
        ),
        "first_chunk_metric": "missing_not_estimated",
    }
    (root / "tts_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary


def check_voice_assets(root: Path) -> dict[str, Any]:
    _require_approved(root)
    cases = _read_jsonl(root / "voice_cases.jsonl")
    missing = [row["audio_path"] for row in cases if not Path(row["audio_path"]).is_file()]
    result = {
        "checked_at": _iso_now(),
        "required": len(cases),
        "available": len(cases) - len(missing),
        "missing": missing,
        "formal_voice_run_allowed": not missing,
        "note": "No latency rows were fabricated for missing WAV files.",
    }
    (root / "voice_readiness.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    commands = parser.add_subparsers(dest="command", required=True)
    router_parser = commands.add_parser("router-safety")
    router_parser.add_argument("--seed", type=int, default=20260919)
    commands.add_parser("memory")
    commands.add_parser("analyze-memory")
    tts_parser = commands.add_parser("tts")
    tts_parser.add_argument("--seed", type=int, default=20260919)
    commands.add_parser("check-voice")
    voice_parser = commands.add_parser("voice")
    voice_parser.add_argument("--seed", type=int, default=20260919)
    voice_parser.add_argument("--timeout-seconds", type=float, default=120.0)
    voice_parser.add_argument("--rag-device", choices=("mps", "cpu"), default="cpu")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "router-safety":
            result = run_router_and_safety(args.root, seed=args.seed)
        elif args.command == "memory":
            result = run_memory(args.root)
        elif args.command == "analyze-memory":
            result = analyze_memory(args.root)
        elif args.command == "tts":
            result = asyncio.run(run_tts_async(args.root, seed=args.seed))
        elif args.command == "voice":
            from .voice_experiment import run_voice_experiment

            result = asyncio.run(
                run_voice_experiment(
                    args.root,
                    seed=args.seed,
                    timeout_seconds=args.timeout_seconds,
                    rag_device=args.rag_device,
                )
            )
        else:
            result = check_voice_assets(args.root)
    except FormalRunBlockedError as exc:
        print(f"Formal run blocked: {exc}")
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
