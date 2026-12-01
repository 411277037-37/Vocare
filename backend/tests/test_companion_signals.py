"""Companion context signals (2026-12-01): consent, personal baselines, partial-day steps and missing data.
Synthetic test data only, in the isolated test database fixture."""
import unittest
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import app.main as main_module
from app.apple_health import daily_steps
from app.companion_signals import build_context_signals, daily_report_signals, day_fraction
from app.models import SeniorSettings
from tests import test_api as api_fixtures
from tests.http_client import TestClient
from tests.test_apple_health import AppleHealthApiTest, row

TZ = ZoneInfo("Asia/Taipei")


def test_partial_day_steps_only_count_up_to_the_time_and_never_double_count():
    day = datetime(2026, 11, 20, tzinfo=TZ).date()
    at = lambda hour, minute=0: datetime.combine(day, time(hour, minute), TZ)
    rows = [row("steps", 1000, at(8), at(8, 30)), row("steps", 900, at(8), at(8, 30), source="Apple Watch"),
            row("steps", 3000, at(19), at(19, 30))]
    assert daily_steps(rows, day, TZ) == 4000
    assert daily_steps(rows, day, TZ, until=timedelta(hours=10)) == 1000       # the Watch walk is the same walk
    assert daily_steps(rows, day, TZ, until=timedelta(hours=8, minutes=15)) == 500  # half of the 08:00–08:30 sample


def test_the_drinking_day_fraction_is_by_local_time():
    assert day_fraction(datetime(2026, 11, 20, 6, 0, tzinfo=TZ)) == 0.0
    assert day_fraction(datetime(2026, 11, 20, 14, 0, tzinfo=TZ)) == 0.5
    assert day_fraction(datetime(2026, 11, 20, 23, 0, tzinfo=TZ)) == 1.0


class CompanionSignalsApiTest(unittest.TestCase):
    setUpClass = classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = api_fixtures.VoCareApiTest.setUp
    _account = AppleHealthApiTest._account
    _pair = AppleHealthApiTest._pair

    def _connect(self, client, senior_id, headers, companion):
        _, token = self._pair(client, senior_id, headers)
        confirmed = client.post("/api/v1/health/apple/pair/confirm", headers=headers, json={
            "pairing_token": token, "device_name": "測試 iPhone", "companion_summary": companion,
            "metrics": ["steps", "sleep_analysis", "heart_rate", "systolic_blood_pressure", "diastolic_blood_pressure"]})
        assert confirmed.status_code == 201, confirmed.text
        return confirmed.json()["sync_token"]

    def test_signals_need_consent_and_compare_with_the_persons_own_baseline(self):
        base = (datetime.now(TZ) - timedelta(days=1)).date()   # "today" of the check is yesterday: nothing in the future
        at = lambda day, hour, minute=0: datetime.combine(day, time(hour, minute), TZ).isoformat()
        samples = []
        for offset in range(1, 6):
            day = base - timedelta(days=offset)
            samples += [{"type": "steps", "value": 1000, "unit": "count", "start": at(day, 8), "end": at(day, 8, 30), "source": "iPhone"},
                        {"type": "steps", "value": 3000, "unit": "count", "start": at(day, 19), "end": at(day, 19, 30), "source": "iPhone"},
                        {"type": "sleep_analysis", "value": "core", "unit": "",
                         "start": at(day - timedelta(days=1), 22, 30), "end": at(day, 5, 30), "source": "Apple Watch"}]
        samples += [{"type": "steps", "value": 400, "unit": "count", "start": at(base, 8), "end": at(base, 8, 30), "source": "iPhone"},
                    {"type": "sleep_analysis", "value": "core", "unit": "",
                     "start": at(base - timedelta(days=1), 23, 30), "end": at(base, 4, 30), "source": "Apple Watch"}]
        check_at = datetime.combine(base, time(10), TZ).astimezone(timezone.utc)
        health = main_module.apple_health_router.apple_health
        with TestClient(main_module.app) as client:
            senior_id, senior = self._account(client, "senior", "signals-senior@example.com")
            other_id, other = self._account(client, "senior", "signals-other@example.com")
            credential = self._connect(client, senior_id, senior, companion=True)
            synced = client.post("/api/v1/health/apple/sync", headers={"Authorization": f"Bearer {credential}"},
                                 json={"samples": samples}).json()
            assert synced["rejected"] == 0, synced
            signals = health.companion_signals(senior_id, check_at)
            assert signals["sleep"]["hours"] == 5.0 and signals["sleep"]["baseline_hours"] == 7.0
            assert signals["sleep"]["baseline_nights"] == 5
            # 10 a.m.: compared with the 1000 steps earlier mornings had by 10 a.m., not with whole days of 4000.
            assert signals["steps"]["today_so_far"] == 400 and signals["steps"]["baseline_same_time"] == 1000
            assert "heart_rate" not in signals and "73" not in str(signals)

            # Without the companion consent nothing is sent, and another senior's signals are their own (none).
            self._connect(client, other_id, other, companion=False)
            assert health.companion_signals(other_id, check_at) is None

            # 生活回報: missing stays missing; the water target follows the weight in the settings.
            report = daily_report_signals(main_module.service, senior_id)
            assert report["hydration_ml"] is None and report["meals_reported"] is None
            assert report["sleep_hours_reported"] is None and report["hydration_goal_ml"] is None
            with main_module.service.session_factory() as db:
                stored = db.get(SeniorSettings, senior_id) or SeniorSettings(
                    senior_id=senior_id, interface_language="zh-TW", timezone="Asia/Taipei")
                stored.weight_kg = 60
                db.add(stored)
                db.commit()
            now = datetime.now(timezone.utc)
            assert client.post("/api/v1/life-statuses", headers=senior, json={
                "senior_id": senior_id, "category": "hydration", "amount_ml": 300,
                "recorded_at": now.isoformat()}).status_code == 201
            report = daily_report_signals(main_module.service, senior_id)
            assert report["hydration_ml"] == 300 and report["hydration_goal_ml"] == 1500
            assert report["last_updated_at"] is not None

            # One part failing does not hide the other.
            class Broken:
                def companion_signals(self, *args):
                    raise RuntimeError("synthetic")
            combined = build_context_signals(main_module.service, Broken(), senior_id)
            assert combined["apple_health"] is None and combined["errors"] == ["apple_health:RuntimeError"]
            assert combined["daily_report"]["hydration_ml"] == 300


class DerivedWellbeingDeletionTest(unittest.TestCase):
    """Deleting Apple 健康 data also deletes what the companion's shadow model derived from it (2026-12-01)."""
    setUpClass = classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = api_fixtures.VoCareApiTest.setUp
    _account = AppleHealthApiTest._account
    _pair = AppleHealthApiTest._pair
    _connect = CompanionSignalsApiTest._connect

    def test_delete_with_data_resets_the_shadow_model_and_keeps_production(self):
        from sqlalchemy import text
        engine = main_module.service.session_factory.kw["bind"]  # the test database
        with engine.begin() as db:  # the companion's tables, as far as this test needs them (no RLS here)
            db.execute(text("CREATE SCHEMA IF NOT EXISTS vocare_agent"))
            db.execute(text("CREATE TABLE vocare_agent.linucb_arms (user_id TEXT, action TEXT, senior_id INTEGER)"))
            db.execute(text("CREATE TABLE vocare_agent.personalization_interactions (id SERIAL, senior_id INTEGER, shadow_context_vector_json TEXT)"))
            db.execute(text("CREATE TABLE vocare_agent.decision_traces (trace_id TEXT, senior_id INTEGER, adaptive_json TEXT)"))
        try:
            with TestClient(main_module.app) as client:
                senior_id, senior = self._account(client, "senior", "derived-senior@example.com")
                other_id, other = self._account(client, "senior", "derived-other@example.com")
                with engine.begin() as db:
                    for sid in (senior_id, other_id):
                        db.execute(text("INSERT INTO vocare_agent.linucb_arms VALUES ('default', 'conversation', :s), ('default@v3', 'conversation', :s)"), {"s": sid})
                        db.execute(text("INSERT INTO vocare_agent.personalization_interactions (senior_id, shadow_context_vector_json) VALUES (:s, '[1,0.3]')"), {"s": sid})
                        db.execute(text("""INSERT INTO vocare_agent.decision_traces VALUES ('t' || :s, :s,
                            '{"linucb": {"selected": "conversation", "shadow": {"would_select": "rest_suggestion", "wellbeing": {"sleep_shortfall": 0.3}}}}')"""), {"s": sid})
                self._connect(client, senior_id, senior, companion=True)
                revoked = client.delete(f"/api/v1/health/apple/connection?senior_id={senior_id}", headers=senior).json()
                assert revoked["shadow_model_reset"] is False            # revoking alone keeps the derived data
                deleted = client.delete(f"/api/v1/health/apple/connection?senior_id={senior_id}&delete_data=true", headers=senior).json()
                assert deleted["shadow_model_reset"] is True
                with engine.begin() as db:
                    arms = db.execute(text("SELECT senior_id, user_id FROM vocare_agent.linucb_arms ORDER BY 1, 2")).all()
                    assert [tuple(r) for r in arms] == sorted([(senior_id, "default"), (other_id, "default"), (other_id, "default@v3")])
                    vectors = dict(db.execute(text("SELECT senior_id, shadow_context_vector_json FROM vocare_agent.personalization_interactions")).all())
                    assert vectors[senior_id] is None and vectors[other_id] == "[1,0.3]"
                    traces = dict(db.execute(text("SELECT senior_id, adaptive_json FROM vocare_agent.decision_traces")).all())
                    assert "wellbeing" not in traces[senior_id] and "would_select" in traces[senior_id]
                    assert "sleep_shortfall" in traces[other_id]
        finally:
            with engine.begin() as db:
                db.execute(text("DROP SCHEMA vocare_agent CASCADE"))
