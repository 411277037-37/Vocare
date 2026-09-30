"""Telemetry contracts on the existing isolated API and account fixtures."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import unittest
from unittest.mock import patch

import pytest
from pydantic import ValidationError
from sqlalchemy import select, func

import app.main as main
from app.models import DataAccessLog, LocationRecord, DeviceStatusRecord
from app.schemas import LocationCreate, DeviceStatusCreate, AuthUser
from tests import test_api as api_tests
from tests.http_client import TestClient


def location(**changes):
    return {"latitude": 25.033, "longitude": 121.5654, "accuracy_m": 12.5,
            "captured_at": datetime.now(timezone.utc).isoformat(), "source": "manual",
            "client_event_id": str(uuid4()), **changes}


def device(**changes):
    return {"battery_percent": 75, "is_charging": False, "network_type": "wifi",
            "app_version": "1.2.3-beta+7", "captured_at": datetime.now(timezone.utc).isoformat(),
            "client_event_id": str(uuid4()), **changes}


@pytest.mark.parametrize("field,value", [
    ("latitude", -90.01), ("latitude", 90.01), ("latitude", True), ("latitude", "25"),
    ("latitude", float("nan")), ("longitude", -180.01), ("longitude", 180.01),
    ("longitude", float("inf")), ("accuracy_m", 0), ("accuracy_m", -1),
    ("accuracy_m", 10000.01), ("accuracy_m", True), ("accuracy_m", "10"),
    ("accuracy_m", float("inf")), ("source", "external-url"),
])
def test_location_invalid(field, value):
    with pytest.raises(ValidationError):
        LocationCreate(**location(**{field: value}))


@pytest.mark.parametrize("field,value", [
    ("battery_percent", -1), ("battery_percent", 101), ("battery_percent", True),
    ("battery_percent", False), ("battery_percent", 1.5), ("battery_percent", 50.0),
    ("battery_percent", "50"), ("network_type", "ethernet"), ("network_type", 1),
    ("is_charging", "false"), ("is_charging", 1), ("app_version", ""),
    ("app_version", "a" * 65), ("app_version", "https://host/token"),
])
def test_device_invalid(field, value):
    with pytest.raises(ValidationError):
        DeviceStatusCreate(**device(**{field: value}))


@pytest.mark.parametrize("schema,payload", [(LocationCreate, location), (DeviceStatusCreate, device)])
@pytest.mark.parametrize("changes", [
    {"captured_at": "2026-01-01T10:00:00"}, {"captured_at": 12345678},
    lambda: {"captured_at": (datetime.now(timezone.utc) + timedelta(minutes=6)).isoformat()},
    {"client_event_id": ""}, {"client_event_id": "not-an-uuid"},
    {"senior_id": 999}, {"actor_account_id": 999}, {"received_at": "2026-01-01T00:00:00Z"},
])
def test_telemetry_rejects_time_identity_and_extra_fields(schema, payload, changes):
    # Evaluate relative time at execution, not collection before a long regression.
    changes = changes() if callable(changes) else changes
    with pytest.raises(ValidationError):
        schema(**payload(**changes))


def test_schema_boundaries_and_timezone_offset():
    for latitude, longitude in [(-90, -180), (90, 180)]:
        LocationCreate(**location(latitude=latitude, longitude=longitude, accuracy_m=10000,
                                  captured_at="2026-01-01T08:00:00+08:00"))
    for battery in [0, 100]:
        for network in ["wifi", "cellular", "offline", "unknown"]:
            DeviceStatusCreate(**device(battery_percent=battery, network_type=network))
    LocationCreate(**location(accuracy_m=0.001))


class TelemetryApiTest(unittest.TestCase):
    setUpClass = classmethod(api_tests.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_tests.VoCareApiTest.tearDownClass.__func__)

    def setUp(self):
        api_tests.VoCareApiTest.setUp(self)
        self.client = TestClient(main.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        def account(role, label):
            response = self.client.post("/api/v1/auth/register", json={
                "name": "隔離測試", "email": label + "@example.com", "password": "TelemetryFixture123!", "role": role})
            self.assertEqual(response.status_code, 201)
            data = response.json()
            return data["user"], {"Authorization": "Bearer " + data["access_token"]}
        self.senior, self.sh = account("senior", "telemetry-owner")
        self.other, self.oh = account("senior", "telemetry-other")
        self.family, self.fh = account("family", "telemetry-family")
        self.sid = self.senior["profile_id"]
        self.base = f"/api/v1/seniors/{self.sid}"

    def link(self, allowed=False):
        response = self.client.post("/api/v1/family-links", headers=self.sh, json={
            "senior_id": self.sid, "family_member_id": self.family["profile_id"],
            "can_view_location": allowed, "can_view_device": allowed})
        self.assertEqual(response.status_code, 201)

    def test_owner_submission_identity_rejection_and_empty_queries(self):
        self.assertEqual(self.client.get(self.base + "/locations", headers=self.sh).json(), [])
        self.assertIsNone(self.client.get(self.base + "/device-status/latest", headers=self.sh).json())
        self.link(True)
        for path, payload in [("/locations", location()), ("/device-status", device())]:
            for headers in [self.oh, self.fh]:
                self.assertEqual(self.client.post(self.base + path, headers=headers, json=payload).status_code, 403)
            self.client.cookies.clear()
            self.assertEqual(self.client.post(self.base + path, json=payload).status_code, 401)
            for forged in [{"senior_id": self.other["profile_id"]}, {"actor_account_id": self.family["account_id"]}]:
                self.assertEqual(self.client.post(self.base + path, headers=self.sh, json={**payload, **forged}).status_code, 422)
            response = self.client.post(self.base + path, headers=self.sh, json=payload)
            self.assertEqual(response.status_code, 201)
            self.assertEqual(response.json()["senior_id"], self.sid)
            self.assertIsNotNone(datetime.fromisoformat(response.json()["received_at"]).tzinfo)

    def test_api_validation_sort_limit_and_latest_capture_not_arrival(self):
        now = datetime.now(timezone.utc)
        for minutes in [2, 0, 1]:
            captured = (now - timedelta(minutes=minutes)).isoformat()
            self.assertEqual(self.client.post(self.base + "/locations", headers=self.sh, json=location(captured_at=captured)).status_code, 201)
            self.assertEqual(self.client.post(self.base + "/device-status", headers=self.sh, json=device(captured_at=captured, battery_percent=90-minutes)).status_code, 201)
        records = self.client.get(self.base + "/locations?limit=2", headers=self.sh).json()
        self.assertEqual(len(records), 2)
        self.assertGreater(records[0]["captured_at"], records[1]["captured_at"])
        latest = self.client.get(self.base + "/device-status/latest", headers=self.sh)
        self.assertEqual(latest.json()["battery_percent"], 90)
        for limit in [0, -1, 101, "bad"]:
            self.assertEqual(self.client.get(self.base + f"/locations?limit={limit}", headers=self.sh).status_code, 422)
        for battery in [True, "50", 1.5, 101]:
            self.assertEqual(self.client.post(self.base + "/device-status", headers=self.sh, json=device(battery_percent=battery)).status_code, 422)
        self.assertEqual(self.client.post(self.base + "/locations", headers=self.sh, json=location(latitude=91)).status_code, 422)

    def test_retries_conflicts_and_event_scope(self):
        for path, payload, model, changed in [
            ("/locations", location(), LocationRecord, {"latitude": 26}),
            ("/device-status", device(), DeviceStatusRecord, {"battery_percent": 20}),
        ]:
            first = self.client.post(self.base + path, headers=self.sh, json=payload)
            retry = self.client.post(self.base + path, headers=self.sh, json=payload)
            self.assertEqual(first.status_code, 201)
            self.assertEqual(retry.json(), first.json())
            self.assertEqual(self.client.post(self.base + path, headers=self.sh, json={**payload, **changed}).status_code, 409)
            other_path = f"/api/v1/seniors/{self.other['profile_id']}" + path
            self.assertEqual(self.client.post(other_path, headers=self.oh, json=payload).status_code, 201)
            with self.session_factory() as db:
                self.assertEqual(db.scalar(select(func.count()).select_from(model).where(model.senior_id == self.sid)), 1)

    def test_concurrent_retries_return_one_row(self):
        user = AuthUser(**self.senior)
        for schema, payload, is_location in [(LocationCreate, location(), True), (DeviceStatusCreate, device(), False)]:
            data = schema(**payload).model_dump()
            with ThreadPoolExecutor(max_workers=4) as pool:
                rows = list(pool.map(lambda _: main.service.create_telemetry(user, self.sid, data, location=is_location), range(4)))
            self.assertEqual(len({row["id"] for row in rows}), 1)

    def test_permissions_revocation_audit_dedupe_and_no_coordinates(self):
        paths = ["/locations", "/device-status/latest"]
        saved_location = self.client.post(self.base + "/locations", headers=self.sh, json=location()).json()
        saved_device = self.client.post(self.base + "/device-status", headers=self.sh, json=device()).json()
        for path in paths:
            for _ in range(2):
                self.assertEqual(self.client.get(self.base + path, headers=self.fh).status_code, 403)
            self.assertEqual(self.client.get(self.base + path, headers=self.oh).status_code, 403)
        self.link(False)
        for path in paths:
            self.assertEqual(self.client.get(self.base + path, headers=self.fh).status_code, 403)
        link_path = f"/api/v1/family-links/{self.sid}/{self.family['profile_id']}"
        self.assertEqual(self.client.patch(link_path, headers=self.sh, json={"can_view_location": True}).status_code, 200)
        self.assertEqual(self.client.get(self.base + paths[0], headers=self.fh).status_code, 200)
        self.assertEqual(self.client.get(self.base + paths[1], headers=self.fh).status_code, 403)
        self.assertEqual(self.client.patch(link_path, headers=self.sh, json={"can_view_device": True}).status_code, 200)
        for path in paths:
            for _ in range(2):
                self.assertEqual(self.client.get(self.base + path, headers=self.fh).status_code, 200)
        self.assertEqual(self.client.get(self.base + paths[0], headers=self.fh).json(), [saved_location])
        self.assertEqual(self.client.get(self.base + paths[1], headers=self.fh).json(), saved_device)
        self.assertEqual(self.client.patch(link_path, headers=self.sh, json={"can_view_location": False, "can_view_device": False}).status_code, 200)
        for path in paths:
            self.assertEqual(self.client.get(self.base + path, headers=self.fh).status_code, 403)
        with self.session_factory() as db:
            logs = db.scalars(select(DataAccessLog).where(DataAccessLog.actor_account_id == self.family["account_id"], DataAccessLog.resource_type.in_(["location", "device"]))).all()
            self.assertEqual(sorted((row.resource_type, row.result) for row in logs), [("device", "allowed"), ("device", "denied"), ("location", "allowed"), ("location", "denied")])
            for row in logs:
                self.assertIsNone(row.before_value)
                self.assertIsNone(row.after_value)
                self.assertIsNone(row.resource_identifier)
        with patch("app.services.utc_now", return_value=datetime.now(timezone.utc) + timedelta(minutes=6)):
            self.assertEqual(self.client.get(self.base + paths[0], headers=self.fh).status_code, 403)
        with self.session_factory() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(DataAccessLog).where(DataAccessLog.actor_account_id == self.family["account_id"], DataAccessLog.resource_type == "location", DataAccessLog.result == "denied")), 2)
