"""Tests for pre-registration and the human-approval experiment gate."""

from __future__ import annotations

import json

import pytest

from app.experiments.first_batch import (
    ExperimentValidationError,
    approve,
    prepare,
    validate,
)


def test_prepare_builds_balanced_first_batch_without_fake_results(tmp_path) -> None:
    root = tmp_path / "experiment_results"

    prepare(root)
    status = validate(root)

    assert status == {
        "voice_cases": 12,
        "missing_voice_files": 12,
        "tts_cases": 9,
        "router_cases": 80,
        "safety_cases": 20,
        "memory_cases": 36,
        "approved": False,
        "approved_hashes_match": False,
        "formal_run_allowed": False,
    }
    assert not (root / "voice_latency.csv").exists()
    assert not (root / "router_predictions.csv").exists()
    assert not (root / "memory_results.jsonl").exists()


def test_prepare_refuses_to_overwrite_annotations(tmp_path) -> None:
    root = tmp_path / "experiment_results"
    prepare(root)

    with pytest.raises(ExperimentValidationError, match="refusing to overwrite"):
        prepare(root)


def test_approval_requires_explicit_human_confirmation(tmp_path) -> None:
    root = tmp_path / "experiment_results"
    prepare(root)

    with pytest.raises(ExperimentValidationError, match="confirm-reviewed"):
        approve(root, reviewer="研究者", confirm_reviewed=False)

    status = approve(root, reviewer="研究者", confirm_reviewed=True)
    assert status["formal_run_allowed"] is True


def test_editing_gold_labels_invalidates_approval(tmp_path) -> None:
    root = tmp_path / "experiment_results"
    prepare(root)
    approve(root, reviewer="研究者", confirm_reviewed=True)
    case_file = root / "router_cases.jsonl"
    rows = case_file.read_text(encoding="utf-8").splitlines()
    first = json.loads(rows[0])
    first["text"] += "修改"
    rows[0] = json.dumps(first, ensure_ascii=False)
    case_file.write_text("\n".join(rows) + "\n", encoding="utf-8")

    status = validate(root)

    assert status["approved"] is True
    assert status["approved_hashes_match"] is False
    assert status["formal_run_allowed"] is False

