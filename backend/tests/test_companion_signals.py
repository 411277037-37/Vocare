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
