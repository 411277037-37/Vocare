from __future__ import annotations

import json
from pathlib import Path

from evaluation.planner_paired import evaluate_planner_paired


def _plan(*, mode: str, api_calls: int) -> dict:
    return {
        "status": "ready",
        "safety": {"triggered": False},
        "route": "chat",
        "decision": {
            "use_memory": True,
            "use_health_state": False,
            "use_rag": False,
            "tool": None,
        },
        "planning_mode": mode,
        "api_call_count": api_calls,
    }


def test_paired_planner_evaluation_persists_raw_and_summary(tmp_path: Path) -> None:
    run_dir, summary = evaluate_planner_paired(
        pairs=2,
        warmup_pairs=0,
        output_root=tmp_path,
        legacy_planner=lambda _text: _plan(mode="legacy", api_calls=3),
        unified_planner=lambda _text: _plan(mode="unified_llm", api_calls=1),
    )

    records = [
        json.loads(line)
        for line in (run_dir / "raw.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(records) == 4
    assert {record["method"] for record in records} == {"legacy", "unified"}
    assert summary["complete_pairs"] == 2
    assert summary["errors"] == 0
    assert summary["plan_agreement"]["matching_pairs"] == 2
    assert (run_dir / "config.json").is_file()
    assert (run_dir / "summary.json").is_file()
