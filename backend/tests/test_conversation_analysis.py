from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.conversation_analysis import analyze


def test_language_and_behavior_statistics_distinguish_sources_and_reply_evidence():
    start = datetime(2026, 11, 30, 1, tzinfo=timezone.utc)
    rows = []

    def add(role, seconds, text, source="human", method="unknown", duration=None, reply=None):
        row = SimpleNamespace(
            id=len(rows) + 1, sender_role=role, created_at=start + timedelta(seconds=seconds),
            content=text, source=source, input_method=method, input_duration_ms=duration,
            reply_to_message_id=reply,
        )
        rows.append(row)
        return row.id

    for offset, delay in ((0, 5), (3600, 15), (7200, 120)):
        parent = add("senior", offset, "你好媽媽")
        add("family", offset + delay, "早安媽媽🙂", method="keyboard", duration=3000, reply=parent)
        add("family", offset + delay + 2, "晚安啦", method="paste", duration=2000)
        add("senior", offset + delay + 3, "晚安媽媽", method="voice", duration=2000)
        add("family", offset + delay + 9, "好喔媽媽", method="voice", duration=2000)
        add("family", offset + delay + 10, "晚安媽媽", method="unknown", duration=2000)
        for index, source in enumerate(("template", "ai_assisted", "ai_generated"), 11):
            add("family", offset + delay + index, "冒充短語", source)
        add("family", offset + delay + 20, "補充紀錄", "unknown", "keyboard", 2000)
        add("family", offset + delay + 21, "補充紀錄", "unknown", "keyboard", 2000)

    result = analyze(rows, timing_allowed=True, include_unknown=True)
    assert result["sample_count"] == 18
    lang = result["language_profile"]["authenticated_submission"]["family"]
    assert lang["addresses"][0] == {"text": "媽媽", "messages": 9}
    assert lang["messages_with_emoji"] == 3
    assert all("冒充" not in item["text"] for item in lang["terms"])
    family = result["behavior_profile"]["authenticated_submission"]["family"]
    assert family["keyboard_chars_per_minute"] == {
        "n": 3, "p25": 100, "median": 100, "p75": 100, "basis": "client_reported",
    }
    assert family["explicit_reply_seconds"] == {"n": 3, "p25": 10, "median": 15, "p75": 67.5}
    assert family["estimated_reply_seconds"]["median"] == 6
    assert family["consecutive_send_seconds"]["n"] == 6
    assert family["conversation_starts"] == {"count": 0, "participated_sessions": 3, "ratio": 0}
    assert family["session_duration_seconds"]["median"] == 25
    assert family["local_send_hours"]["counts"][9] == 4
    unknown = result["behavior_profile"]["unknown_supplement"]["family"]
    assert unknown["confidence_level"] == "low" and unknown["sample_count"] == 6
    assert unknown["keyboard_chars_per_minute"]["n"] == 0
    assert result == analyze(rows, timing_allowed=True, include_unknown=True)
    denied = analyze(rows, timing_allowed=False, include_unknown=False)
    assert "unknown_supplement" not in denied["language_profile"]
    assert denied["behavior_profile"]["authenticated_submission"]["family"]["keyboard_chars_per_minute"]["n"] == 0


def test_insufficient_data_never_invents_features():
    payload = analyze([], timing_allowed=True, include_unknown=True)
    assert payload["confidence_level"] == "insufficient_data"
    assert payload["sample_count"] == 0
    for profile in ("language_profile", "behavior_profile"):
        for cohort in payload[profile].values():
            assert cohort == {role: {"sample_count": 0, "confidence_level": "insufficient_data"}
                              for role in ("senior", "family")}
