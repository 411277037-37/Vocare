from eval.core_barge_hardware import CASES, load_cases, summarize


def test_fresh_human_schedule_has_positive_and_noise_controls():
    payload = load_cases(CASES)
    assert len(payload["cases"]) == 20
    assert sum(case["polarity"] == "positive" for case in payload["cases"]) == 17
    assert sum(case["polarity"] == "negative" for case in payload["cases"]) == 3
    assert len({case["category"] for case in payload["cases"]}) == 7
    assert payload["confirmation_ms"] == 180
    assert payload["vad_threshold"] == 0.5


def test_hardware_summary_requires_complete_capture_not_only_detection():
    rows = [
        {"id": "ok", "polarity": "positive", "mechanism_success": True,
         "harness_success": True, "operator_capture_complete": True,
         "speech_start_to_confirmed_ms": 182, "confirmed_to_playback_stop_ms": 3},
        {"id": "truncated", "polarity": "positive", "mechanism_success": True,
         "harness_success": True, "operator_capture_complete": False},
        {"id": "unknown", "polarity": "positive", "mechanism_success": True,
         "harness_success": True, "operator_capture_complete": None},
        {"id": "missed", "polarity": "positive", "mechanism_success": False,
         "harness_success": False, "operator_capture_complete": False},
        {"id": "echo", "polarity": "negative", "false_interruption": True},
        {"id": "quiet", "polarity": "negative", "false_interruption": False},
        {"id": "skip", "polarity": "positive", "skipped": True},
    ]
    result = summarize(rows)
    assert result["success"] == 1
    assert result["detection_success"] == 3
    assert result["positive_total"] == 4
    assert result["negative_total"] == 2
    assert result["false_positive"] == 1
    assert result["unconfirmed_capture_labels"] == 1
    assert result["skipped"] == 1
    assert result["confirmation_latency_ms"]["median"] == 182
    assert result["stop_latency_ms"]["median"] == 3
    assert [row["id"] for row in result["remaining_failures"]] == ["truncated", "unknown", "missed", "echo"]


def test_empty_or_skipped_run_does_not_claim_success_or_latency():
    for rows in ([], [{"polarity": "positive", "skipped": True}]):
        result = summarize(rows)
        assert result["success"] == result["started_total"] == 0
        assert result["confirmation_latency_ms"]["median"] is None
        assert result["stop_latency_ms"]["median"] is None
