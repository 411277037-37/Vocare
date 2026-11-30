"""Offline metric regressions; never rewrite frozen results or call Groq."""

import json
from pathlib import Path

import pytest

from eval import fig5_request_routing as fig5

ROOT = Path(__file__).resolve().parents[1]


def test_summary_keeps_safety_blocks_separate_from_routing_errors():
    raw_path = ROOT / "eval/results/fig5_request_routing_20261001_130236_rerun_20261001/raw.jsonl"
    records = [json.loads(line) for line in raw_path.read_text(encoding="utf-8").splitlines()]
    frozen = json.loads((raw_path.parent / "summary.json").read_text(encoding="utf-8"))
    summary = fig5._summarize(records)
    for key, value in frozen.items():
        if key != "completed_at":
            assert summary[key] == value, key
    assert summary["routing_evaluated_total"] == 93
    assert summary["routing_correct"] == 88
    assert summary["routing_errors"] == 5
    assert summary["routing_accuracy"] == pytest.approx(88 / 93)
    assert summary["planner_errors"] == 0
    assert "88/93" in fig5._text_summary(summary)


def test_all_blocked_run_has_no_routing_accuracy():
    records = [{
        "case_id": "dev_blocked", "text": "我現在眩暈。", "true_route": "chat",
        "system_outcome": "safety blocked", "router_prediction": None,
        "final_route": None, "safety_blocked": True, "tool_called": False,
        "tool_name": None, "tool_misfire": False, "correct": False,
        "cancel_request": False, "route_guard_applied": False,
        "validation_passed": None, "rate_limit_retries": 0,
        "error_reason": "Safety blocked the utterance.",
    }]
    summary = fig5._summarize(records)
    assert summary["accuracy"] == 0
    assert summary["routing_evaluated_total"] == 0
    assert summary["routing_accuracy"] is None
    assert summary["routing_accuracy_percent"] is None
    assert "N/A" in fig5._text_summary(summary)


def test_failed_closed_rows_remain_in_overall_denominator():
    record = {
        "case_id": "dev_failed", "text": "聊聊天。", "true_route": "chat",
        "system_outcome": "error", "router_prediction": None,
        "final_route": None, "safety_blocked": False, "tool_called": False,
        "tool_name": None, "tool_misfire": False, "correct": False,
        "cancel_request": False, "route_guard_applied": False,
        "validation_passed": False, "rate_limit_retries": 0,
        "error_reason": "Production planner failed closed.",
    }
    summary = fig5._summarize([record])
    assert summary["total"] == summary["planner_errors"] == 1
    assert summary["correct"] == 0
    assert summary["validation_failed"] == 1
    assert summary["routing_evaluated_total"] == 0
    assert sum(sum(row.values()) for row in summary["confusion_matrix"].values()) == 0


def test_empty_run_cannot_produce_an_accuracy():
    with pytest.raises(ValueError):
        fig5._summarize([])


def test_provenance_includes_production_prompts():
    assert Path("app/agent/prompts.py") in fig5.PRODUCTION_SOURCES
