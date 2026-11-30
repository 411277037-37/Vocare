"""The lifetime migration preview (scripts/memory_lifetime_migration.py) on synthetic rows; nothing is written."""
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

spec = importlib.util.spec_from_file_location("migration", Path(__file__).resolve().parents[1] / "scripts/memory_lifetime_migration.py")
migration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(migration)
NOW = datetime(2026, 12, 1, 2, 0, tzinfo=timezone.utc)


def row(**values):
    base = {"id": 1, "type": "fact", "content": "使用者最近晚上睡不好", "sensitive": "health", "persistence": 1,
            "status": "active", "observed_at": "2026-11-28T02:00:00+00:00", "created_at": "2026-11-28T02:10:00+00:00",
            "expires_at": "2026-12-28T02:00:00+00:00", "event_time": None}
    return base | values


def test_a_recent_symptom_moves_to_fourteen_days_from_when_it_was_said():
    plan = migration.plan_row(row(), NOW)
    assert plan["new_expires_at"] == "2026-12-12T02:00:00+00:00" and plan["change"] == "shortened"
    assert plan["status_after"] == "active" and plan["rule"] == "contextual"


def test_superseded_rows_are_never_changed_and_old_instant_expiry_may_only_be_reported():
    assert migration.plan_row(row(status="superseded"), NOW)["status_after"] == "superseded"
    event = row(type="event", content="使用者 12 月 2 日下午要回診", persistence=2, status="expired",
                event_time="2026-11-30T06:00:00+00:00", expires_at="2026-12-01T06:00:00+00:00")
    assert migration.plan_row(event, NOW)["status_after"] == "would_reactivate"   # +7 days now; reported, not applied


def test_missing_said_time_is_flagged():
    plan = migration.plan_row(row(observed_at=None), NOW)
    assert "time_from_created_at" in plan["flags"]
