"""Synthetic evidence: latest mentions update without overwriting history."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json

from fastapi.testclient import TestClient
import pytest

from app.health.schemas import HealthObservation
from app.health.storage import HealthObservationStore, classify_health_category
from app.integration.conversation_health import conversation_health_summary

NOW = datetime(2026, 11, 30, 13, tzinfo=timezone.utc)


def observation(id=1, *, category="mood", content="使用者今天心情不錯", state="present", minutes=0, memory_id=1):
    at = (NOW - timedelta(minutes=minutes)).isoformat()
    return HealthObservation(id, memory_id, category, content, "private original utterance", "high", state, at, at)


def summary(rows, **kwargs):
    return conversation_health_summary(rows, days=30, active_memory_ids={1}, now=NOW, **kwargs)


def test_new_mention_replaces_the_main_row_and_preserves_the_earlier_one():
    old = observation(1, content="使用者心情不好", minutes=120)
    new = observation(2, content="使用者今天心情不錯")
    result = summary([old, new])
    [topic] = result["topics"]
    assert topic["latest"]["content"] == "今天心情不錯"
    assert topic["history"][0]["content"] == "心情不好" and topic["total"] == 2
    assert result["total"] == 2 and old.content == "使用者心情不好"


def test_unrelated_topics_and_different_pain_mentions_are_preserved_without_recovery_inference():
    result = summary([
        observation(1, category="pain", content="使用者牙齒痛", minutes=120),
        observation(2, category="pain", content="使用者腰痛"),
        observation(3, category="sleep", content="使用者失眠", minutes=60),
    ])
    pain, sleep = result["topics"]
    assert pain["latest"]["state"] == "present" and pain["history"][0]["state"] == "present"
    assert sleep["latest"]["content"] == "失眠"


@pytest.mark.parametrize("text", ["使用者感到開心", "使用者因事情快做完而感到開心", "使用者最近很快樂", "使用者很高兴"])
def test_positive_mood_is_classified_for_new_and_legacy_rows(text):
    assert classify_health_category(text) == "mood"
    row = observation(category="general", content=text)
    assert summary([row])["topics"][0]["category"] == "mood"
    assert row.category == "general"


def test_states_are_preserved_including_uncertainty_and_explicit_recovery():
    rows = [replace(observation(index + 1, category=category), state=state, confidence="low" if state == "uncertain" else "high")
            for index, (category, state) in enumerate(zip(
                ["mood", "sleep", "pain", "hydration"], ["present", "uncertain", "resolved", "absent"], strict=True))]
    assert {topic["category"]: topic["latest"]["state"] for topic in summary(rows)["topics"]} == {
        "mood": "present", "sleep": "uncertain", "pain": "resolved", "hydration": "absent",
    }


def test_full_window_grouping_precedes_flat_entry_limit_and_limits_are_truthful():
    rows = [observation(index + 1, minutes=index) for index in range(125)]
    rows.append(observation(200, category="sleep", content="使用者失眠", minutes=200))
    result = summary(rows, entry_limit=100, history_limit=20)
    assert len(result["entries"]) == 100 and result["total"] == 126
    mood, sleep = result["topics"]
    assert mood["total"] == 125 and len(mood["history"]) == 20
    assert sleep["latest"]["id"] == 200


def test_order_uses_actual_time_then_id_and_no_original_evidence_is_disclosed():
    early = observation(100)
    late = replace(observation(2), observed_at="2026-11-30T21:01:00+08:00")
    tied = replace(late, id=3)
    result = summary([early, late, tied])
    assert [entry["id"] for entry in result["entries"]] == [3, 2, 100]
    assert "private original" not in json.dumps(result)
    assert "source_text" not in json.dumps(result) and "memory_id" not in json.dumps(result)
    assert result["topics"][0]["latest"]["observed_at"] == "2026-11-30T21:01:00+08:00"


def test_replaced_appointment_is_excluded_but_historical_symptoms_are_retained():
    result = summary([
        observation(1, category="appointment", state="scheduled", memory_id=2),
        observation(2, category="sleep", content="使用者昨晚失眠", memory_id=2),
        observation(3, category="appointment", state="scheduled", memory_id=1),
    ])
    assert {row["id"] for row in result["entries"]} == {2, 3}


def test_legacy_presentation_does_not_rewrite_any_saved_evidence(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    store.append_candidate({"sensitive": "health", "type": "fact", "content": "使用者感到開心", "confidence": "high"},
                           "我感到開心", 1, now=NOW)
    with store._connect() as connection:
        connection.execute("UPDATE health_observations SET category='general'")
    before = store.db_path.read_bytes()
    assert summary(store.list_recent(now=NOW))["topics"][0]["label"] == "心情"
    assert store.db_path.read_bytes() == before


def test_authenticated_endpoint_returns_updated_topics_and_retains_contract(monkeypatch):
    from app.integration import server
    rows = [observation(1, content="使用者心情不好", minutes=60)]

    class Database:
        @contextmanager
        def transaction(self, senior_id):
            assert senior_id == 3
            yield self

        def execute(self, query):
            assert "status='active'" in query
            return self

        def fetchall(self):
            return [{"id": 1}]

    class Store:
        def __init__(self, database, senior_id):
            assert senior_id == 3

        def list_recent(self, *, days, now):
            assert days == 30 and now.tzinfo is not None
            return rows

    monkeypatch.setattr(server, "PostgresHealthStore", Store)
    registry = server.Registry(Database(), speech=object())
    token = "synthetic-service-token-0123456789"
    with TestClient(server.create_app(registry, token)) as client:
        assert client.get("/health-observations?senior_id=3").status_code == 401
        headers = {"Authorization": "Bearer " + token}
        first = client.get("/health-observations?senior_id=3", headers=headers).json()
        rows.append(observation(2, content="使用者今天心情不錯"))
        second = client.get("/health-observations?senior_id=3", headers=headers).json()
        assert first["topics"][0]["latest"]["id"] == 1
        assert second["topics"][0]["latest"]["id"] == 2
        assert second["topics"][0]["history"][0]["id"] == 1
        assert second["days"] == 30 and second["total"] == 2
        assert client.get("/health-observations?senior_id=3&days=0", headers=headers).status_code == 422
