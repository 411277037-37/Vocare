"""Developer regressions for observation state; never load held-out cases."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.health.analyzer import HealthTrendAnalyzer
from app.health.storage import HealthObservationStore, classify_observation_state

NOW = datetime(2026, 10, 3, 12, tzinfo=timezone(timedelta(hours=8)))
CASES = json.loads(
    (Path(__file__).resolve().parents[1] / "eval/data/health_state_dev.json")
    .read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", CASES, ids=[f"health_dev_{i}" for i in range(len(CASES))])
def test_health_state_developer_cases(case):
    candidate = {
        "content": case["text"], "type": "fact", "event_time": None,
        "confidence": case.get("confidence", "high"),
    }
    assert classify_observation_state(candidate, now=NOW) == case["state"]


def test_weak_legs_remain_positive_evidence_and_recovery_closes_trend(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    for i, (text, days) in enumerate([
        ("使用者這週雙腿沒力。", 2),
        ("使用者雙腿沒力的情況已經改善。", 0),
    ], start=1):
        store.append_candidate(
            {"content": text, "type": "fact", "confidence": "high", "sensitive": "health"},
            text, i, now=NOW - timedelta(days=days),
        )
    observations = store.list_recent(now=NOW)
    assert [o.state for o in observations] == ["resolved", "present"]
    report = HealthTrendAnalyzer(store).analyze("整理我的行走情況", now=NOW)
    topic = next(t for t in report.topics if t.category == "mobility")
    assert topic.trend == "resolved_or_denied"
    assert next(w for w in topic.windows if w.days == 7).event_count == 1
