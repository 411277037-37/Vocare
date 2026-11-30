"""Paired engineering benchmark for legacy and unified Agent planning.

This is a follow-up engineering comparison, not part of the frozen formal
evaluation.  It alternates execution order so one method is not always helped
or hurt by transient network conditions.
"""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from app.agent.decision import decide_agent_action
from app.agent.router import route_user_input
from app.agent.safety import check_urgent_input
from app.agent.service import build_agent_plan
from app.agent.unified_planner import build_unified_agent_plan
from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider

from .common import (
    append_jsonl,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)


DEFAULT_TEXT = "你好，今天心情不錯，想聊聊天。"


def _plan_signature(plan: dict[str, Any]) -> dict[str, Any]:
    decision = plan.get("decision") or {}
    safety = plan.get("safety") or {}
    return {
        "status": plan.get("status"),
        "safety_triggered": safety.get("triggered"),
        "route": plan.get("route"),
        "use_memory": decision.get("use_memory"),
        "use_health_state": decision.get("use_health_state"),
        "use_rag": decision.get("use_rag"),
        "tool": decision.get("tool"),
    }


def _measure(
    method: str,
    planner: Callable[[str], dict[str, Any]],
    text: str,
    pair_index: int,
    order_index: int,
    *,
    warmup: bool,
) -> dict[str, Any]:
    started = time.perf_counter()
    record: dict[str, Any] = {
        "pair_index": pair_index,
        "method": method,
        "order_index": order_index,
        "warmup": warmup,
        "text": text,
        "recorded_at": iso_now(),
        "started_at_perf_counter": started,
        "status": "ok",
    }
    try:
        plan = planner(text)
        completed = time.perf_counter()
        record.update(
            {
                "completed_at_perf_counter": completed,
                "latency_ms": (completed - started) * 1000,
                "plan": _plan_signature(plan),
                "reported_api_call_count": plan.get("api_call_count"),
            }
        )
    except Exception as exc:
        completed = time.perf_counter()
        record.update(
            {
                "status": "error",
                "completed_at_perf_counter": completed,
                "latency_ms": (completed - started) * 1000,
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
        )
    return record


def evaluate_planner_paired(
    *,
    text: str = DEFAULT_TEXT,
    pairs: int = 3,
    warmup_pairs: int = 1,
    output_root: Path = Path("evaluation/results"),
    model: str = DEFAULT_MODEL,
    legacy_planner: Callable[[str], dict[str, Any]] | None = None,
    unified_planner: Callable[[str], dict[str, Any]] | None = None,
) -> tuple[Path, dict[str, Any]]:
    if not text.strip():
        raise ValueError("text cannot be blank")
    if pairs < 1:
        raise ValueError("pairs must be at least 1")
    if warmup_pairs < 0:
        raise ValueError("warmup_pairs cannot be negative")

    if legacy_planner is None or unified_planner is None:
        load_groq_env()
        provider = GroqLLMProvider(model=model)
        client = provider.sync_client()

        def real_legacy_planner(user_text: str) -> dict[str, Any]:
            return build_agent_plan(
                user_text,
                safety_checker=lambda value: check_urgent_input(
                    value, client=client, model=model, max_attempts=1
                ),
                router=lambda value: route_user_input(
                    value, client=client, model=model, max_attempts=1
                ),
                decider=lambda value, route: decide_agent_action(
                    value,
                    route,
                    client=client,
                    model=model,
                    max_attempts=1,
                ),
            )

        def real_unified_planner(user_text: str) -> dict[str, Any]:
            return build_unified_agent_plan(
                user_text,
                client=client,
                model=model,
                max_attempts=1,
            )

        legacy_planner = legacy_planner or real_legacy_planner
        unified_planner = unified_planner or real_unified_planner

    run_dir = create_run_dir("planner_paired", output_root)
    raw_path = run_dir / "raw.jsonl"
    write_run_metadata(
        run_dir,
        metric="paired_agent_planning_latency",
        configuration={
            "comparison_type": "follow-up engineering comparison",
            "text": text,
            "pairs": pairs,
            "warmup_pairs": warmup_pairs,
            "model": model,
            "execution": "paired and alternating order",
            "legacy_expected_api_calls": 3,
            "unified_expected_api_calls": 1,
            "max_attempts_per_api_call": 1,
        },
    )

    measured: list[dict[str, Any]] = []
    total_pairs = warmup_pairs + pairs
    for pair_index in range(1, total_pairs + 1):
        warmup = pair_index <= warmup_pairs
        measured_index = pair_index - warmup_pairs
        legacy_first = pair_index % 2 == 1
        methods = (
            (("legacy", legacy_planner), ("unified", unified_planner))
            if legacy_first
            else (("unified", unified_planner), ("legacy", legacy_planner))
        )
        pair_records = [
            _measure(
                method,
                planner,
                text,
                measured_index if not warmup else pair_index - warmup_pairs,
                order_index,
                warmup=warmup,
            )
            for order_index, (method, planner) in enumerate(methods, start=1)
        ]
        successful = [record for record in pair_records if record["status"] == "ok"]
        agreement = (
            len(successful) == 2
            and successful[0].get("plan") == successful[1].get("plan")
        )
        for record in pair_records:
            record["pair_plan_agreement"] = agreement if len(successful) == 2 else None
            append_jsonl(raw_path, record)
            if not warmup:
                measured.append(record)

    by_method = {
        method: [
            record["latency_ms"]
            for record in measured
            if record["method"] == method and record["status"] == "ok"
        ]
        for method in ("legacy", "unified")
    }
    indexed: dict[int, dict[str, dict[str, Any]]] = {}
    for record in measured:
        indexed.setdefault(record["pair_index"], {})[record["method"]] = record
    complete = [
        pair
        for pair in indexed.values()
        if set(pair) == {"legacy", "unified"}
        and pair["legacy"]["status"] == pair["unified"]["status"] == "ok"
    ]
    differences = [
        pair["unified"]["latency_ms"] - pair["legacy"]["latency_ms"]
        for pair in complete
    ]
    agreements = sum(
        pair["legacy"].get("pair_plan_agreement") is True for pair in complete
    )
    legacy_stats = latency_statistics(by_method["legacy"])
    unified_stats = latency_statistics(by_method["unified"])
    difference_stats = latency_statistics(differences)
    median_reduction_ms = None
    median_reduction_percent = None
    if legacy_stats["median"] is not None and unified_stats["median"] is not None:
        median_reduction_ms = legacy_stats["median"] - unified_stats["median"]
        if legacy_stats["median"]:
            median_reduction_percent = median_reduction_ms / legacy_stats["median"] * 100

    errors = sum(record["status"] == "error" for record in measured)
    summary = {
        "metric": "paired_agent_planning_latency",
        "comparison_type": "follow-up engineering comparison",
        "completed_at": iso_now(),
        "requested_pairs": pairs,
        "complete_pairs": len(complete),
        "errors": errors,
        "legacy_latency_ms": legacy_stats,
        "unified_latency_ms": unified_stats,
        "paired_difference_unified_minus_legacy_ms": difference_stats,
        "median_reduction_ms": median_reduction_ms,
        "median_reduction_percent": median_reduction_percent,
        "paired_median_reduction_ms": (
            -difference_stats["median"]
            if difference_stats["median"] is not None
            else None
        ),
        "plan_agreement": {
            "complete_pairs": len(complete),
            "matching_pairs": agreements,
        },
        "interpretation": (
            "Negative paired differences favor the unified one-call planner. "
            "This small network-dependent engineering run is not a replacement "
            "for the frozen formal evaluation."
        ),
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text", default=DEFAULT_TEXT)
    parser.add_argument("--pairs", type=int, default=3)
    parser.add_argument("--warmup-pairs", type=int, default=1)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    run_dir, summary = evaluate_planner_paired(
        text=args.text,
        pairs=args.pairs,
        warmup_pairs=args.warmup_pairs,
        output_root=args.output_root,
        model=args.model,
    )
    print(f"Results: {run_dir.resolve()}")
    print(f"Complete pairs: {summary['complete_pairs']}/{summary['requested_pairs']}")
    legacy_median = summary["legacy_latency_ms"]["median"]
    unified_median = summary["unified_latency_ms"]["median"]
    reduction = summary["median_reduction_ms"]
    print(
        "Legacy median: "
        + (f"{legacy_median:.1f} ms" if legacy_median is not None else "n/a")
    )
    print(
        "Unified median: "
        + (f"{unified_median:.1f} ms" if unified_median is not None else "n/a")
    )
    print(
        "Difference of method medians: "
        + (f"{reduction:.1f} ms" if reduction is not None else "n/a")
    )
    return 0 if summary["errors"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
