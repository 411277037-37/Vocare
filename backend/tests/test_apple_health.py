"""Apple 健康 pairing, Shortcut sync, deduplication and access control. Synthetic test data only (the isolated test
database fixture); nothing here is presented as a real Health record."""
import time
import unittest
from dataclasses import replace
from unittest.mock import patch
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select, update

import app.main as main_module
from app.apple_health import (
    SampleRejected,
    sleep_stage,
    expand_columns,
    normalize_code,
    parse_time,
    parse_sample_lines,
    reachable_from_phone,
    blood_pressure_pairs,
    build_summary,
    clean_sample,
    companion_view,
    daily_steps,
    night_sleep,
)
from app.models import HealthDeviceCredential, HealthMeasurement, HealthPairingToken, HealthSyncLog
from tests import test_api as api_fixtures
from tests.http_client import TestClient

TZ = ZoneInfo("Asia/Taipei")
NOW = datetime(2026, 11, 29, 10, 0, tzinfo=TZ).astimezone(timezone.utc)
ALL = {"steps", "heart_rate", "sleep_analysis", "systolic_blood_pressure", "diastolic_blood_pressure"}


def local(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 11, day, hour, minute, tzinfo=TZ)


def row(metric, value, start, end=None, source="iPhone", category=None):
    return {"metric_type": metric, "value": value, "unit": "", "category": category,
            "measured_at": start.astimezone(timezone.utc), "measured_end_at": end.astimezone(timezone.utc) if end else None,
            "source": source}


# ------------------------------------------------------------------------------------------- validation
def test_samples_need_timezone_unit_and_plausible_values():
    good = {"type": "heart_rate", "value": "72", "unit": "count/min", "start": "2026-11-29T09:30:00+08:00"}
    assert clean_sample(good, NOW, ALL).value == 72
    for change, reason in (
        ({"start": "yesterday"}, "不是可辨識"),
        ({"start": ""}, "是空的"),
        ({"unit": "km"}, "count/min"),
        ({"value": "999"}, "範圍"),
        ({"value": "fast"}, "數字"),
        ({"start": "2026-12-03T09:30:00+08:00"}, "晚於現在"),
        ({"start": "2026-08-01T09:30:00+08:00"}, "60 天"),
        ({"type": "glucose"}, "不支援"),
    ):
        with pytest.raises(SampleRejected, match=reason):
            clean_sample({**good, **change}, NOW, ALL)
    with pytest.raises(SampleRejected, match="同意分享"):
        clean_sample(good, NOW, ALL - {"heart_rate"})


def test_unit_conversion_aliases_and_sleep_stage():
    kpa = clean_sample({"type": "收縮壓", "value": 16, "unit": "kPa", "start": "2026-11-29T08:00:00+08:00"}, NOW, ALL)
    assert kpa.metric_type == "systolic_blood_pressure" and kpa.unit == "mmHg" and kpa.value == pytest.approx(120.01, abs=0.01)
    steps = clean_sample({"type": "Steps", "value": "1,234", "unit": "count", "start": "2026-11-29T08:00:00+08:00",
                          "end": "2026-11-29T08:30:00+08:00"}, NOW, ALL)
    assert steps.value == 1234
    sleep = clean_sample({"type": "sleep_analysis", "value": "深層睡眠", "start": "2026-11-29T01:00:00+08:00",
                          "end": "2026-11-29T02:30:00+08:00"}, NOW, ALL)
    assert sleep.category == "deep" and sleep.value == 1.5
    with pytest.raises(SampleRejected, match="睡眠階段"):
        clean_sample({"type": "sleep_analysis", "value": "napping", "start": "2026-11-29T01:00:00+08:00",
                      "end": "2026-11-29T02:00:00+08:00"}, NOW, ALL)


def test_dedupe_key_prefers_sample_id_and_ignores_source_case():
    base = {"type": "steps", "value": 10, "unit": "count", "start": "2026-11-29T08:00:00+08:00", "source": "iPhone"}
    assert clean_sample(base, NOW, ALL).dedupe_key() == clean_sample({**base, "source": "IPHONE"}, NOW, ALL).dedupe_key()
    assert (clean_sample({**base, "sample_id": "A"}, NOW, ALL).dedupe_key()
            != clean_sample({**base, "sample_id": "B"}, NOW, ALL).dedupe_key())



def test_long_numeric_value_is_rejected_in_linear_time():
    # A quadratic pattern needs minutes for this; the current one milliseconds.
    sample = {"type": "steps", "value": "1" * 200_000 + "a1", "unit": "count",
              "start": "2026-11-29T08:00:00+08:00", "source": "iPhone"}
    started = time.perf_counter()
    with pytest.raises(SampleRejected):
        clean_sample(sample, NOW, ALL)
    assert time.perf_counter() - started < 1

# ------------------------------------------------------------------------------------------- summaries
def test_steps_from_iphone_and_watch_are_not_added_twice():
    rows = [
        row("steps", 600, local(29, 8), local(29, 8, 30), "iPhone"),
        row("steps", 650, local(29, 8), local(29, 8, 30), "Apple Watch"),  # the same walk
        row("steps", 300, local(29, 9), local(29, 9, 10), "Apple Watch"),  # only the Watch
        row("steps", 2400, local(29, 0), local(29, 12), "Pedometer"),  # 200 an hour over twelve hours
    ]
    # 08:00 → max(600, 650, 200) = 650; 09:00 → max(300, 200) = 300; ten other hours → 200 each.
    assert daily_steps(rows, date(2026, 11, 29), TZ) == 650 + 300 + 200 * 10
    assert daily_steps(rows, date(2026, 11, 27), TZ) is None


def test_sleep_overlaps_and_stages_are_merged_without_double_counting():
    rows = [
        row("sleep_analysis", 0, local(28, 22), local(29, 6, 30), "iPhone", "in_bed"),
        row("sleep_analysis", 0, local(28, 23), local(29, 1), "Apple Watch", "core"),
        row("sleep_analysis", 0, local(29, 1), local(29, 2), "Apple Watch", "deep"),
        row("sleep_analysis", 0, local(29, 2), local(29, 2, 20), "Apple Watch", "awake"),
        row("sleep_analysis", 0, local(29, 2, 20), local(29, 6), "Apple Watch", "rem"),
        row("sleep_analysis", 0, local(28, 23, 30), local(29, 5), "iPhone", "asleep"),  # overlaps the Watch
    ]
    night = night_sleep(rows, date(2026, 11, 29), TZ)
    assert night["hours"] == 7.0  # from falling asleep (23:00) to waking (06:00); in-bed time outside is not counted
    # Awake (20 min) and in bed (22:00–06:30) are reported apart and never part of the 6.7 hours.
    assert night["source"] == "Apple Watch" and night["stages"] == {"deep": 60, "core": 120, "rem": 220, "awake": 20, "in_bed": 510}
    assert night_sleep(rows[:1], date(2026, 11, 29), TZ) == {"hours": None, "in_bed_only": True}
    # The Watch came off at 03:00; the iPhone's later sleep fills only the hours the Watch did not see.
    watch_off = [row("sleep_analysis", 0, local(28, 23), local(29, 3), "Apple Watch", "core"),
                 row("sleep_analysis", 0, local(29, 1), local(29, 6), "iPhone", "asleep")]
    assert night_sleep(watch_off, date(2026, 11, 29), TZ)["hours"] == 7.0


def test_blood_pressure_needs_both_values_from_one_measurement():
    systolic = [row("systolic_blood_pressure", 128, local(29, 8, 10), source="Omron"),
                row("systolic_blood_pressure", 140, local(29, 9), source="Omron")]
    diastolic = [row("diastolic_blood_pressure", 82, local(29, 8, 10, ), source="Omron"),
                 row("diastolic_blood_pressure", 90, local(29, 9), source="Other cuff")]
    pairs = blood_pressure_pairs(systolic, diastolic)
    assert [(pair["systolic"], pair["diastolic"]) for pair in pairs] == [(128, 82)]


def test_summary_never_turns_missing_data_into_zero_and_respects_scope():
    connection = {"scopes": {"metrics": ["steps", "heart_rate"], "companion_summary": False}, "unavailable_metrics": ["heart_rate"],
                  "connection_status": "active", "last_synced_at": NOW}
    summary = build_summary([], NOW, TZ, connection=connection)
    assert summary["steps"]["state"] == "no_data" and summary["steps"]["value"] is None
    assert summary["heart_rate"]["state"] == "unavailable"
    assert summary["sleep"]["state"] == "not_shared" and summary["blood_pressure"]["state"] == "not_shared"
    stale = build_summary([row("heart_rate", 70, local(10, 9))], NOW, TZ, connection=None)
    assert stale["heart_rate"]["state"] == "stale" and stale["heart_rate"]["value"] == 70


def test_companion_view_needs_consent_and_carries_no_raw_samples():
    rows = [row("steps", 1200, local(29, 8), local(29, 9))]
    connection = {"scopes": {"metrics": sorted(ALL), "companion_summary": False}, "unavailable_metrics": [],
                  "connection_status": "active", "last_synced_at": NOW}
    summary = {"metrics": build_summary(rows, NOW, TZ, connection=connection)}
    assert companion_view(summary, connection, NOW, TZ) is None
    connection["scopes"]["companion_summary"] = True
    view = companion_view(summary, connection, NOW, TZ)
    assert view["今日步數"] == 1200 and "不可判讀為疾病" in view["使用原則"]
    assert "iPhone" not in str({k: v for k, v in view.items() if k != "來源"})


# ------------------------------------------------------------------------------------------------- API
class AppleHealthApiTest(unittest.TestCase):
    setUpClass = classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = api_fixtures.VoCareApiTest.setUp

    def _account(self, client, role, email):
        body = {"name": "Synthetic health", "email": email, "password": "SyntheticPassword123!"}
        if role == "family":
            body["relationship_label"] = "女兒"
        result = client.post(f"/api/v1/auth/register/{role}", json=body).json()
        return result["user"]["profile_id"], {"Authorization": f"Bearer {result['access_token']}"}

    def _pair(self, client, senior_id, headers, metrics=None):
        created = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id})
        assert created.status_code == 201, created.text
        token = created.json()["pairing_url"].split("#apple-health-pair=")[1]
        return created.json(), token

    @staticmethod
    def _sample_start(now=None):
        """40 minutes ago, moved back before midnight when the 20-minute sample would cross into a new day."""
        now = now or datetime.now(TZ)
        start = (now - timedelta(minutes=40)).replace(microsecond=0)
        if (start + timedelta(minutes=20)).date() != start.date():
            start = datetime.combine(now.date(), datetime.min.time(), TZ) - timedelta(minutes=60)
        return start

    def _samples(self, now=None):
        start = self._sample_start(now)
        iso = lambda value: value.isoformat()
        return [
            {"type": "steps", "value": 820, "unit": "count", "start": iso(start), "end": iso(start + timedelta(minutes=20)), "source": "iPhone"},
            {"type": "heart_rate", "value": 74, "unit": "count/min", "start": iso(start), "source": "Apple Watch"},
            {"type": "systolic_blood_pressure", "value": 126, "unit": "mmHg", "start": iso(start), "source": "Cuff"},
            {"type": "diastolic_blood_pressure", "value": 81, "unit": "mmHg", "start": iso(start), "source": "Cuff"},
        ]

    def test_pairing_sync_summary_dedupe_and_unlink(self):
        with TestClient(main_module.app) as client:
            senior_id, senior = self._account(client, "senior", "apple-senior@example.com")
            other_id, other = self._account(client, "senior", "apple-other@example.com")
            created, token = self._pair(client, senior_id, senior)
            assert created["expires_in_seconds"] == 600
            status_url = f"/api/v1/health/apple/pair/status?pairing_id={created['pairing_id']}"
            assert client.get(status_url, headers=senior).json()["status"] == "waiting"
            assert client.get(status_url, headers=other).status_code == 404  # another account cannot poll it

            # Another senior cannot confirm this QR; then the owner confirms once.
            confirm = {"pairing_token": token, "device_name": "測試 iPhone", "metrics": sorted(ALL), "companion_summary": True}
            assert client.post("/api/v1/health/apple/pair/confirm", headers=other, json=confirm).status_code == 403
            confirmed = client.post("/api/v1/health/apple/pair/confirm", headers=senior, json=confirm)
            assert confirmed.status_code == 201, confirmed.text
            credential = confirmed.json()["sync_token"]
            assert credential.startswith("vch_") and confirmed.json()["sync_url"].endswith("/api/v1/health/apple/sync")
            assert client.post("/api/v1/health/apple/pair/confirm", headers=senior, json=confirm).status_code == 409
            assert client.get(status_url, headers=senior).json()["status"] == "confirmed"

            with main_module.service.session_factory() as db:
                stored = db.scalars(select(HealthDeviceCredential.token_hash)).all()
                assert credential not in stored and len(stored[0]) == 64  # only a hash is kept

            sync = lambda body, key=credential: client.post(
                "/api/v1/health/apple/sync", headers={"Authorization": f"Bearer {key}"}, json=body)
            assert sync({"samples": []}, "vch_not-a-real-token").status_code == 401
            first = sync({"samples": self._samples(), "unavailable": ["sleep_analysis"]}).json()
            assert (first["status"], first["imported"], first["duplicates"]) == ("success", 4, 0)
            again = sync({"samples": self._samples()}).json()
            assert (again["imported"], again["duplicates"]) == (0, 4)

            summary = client.get(f"/api/v1/health/summary?senior_id={senior_id}", headers=senior).json()
            metrics = summary["metrics"]
            assert summary["connected"] is True
            sample_day = self._sample_start().date()
            if sample_day == datetime.now(TZ).date():  # just after midnight the samples belong to yesterday
                assert metrics["steps"]["value"] == 820
            assert metrics["heart_rate"]["value"] == 74
            assert (metrics["blood_pressure"]["systolic"], metrics["blood_pressure"]["diastolic"]) == (126, 81)
            assert metrics["sleep"]["state"] == "no_data" and metrics["sleep"]["hours"] is None
            assert client.get(f"/api/v1/health/summary?senior_id={senior_id}", headers=other).status_code == 403
            history = client.get(f"/api/v1/health/history?senior_id={senior_id}&days=7", headers=senior).json()
            assert {day["date"]: day["steps"] for day in history["days"]}[sample_day.isoformat()] == 820 and len(history["days"]) == 7

            # A partial sync keeps the good sample; an all-bad sync is a failure and leaves the last sync time.
            before = client.get(f"/api/v1/health/apple/status?senior_id={senior_id}", headers=senior).json()
            partial = sync({"samples": [self._samples()[0] | {"value": 900, "start": self._samples()[0]["end"]},
                                        {"type": "heart_rate", "value": 74, "start": "not a date"}]}).json()
            assert (partial["status"], partial["imported"], partial["rejected"]) == ("partial", 1, 1)
            failed = sync({"samples": [{"type": "heart_rate", "value": "x", "start": "bad"}]}).json()
            assert failed["status"] == "failed"
            status = client.get(f"/api/v1/health/apple/status?senior_id={senior_id}", headers=senior).json()
            assert status["last_sync"]["status"] == "failed"
            assert status["connection"]["last_synced_at"] >= before["connection"]["last_synced_at"]
            with main_module.service.session_factory() as db:
                log = db.scalars(select(HealthSyncLog).order_by(HealthSyncLog.id.desc())).first()
                assert "74" not in (log.error_message or "")  # reasons only, never values

            # Unlink: the credential stops working; data stays until the senior deletes it.
            assert client.delete(f"/api/v1/health/apple/connection?senior_id={senior_id}", headers=other).status_code == 403
            unlinked = client.delete(f"/api/v1/health/apple/connection?senior_id={senior_id}", headers=senior).json()
            assert unlinked["revoked"] is True
            assert sync({"samples": self._samples()}).status_code == 401
            kept = client.get(f"/api/v1/health/summary?senior_id={senior_id}", headers=senior).json()
            assert kept["connected"] is False and kept["metrics"]["heart_rate"]["value"] == 74  # data stays until deleted
            deleted = client.delete(f"/api/v1/health/apple/connection?senior_id={senior_id}&delete_data=true", headers=senior).json()
            assert deleted["deleted_measurements"] == 5
            with main_module.service.session_factory() as db:
                assert db.scalars(select(HealthMeasurement)).first() is None
            after = client.get(f"/api/v1/health/apple/status?senior_id={senior_id}", headers=senior).json()
            assert after["state"] == "not_connected"

    def test_expired_token_and_family_needs_separate_grant(self):
        with TestClient(main_module.app) as client:
            senior_id, senior = self._account(client, "senior", "apple-grant-senior@example.com")
            family_id, family = self._account(client, "family", "apple-grant-family@example.com")
            invitation = client.post(f"/api/v1/seniors/{senior_id}/family-invitations", headers=senior, json={}).json()
            assert client.post("/api/v1/family-invitations/redeem", headers=family,
                               json={"invitation_code": invitation["invitation_code"]}).status_code == 200
            # Health sharing is on by default, but Apple 健康 needs its own grant.
            assert client.get(f"/api/v1/health/summary?senior_id={senior_id}", headers=family).status_code == 403
            assert client.post("/api/v1/health/apple/pair", headers=family, json={"senior_id": senior_id}).status_code == 403
            granted = client.patch(f"/api/v1/family-links/{senior_id}/{family_id}", headers=senior,
                                   json={"can_view_device_health": True})
            assert granted.status_code == 200 and granted.json()["can_view_device_health"] is True
            assert client.patch(f"/api/v1/family-links/{senior_id}/{family_id}", headers=family,
                                json={"can_view_device_health": True}).status_code == 403

            # The family may show the QR, but only the senior can confirm it (on the iPhone) or manage the link.
            created, token = self._pair(client, senior_id, family)
            assert client.post("/api/v1/health/apple/pair/confirm", headers=family,
                               json={"pairing_token": token}).status_code == 403
            with main_module.service.session_factory() as db:
                db.execute(update(HealthPairingToken).values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
                db.commit()
            assert client.post("/api/v1/health/apple/pair/confirm", headers=senior,
                               json={"pairing_token": token}).status_code == 410
            assert client.get(f"/api/v1/health/apple/pair/status?pairing_id={created['pairing_id']}",
                              headers=family).json()["status"] == "expired"
            summary = client.get(f"/api/v1/health/summary?senior_id={senior_id}", headers=family)
            assert summary.status_code == 200 and summary.json()["connected"] is False
            assert all(metric["state"] in {"no_data"} for metric in summary.json()["metrics"].values())
            assert client.delete(f"/api/v1/health/apple/connection?senior_id={senior_id}&delete_data=true",
                                 headers=family).status_code == 403
            logs = client.get(f"/api/v1/seniors/{senior_id}/access-logs", headers=senior)
            if logs.status_code == 200:
                assert any(entry["resource_type"] == "device_health" for entry in logs.json())

    def test_new_pairing_replaces_the_old_phone(self):
        with TestClient(main_module.app) as client:
            senior_id, senior = self._account(client, "senior", "apple-replace@example.com")
            _, first_token = self._pair(client, senior_id, senior)
            first = client.post("/api/v1/health/apple/pair/confirm", headers=senior,
                                json={"pairing_token": first_token, "metrics": ["steps"]}).json()
            _, second_token = self._pair(client, senior_id, senior)
            second = client.post("/api/v1/health/apple/pair/confirm", headers=senior,
                                 json={"pairing_token": second_token, "device_name": "新 iPhone"}).json()
            old = client.post("/api/v1/health/apple/sync", headers={"Authorization": f"Bearer {first['sync_token']}"},
                              json={"samples": []})
            assert old.status_code == 401
            new = client.post("/api/v1/health/apple/sync", headers={"Authorization": f"Bearer {second['sync_token']}"},
                              json={"samples": [{"type": "heart_rate", "value": 70, "start": datetime.now(TZ).isoformat()}]})
            assert new.json()["status"] == "success"
            # The first pairing only shared steps; scope travels with each connection.
            steps_only = client.post("/api/v1/health/apple/pair", headers=senior, json={"senior_id": senior_id})
            assert steps_only.status_code == 201


def test_pairing_urls_must_be_reachable_from_the_iphone():
    for url in ("http://localhost:5173", "http://127.0.0.1:5173", "http://[::1]:5173", "http://app.localhost",
                "http://0.0.0.0:5173", "http://[::]:5173"):
        assert reachable_from_phone(url) is False
    for url in ("http://192.168.50.23:5173", "https://vocare.example.org", "http://tiffany-mac.local:5173"):
        assert reachable_from_phone(url) is True


class AppleHealthPublicUrlTest(unittest.TestCase):
    setUpClass = classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = api_fixtures.VoCareApiTest.setUp

    def test_development_refuses_a_localhost_qr_and_uses_a_lan_url(self):
        import app.apple_health as module
        with TestClient(main_module.app) as client:
            body = {"name": "Synthetic url", "email": "apple-url@example.com", "password": "SyntheticPassword123!"}
            result = client.post("/api/v1/auth/register/senior", json=body).json()
            senior_id, headers = result["user"]["profile_id"], {"Authorization": f"Bearer {result['access_token']}"}
            local = replace(module.settings, app_env="development", public_frontend_url="http://localhost:5173", public_api_url="")
            with patch.object(module, "settings", local):
                refused = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id})
            assert refused.status_code == 503 and "APP_PUBLIC_URL" in refused.json()["error"]["message"]
            lan = replace(local, public_frontend_url="http://192.168.50.23:5173")
            with patch.object(module, "settings", lan):
                created = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id})
            assert created.status_code == 201
            assert created.json()["pairing_url"].startswith("http://192.168.50.23:5173/#apple-health-pair=")
            # Production pairs only over HTTPS: plain LAN http is refused, an https public URL works.
            with patch.object(module, "settings", replace(lan, app_env="production")):
                insecure = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id})
            assert insecure.status_code == 503 and "HTTPS" in insecure.json()["error"]["message"]
            secure = replace(lan, app_env="production", public_frontend_url="https://vocare.example.org")
            with patch.object(module, "settings", secure):
                created = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id})
            assert created.status_code == 201 and created.json()["pairing_url"].startswith("https://vocare.example.org/#")


def test_shortcut_text_lines_become_samples():
    text = "steps|1,234 步|步|2026-11-29T08:00:00+08:00|2026-11-29T08:30:00+08:00|iPhone\r\n\nsleep_analysis|核心睡眠||2026-11-29T01:00:00+08:00|2026-11-29T02:00:00+08:00|Apple Watch\n"
    rows = parse_sample_lines(text)
    assert rows == [
        {"type": "steps", "value": "1,234 步", "unit": "步", "start": "2026-11-29T08:00:00+08:00", "end": "2026-11-29T08:30:00+08:00", "source": "iPhone"},
        {"type": "sleep_analysis", "value": "核心睡眠", "start": "2026-11-29T01:00:00+08:00", "end": "2026-11-29T02:00:00+08:00", "source": "Apple Watch"},
    ]
    assert clean_sample(rows[0], NOW, ALL).value == 1234 and clean_sample(rows[1], NOW, ALL).category == "core"


class AppleHealthTextSyncTest(unittest.TestCase):
    setUpClass = classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = api_fixtures.VoCareApiTest.setUp

    def test_plain_text_and_json_string_bodies_from_the_shortcut(self):
        with TestClient(main_module.app) as client:
            result = client.post("/api/v1/auth/register/senior", json={"name": "Synthetic text", "email": "apple-text@example.com", "password": "SyntheticPassword123!"}).json()
            senior_id, headers = result["user"]["profile_id"], {"Authorization": f"Bearer {result['access_token']}"}
            token = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id}).json()["pairing_url"].split("=", 1)[1]
            credential = client.post("/api/v1/health/apple/pair/confirm", headers=headers, json={"pairing_token": token}).json()["sync_token"]
            auth = {"Authorization": f"Bearer {credential}"}
            start = datetime.now(TZ).replace(microsecond=0) - timedelta(minutes=30)
            line = f"heart_rate|72 次/分|次/分|{start.isoformat()}||Apple Watch"
            text = client.post("/api/v1/health/apple/sync", headers={**auth, "Content-Type": "text/plain"}, content=line.encode())
            assert text.status_code == 200 and (text.json()["status"], text.json()["imported"]) == ("success", 1)
            wrapped = client.post("/api/v1/health/apple/sync", headers=auth, json={"samples": line + "\n" + line.replace("72", "75")})
            assert (wrapped.json()["imported"], wrapped.json()["duplicates"]) == (1, 1)
            bad = client.post("/api/v1/health/apple/sync", headers={**auth, "Content-Type": "text/plain"}, content="heart_rate|72|次/分|昨天早上||Apple Watch".encode())
            assert bad.json()["status"] == "failed" and "不是可辨識" in bad.json()["errors"][0]["reason"]
            assert client.post("/api/v1/health/apple/sync", headers=auth, content=b"{not json").status_code == 400


@pytest.mark.parametrize("variant", [
    lambda line: line,
    lambda line: line.replace("|", "｜"),  # a Chinese keyboard types the full-width bar
    lambda line: line.replace("count|", "count｜").replace("+08:00|", "+08:00｜"),
    lambda line: "\ufeff" + line.replace("|2026", "|\u200b2026"),
    lambda line: line.replace("|2026", "|\ufffc2026"),
    lambda line: line.replace("|", " | ").replace("|", "|\xa0"),
    lambda line: line.replace("+08:00", "+0800"),
])
def test_the_shortcut_example_line_survives_keyboard_and_shortcuts_quirks(variant):
    line = "steps|0|count|2026-11-29T19:55:00+08:00|2026-11-29T19:55:00+08:00|捷徑"
    [row] = parse_sample_lines(variant(line))
    sample = clean_sample(row, NOW + timedelta(hours=12), ALL)  # 22:00 Taipei, after the 19:55 sample
    assert (sample.metric_type, sample.value, sample.unit, sample.source) == ("steps", 0, "count", "捷徑")
    assert sample.measured_at == sample.measured_end_at == datetime(2026, 11, 29, 11, 55, tzinfo=timezone.utc)


def test_line_breaks_of_every_kind_and_clear_reasons_for_short_lines():
    line = "heart_rate|72|count/min|2026-11-29T09:00:00+08:00||Apple Watch"
    assert len(parse_sample_lines("\r\n".join([line] * 2) + "\u2028" + line + "\x85" + line)) == 4
    [short] = parse_sample_lines("steps|0|count")
    with pytest.raises(SampleRejected, match="只有 3 個欄位.*缺少 start、end、source.*半形"):
        clean_sample(short, NOW, ALL)
    [long] = parse_sample_lines(line + "|extra")
    with pytest.raises(SampleRejected, match="7 個欄位"):
        clean_sample(long, NOW, ALL)
    # Date checks stay strict: a date without a time zone or in words is still refused.
    for bad in ("11月29日 上午9:00", "昨天早上", "2026-13-45T09:00:00+08:00"):
        [row] = parse_sample_lines(line.replace("2026-11-29T09:00:00+08:00", bad))
        with pytest.raises(SampleRejected, match="不是可辨識"):
            clean_sample(row, NOW, ALL)


class AppleHealthShortcutFormatTest(unittest.TestCase):
    setUpClass = classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = api_fixtures.VoCareApiTest.setUp

    def test_the_reported_shortcut_body_imports_and_updates_the_summary(self):
        with TestClient(main_module.app) as client:
            result = client.post("/api/v1/auth/register/senior", json={"name": "Synthetic format", "email": "apple-format@example.com", "password": "SyntheticPassword123!"}).json()
            senior_id, headers = result["user"]["profile_id"], {"Authorization": f"Bearer {result['access_token']}"}
            token = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id}).json()["pairing_url"].split("=", 1)[1]
            credential = client.post("/api/v1/health/apple/pair/confirm", headers=headers, json={"pairing_token": token}).json()["sync_token"]
            auth = {"Authorization": f"Bearer {credential}"}
            now = datetime.now(TZ).replace(microsecond=0)
            # Stay on today's date: in the first minutes after midnight, now - 5 min is yesterday.
            at = max(now - timedelta(minutes=5), now.replace(hour=0, minute=0, second=0)).isoformat()
            night_end = min(now - timedelta(minutes=1), now.replace(hour=6, minute=0, second=0))
            lines = [
                f"steps|0|count|{at}|{at}|捷徑",  # zero steps, start == end: a real sample, kept as 0
                f"steps｜120｜count｜{at}｜{at}｜iPhone",  # full-width bars from a Chinese keyboard
                f"sleep_analysis|核心睡眠||{(night_end - timedelta(hours=6)).isoformat()}|{night_end.isoformat()}|Apple Watch",
            ]
            synced = client.post("/api/v1/health/apple/sync", headers=auth, json={"samples": "\u2028".join(lines)})
            body = synced.json()
            assert synced.status_code == 200 and (body["status"], body["imported"], body["rejected"]) == ("success", 3, 0)
            metrics = client.get(f"/api/v1/health/summary?senior_id={senior_id}", headers=headers).json()["metrics"]
            assert metrics["steps"]["state"] == "ok" and metrics["steps"]["value"] == 120
            # The sleep that 今日生活回報 and its ring count as the 睡眠 item.
            assert metrics["sleep"]["state"] == "ok" and metrics["sleep"]["hours"] == 6.0
            failed = client.post("/api/v1/health/apple/sync", headers=auth, json={"samples": ["steps|0|count"] * 2}).json()
            assert failed["status"] == "failed" and "只有 3 個欄位" in failed["message"] and "0|count" not in failed["message"]


def test_dates_as_the_iphone_writes_them_are_converted_on_the_server():
    expected = datetime(2026, 11, 29, 11, 55, tzinfo=timezone.utc)  # 19:55 Taipei
    for text in ("2026-11-29T19:55:00+08:00", "2026-11-29T19:55:00", "2026-11-29 19:55:00 +0800", "2026-11-29T11:55:00Z",
                 "2026年11月29日 下午7:55", "2026年11月29日 19:55", "2026/11/29 下午7:55:00", "2026年11月29日 星期日 下午7:55",
                 "Nov 29, 2026 at 7:55 PM", "November 29, 2026, 7:55 PM"):
        assert parse_time(text, "start") == expected, text
    assert parse_time("2026年11月29日 上午12:05", "start") == datetime(2026, 11, 28, 16, 5, tzinfo=timezone.utc)
    for text in ("11月29日 下午7:55", "Smarch 3, 2026 at 7:55 PM", "2026-11-31T10:00:00+08:00"):
        with pytest.raises(SampleRejected, match="不是可辨識"):
            parse_time(text, "start")


def test_a_whole_list_of_samples_arrives_as_columns():
    rows = expand_columns({"type": "steps", "values": "532\n1,204", "starts": "2026年11月29日 上午8:00\n2026年11月29日 上午9:00",
                           "ends": ["2026年11月29日 上午8:30", "2026年11月29日 上午9:20"], "sources": "iPhone"})
    samples = [clean_sample(row, NOW, ALL) for row in rows]
    assert [(s.value, s.unit, s.source) for s in samples] == [(532, "count", "iPhone"), (1204, "count", "iPhone")]
    assert samples[1].measured_at == datetime(2026, 11, 29, 1, 0, tzinfo=timezone.utc)
    broken = expand_columns({"type": "steps", "values": "1\n2\n3", "starts": "2026-11-29T08:00:00+08:00\n2026-11-29T09:00:00+08:00"})
    with pytest.raises(SampleRejected, match="對不上"):
        clean_sample(broken[0], NOW, ALL)


def test_pairing_codes_are_typed_forgivingly():
    assert normalize_code(" 4f7k-9q2m ") == normalize_code("４Ｆ７Ｋ９Ｑ２Ｍ") == "4F7K9Q2M"


class AppleHealthShortcutCodeTest(unittest.TestCase):
    setUpClass = classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = api_fixtures.VoCareApiTest.setUp

    def test_prebuilt_shortcut_pairs_with_a_code_and_syncs_real_step_columns(self):
        with TestClient(main_module.app) as client:
            result = client.post("/api/v1/auth/register/senior", json={"name": "Synthetic code", "email": "apple-code@example.com", "password": "SyntheticPassword123!"}).json()
            senior_id, headers = result["user"]["profile_id"], {"Authorization": f"Bearer {result['access_token']}"}
            created = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id, "metrics": ["steps"]}).json()
            code = created["pairing_code"]
            assert len(code) == 9 and code[4] == "-" and not set(code.replace("-", "")) & set("01OIL")
            assert created["shortcut_run_url"].startswith("shortcuts://run-shortcut?name=VoCare%20Health%20Sync&input=text&text=")
            assert created["activation_url"].endswith("/api/v1/health/apple/shortcut/activate?code=" + code.replace("-", ""))
            # Wrong, then right (typed in lower case with spaces); the same code cannot be used twice.
            assert client.post("/api/v1/health/apple/shortcut/activate", json={"code": "ABCD-EFGH"}).status_code == 404
            activated = client.post("/api/v1/health/apple/shortcut/activate", json={"code": code.lower().replace("-", " "), "device_name": "長者的 iPhone"})
            assert activated.status_code == 201, activated.text
            body = activated.json()
            assert body["sync_token"].startswith("vch_") and body["scopes"]["metrics"] == ["steps"] and body["device_name"] == "長者的 iPhone"
            assert client.post("/api/v1/health/apple/shortcut/activate?code=" + code.replace("-", "")).status_code == 409
            status = client.get(f"/api/v1/health/apple/pair/status?pairing_id={created['pairing_id']}", headers=headers).json()
            assert status["status"] == "confirmed"
            # The Shortcut uploads the step list as columns, dates in the iPhone's own words.
            now = datetime.now(TZ).replace(second=0, microsecond=0)
            first, second = now - timedelta(minutes=40), now - timedelta(minutes=20)
            zh = lambda d: f"{d.year}年{d.month}月{d.day}日 {'上午' if d.hour < 12 else '下午'}{(d.hour % 12) or 12}:{d.minute:02d}"
            upload = client.post("/api/v1/health/apple/sync", headers={"Authorization": f"Bearer {body['sync_token']}"},
                                 json={"type": "steps", "values": "300\n420", "starts": f"{zh(first)}\n{zh(second)}",
                                       "ends": f"{zh(first + timedelta(minutes=10))}\n{zh(second + timedelta(minutes=10))}", "sources": "iPhone\niPhone"})
            assert upload.status_code == 200 and (upload.json()["status"], upload.json()["imported"]) == ("success", 2), upload.text
            steps = client.get(f"/api/v1/health/summary?senior_id={senior_id}", headers=headers).json()["metrics"]["steps"]
            if first.date() == now.date():
                assert steps["state"] == "ok" and steps["value"] == 720
            # Heart rate was not in this pairing's scope: refused, not stored.
            hr = client.post("/api/v1/health/apple/sync", headers={"Authorization": f"Bearer {body['sync_token']}"},
                             json={"type": "heart_rate", "values": "70", "starts": now.isoformat()}).json()
            assert hr["status"] == "failed" and "同意分享" in hr["message"]

    def test_family_codes_never_opt_the_senior_into_companion_use_and_guessing_is_limited(self):
        import app.apple_health as module
        with TestClient(main_module.app) as client:
            result = client.post("/api/v1/auth/register/senior", json={"name": "Synthetic limit", "email": "apple-limit@example.com", "password": "SyntheticPassword123!"}).json()
            senior_id, headers = result["user"]["profile_id"], {"Authorization": f"Bearer {result['access_token']}"}
            with patch.object(module, "CODE_ATTEMPTS_PER_WINDOW", 3):
                codes = [client.post("/api/v1/health/apple/shortcut/activate", json={"code": f"AAAA-AAA{n}"}).status_code for n in (2, 3, 4, 5)]
            assert codes[:3] == [404, 404, 404] and codes[3] == 429
            created = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id, "companion_summary": True}).json()
            with main_module.service.session_factory() as db:
                row = db.get(HealthPairingToken, created["pairing_id"])
                assert row.scopes["companion_summary"] is True and row.code_hash and created["pairing_code"].replace("-", "") not in row.code_hash


class AppleHealthEmptySyncTest(unittest.TestCase):
    setUpClass = classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = api_fixtures.VoCareApiTest.setUp

    def test_an_empty_sync_says_what_arrived_without_values(self):
        with TestClient(main_module.app) as client:
            result = client.post("/api/v1/auth/register/senior", json={"name": "Synthetic empty", "email": "apple-empty@example.com", "password": "SyntheticPassword123!"}).json()
            senior_id, headers = result["user"]["profile_id"], {"Authorization": f"Bearer {result['access_token']}"}
            code = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id}).json()["pairing_code"]
            credential = client.post("/api/v1/health/apple/shortcut/activate", json={"code": code}).json()["sync_token"]
            auth = {"Authorization": f"Bearer {credential}"}
            empty = client.post("/api/v1/health/apple/sync", headers=auth, json={"samples": ""}).json()
            assert empty["received"] == 0 and "samples（文字，0 行）" in empty["message"] and "允許捷徑讀取步數" in empty["message"]
            blank = client.post("/api/v1/health/apple/sync", headers=auth, content=b"").json()
            assert "空白的要求本文" in blank["message"]
            status = client.get(f"/api/v1/health/apple/status?senior_id={senior_id}", headers=headers).json()
            assert status["last_sync"]["error"].startswith("沒有收到樣本")


@pytest.mark.parametrize("raw,stage", [
    ("核心睡眠", "core"), ("核心", "core"), ("Asleep (Core)", "core"), ("HKCategoryValueSleepAnalysisAsleepCore", "core"), ("3", "core"),
    ("深層", "deep"), ("Deep", "deep"), ("4", "deep"), ("快速動眼期", "rem"), ("REM", "rem"), ("5", "rem"),
    ("未分類", "asleep"), ("睡眠", "asleep"), ("Asleep Unspecified", "asleep"), ("1", "asleep"),
    ("清醒", "awake"), ("Awake", "awake"), ("2", "awake"), ("躺床", "in_bed"), ("在床上", "in_bed"), ("In Bed", "in_bed"), ("0", "in_bed"),
])
def test_sleep_stages_as_apple_health_writes_them(raw, stage):
    assert sleep_stage(raw) == stage
    [row] = parse_sample_lines(f"sleep|{raw}|stage|2026-11-29T23:30:00+08:00|2026-11-30T01:00:00+08:00|Apple Watch")
    sample = clean_sample(row, datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc), ALL)
    assert (sample.metric_type, sample.category, sample.value, sample.unit) == ("sleep_analysis", stage, 1.5, "hr")


def test_unknown_stage_and_missing_end_are_refused():
    for line in ("sleep|打盹|stage|2026-11-29T23:30:00+08:00|2026-11-30T01:00:00+08:00|Apple Watch",
                 "sleep|核心|stage|2026-11-29T23:30:00+08:00||Apple Watch"):
        [row] = parse_sample_lines(line)
        with pytest.raises(SampleRejected, match="睡眠階段|end"):
            clean_sample(row, datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc), ALL)


def test_a_night_across_midnight_in_taipei_with_two_devices_counts_once():
    # 23:10 (29th) to 06:40 (30th) Taipei: the Watch's stages, an overlapping iPhone "asleep" and in-bed time.
    rows = [
        row("sleep_analysis", 0, local(29, 22, 50), local(30, 6, 50), "iPhone", "in_bed"),
        row("sleep_analysis", 0, local(29, 23, 10), local(30, 1, 0), "Apple Watch", "core"),
        row("sleep_analysis", 0, local(30, 1, 0), local(30, 1, 40), "Apple Watch", "deep"),
        row("sleep_analysis", 0, local(30, 1, 40), local(30, 2, 0), "Apple Watch", "awake"),
        row("sleep_analysis", 0, local(30, 2, 0), local(30, 6, 40), "Apple Watch", "rem"),
        row("sleep_analysis", 0, local(29, 23, 0), local(30, 6, 0), "iPhone", "asleep"),
    ]
    night = night_sleep(rows, date(2026, 11, 30), TZ)
    # From 23:00 (the iPhone saw sleep 10 minutes before the Watch's first record) to 06:40, as one span.
    assert night["hours"] == 7.7
    assert night["start"] == local(29, 23, 0).astimezone(timezone.utc) and night["end"] == local(30, 6, 40).astimezone(timezone.utc)
    assert night_sleep(rows, date(2026, 11, 29), TZ) is None  # the night before has no sleep: None, not 0 hours
    summary = build_summary(rows, datetime(2026, 11, 30, 2, 0, tzinfo=timezone.utc), TZ, connection=None)["sleep"]
    assert summary["state"] == "ok" and summary["hours"] == 7.7 and summary["night_of"] == "2026-11-30"
    empty = build_summary([], datetime(2026, 11, 30, 2, 0, tzinfo=timezone.utc), TZ, connection=None)["sleep"]
    assert empty["state"] == "no_data" and empty["hours"] is None


class AppleHealthSleepSyncTest(unittest.TestCase):
    setUpClass = classmethod(api_fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = api_fixtures.VoCareApiTest.setUp

    def test_sleep_lines_sync_into_summary_and_seven_day_history(self):
        with TestClient(main_module.app) as client:
            result = client.post("/api/v1/auth/register/senior", json={"name": "Synthetic sleep", "email": "apple-sleep@example.com", "password": "SyntheticPassword123!"}).json()
            senior_id, headers = result["user"]["profile_id"], {"Authorization": f"Bearer {result['access_token']}"}
            code = client.post("/api/v1/health/apple/pair", headers=headers, json={"senior_id": senior_id}).json()["pairing_code"]
            credential = client.post("/api/v1/health/apple/shortcut/activate", json={"code": code}).json()["sync_token"]
            today = datetime.now(TZ).date()
            at = lambda day, hour, minute=0: datetime.combine(day, datetime.min.time(), TZ).replace(hour=hour, minute=minute).isoformat()
            before = today - timedelta(days=1)
            lines = [  # last night and the night before, across midnight, with awake and in-bed time
                f"sleep|在床上|stage|{at(before, 22, 30)}|{at(today, 6, 30)}|iPhone",
                f"sleep|核心|stage|{at(before, 23, 0)}|{at(today, 2, 0)}|Apple Watch",
                f"sleep|清醒|stage|{at(today, 2, 0)}|{at(today, 2, 30)}|Apple Watch",
                f"sleep|快速動眼期|stage|{at(today, 2, 30)}|{at(today, 5, 30)}|Apple Watch",
                f"sleep|3|stage|{at(before - timedelta(days=1), 23, 0)}|{at(before, 5, 0)}|Apple Watch",
            ]
            if datetime.now(TZ).hour < 6:
                lines = lines[-1:]  # before 06:00 tonight's sleep is still in the future; keep the earlier night only
            synced = client.post("/api/v1/health/apple/sync", headers={"Authorization": f"Bearer {credential}"}, json={"samples": "\n".join(lines)})
            assert synced.json()["status"] == "success" and synced.json()["rejected"] == 0, synced.text
            history = client.get(f"/api/v1/health/history?senior_id={senior_id}&days=7", headers=headers).json()["days"]
            nights = {day["date"]: day["sleep_hours"] for day in history}
            assert nights[before.isoformat()] == 6.0
            assert all(value is None for key, value in nights.items() if key not in {before.isoformat(), today.isoformat()})
            if len(lines) > 1:
                sleep = client.get(f"/api/v1/health/summary?senior_id={senior_id}", headers=headers).json()["metrics"]["sleep"]
                assert sleep["state"] == "ok" and sleep["hours"] == 6.5 and nights[today.isoformat()] == 6.5  # 23:00–05:30
                assert sleep["stages"] == {"core": 180, "rem": 180, "awake": 30, "in_bed": 480}


def test_sleep_is_the_span_of_the_main_sleep_and_a_nap_stays_apart():
    rows = [
        row("sleep_analysis", 0, local(29, 19, 0), local(29, 19, 40), "Apple Watch", "core"),  # evening nap
        row("sleep_analysis", 0, local(29, 23, 0), local(30, 3, 0), "Apple Watch", "core"),
        row("sleep_analysis", 0, local(30, 3, 0), local(30, 3, 30), "Apple Watch", "awake"),
        row("sleep_analysis", 0, local(30, 3, 30), local(30, 6, 30), "Apple Watch", "rem"),
    ]
    night = night_sleep(rows, date(2026, 11, 30), TZ)
    assert night["hours"] == 7.5 and night["start"] == local(29, 23, 0).astimezone(timezone.utc)


def test_relative_iphone_dates_and_a_masked_reason():
    today = datetime.now(TZ).date()
    assert parse_time("今天 下午1:05", "end").astimezone(TZ).replace(tzinfo=None) == datetime(today.year, today.month, today.day, 13, 5)
    yesterday = today - timedelta(days=1)
    assert parse_time("Yesterday at 11:40 PM", "end").astimezone(TZ).replace(tzinfo=None) == datetime(yesterday.year, yesterday.month, yesterday.day, 23, 40)
    with pytest.raises(SampleRejected, match="格式像「下週一 99:99」"):
        parse_time("下週一 10:15", "end")


def test_times_without_a_date_take_the_date_of_the_other_end():
    now = datetime(2026, 11, 30, 4, 0, tzinfo=timezone.utc)  # 12:00 Taipei
    [night] = parse_sample_lines("sleep|核心|stage|2026年11月29日 下午11:30|上午1:00|Apple Watch")
    sample = clean_sample(night, now, ALL)
    assert sample.measured_at == local(29, 23, 30).astimezone(timezone.utc)
    assert sample.measured_end_at == local(30, 1, 0).astimezone(timezone.utc) and sample.value == 1.5  # past midnight
    [steps] = parse_sample_lines("steps|120|count|2026-11-29T22:00:00+08:00|下午10:14|iPhone")
    assert clean_sample(steps, now, ALL).measured_end_at == local(29, 22, 14).astimezone(timezone.utc)
    [start_only_clock] = parse_sample_lines("sleep|深層|stage|上午2:00|2026年11月30日 上午3:15|Apple Watch")
    assert clean_sample(start_only_clock, now, ALL).measured_at == local(30, 2, 0).astimezone(timezone.utc)
    [both_clock] = parse_sample_lines("sleep|快速動眼期|stage|上午9:00|上午9:40|Apple Watch")
    both = clean_sample(both_clock, now, ALL)
    assert both.measured_at == local(30, 9, 0).astimezone(timezone.utc) and both.value == round(40 / 60, 3)
    [nonsense] = parse_sample_lines("sleep|核心|stage|2026年11月29日 下午11:30|下午25:99|Apple Watch")
    with pytest.raises(SampleRejected, match="不是可辨識"):
        clean_sample(nonsense, now, ALL)


@pytest.mark.parametrize("text,hour,minute", [
    ("2026年11月29日 清晨5:30", 5, 30), ("2026年11月29日 早晨6:10", 6, 10), ("2026年11月29日 午夜12:10", 0, 10),
    ("2026年11月29日 凌晨3:05", 3, 5), ("2026年11月29日 半夜2:00", 2, 0), ("2026年11月29日 上午9:00", 9, 0),
    ("2026年11月29日 中午12:30", 12, 30), ("2026年11月29日 下午1:05", 13, 5), ("2026年11月29日 傍晚6:20", 18, 20),
    ("2026年11月29日 晚上11:40", 23, 40), ("2026年11月29日 深夜11:30", 23, 30), ("2026年11月29日 深夜1:15", 1, 15),
])
def test_iphone_day_periods(text, hour, minute):
    # 「清晨」 was the format the iPhone used for wake-up times (11/30): those 23 sleep ends were refused before.
    assert parse_time(text, "end").astimezone(TZ).replace(tzinfo=None) == datetime(2026, 11, 29, hour, minute)
