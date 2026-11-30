"""Tests for raw-record retention and formal-run approval gates."""

from __future__ import annotations

import csv
import json

import pytest

from app.agent.safety import SafetyDecision
from app.experiments.first_batch import approve, prepare
from app.experiments.first_batch_runner import (
    FormalRunBlockedError,
    _metrics,
    check_voice_assets,
    run_router_and_safety,
)


def _fake_router(text: str) -> dict[str, str]:
    if "FAIL" in text:
        raise RuntimeError("test failure")
    return {"route": "chat", "reason": "test"}


def _fake_safety(text: str) -> SafetyDecision:
    return SafetyDecision(False, "none", "llm", "test", ())


def test_formal_runner_refuses_unapproved_gold(tmp_path) -> None:
    root = tmp_path / "experiment_results"
    prepare(root)

    with pytest.raises(FormalRunBlockedError, match="blocked"):
        check_voice_assets(root)


def test_router_runner_preserves_all_cases_and_errors(tmp_path) -> None:
    root = tmp_path / "experiment_results"
    prepare(root)
    approve(root, reviewer="tester", confirm_reviewed=True)
    cases_path = root / "router_cases.jsonl"
    rows = cases_path.read_text(encoding="utf-8").splitlines()
    first = json.loads(rows[0])
    first["text"] = "FAIL"
    rows[0] = json.dumps(first, ensure_ascii=False)
    cases_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    # Editing after approval must block the run.
    with pytest.raises(FormalRunBlockedError):
        run_router_and_safety(root, router=_fake_router, safety=_fake_safety)


def test_router_metrics_keep_errors_in_denominator() -> None:
    rows = [
        {
            "expected_intent": "chat",
            "predicted_intent": "chat",
            "status": "ok",
        },
        {
            "expected_intent": "chat",
            "predicted_intent": "",
            "status": "error",
        },
        {
            "expected_intent": "action",
            "predicted_intent": "chat",
            "status": "ok",
        },
    ]

    result = _metrics(rows, labels=("action", "chat"))

    assert result["sample_count"] == 3
    assert result["correct"] == 1
    assert result["accuracy"] == pytest.approx(1 / 3)
    assert result["error_count"] == 1
    assert result["confusion_matrix"]["chat"]["error"] == 1


def test_voice_readiness_records_every_missing_file(tmp_path, monkeypatch) -> None:
    root = tmp_path / "experiment_results"
    monkeypatch.chdir(tmp_path)
    prepare(root)
    approve(root, reviewer="tester", confirm_reviewed=True)

    result = check_voice_assets(root)

    assert result["required"] == 12
    assert result["available"] == 0
    assert len(result["missing"]) == 12
    assert result["formal_voice_run_allowed"] is False
    saved = json.loads((root / "voice_readiness.json").read_text(encoding="utf-8"))
    assert saved == result

