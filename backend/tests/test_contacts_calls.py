from dataclasses import replace
from app.config import settings
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4
import unittest

from tests.http_client import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

import app.main as main_module
from app.contact_schemas import normalize_phone
from app.models import SeniorContact, UserAccount
from scripts.seed_contacts import ensure_demo_contacts
import tests.test_api as api_tests


class ContactsCallsTest(unittest.TestCase):
    setUpClass = classmethod(api_tests.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_tests.VoCareApiTest.tearDownClass.__func__)

    def setUp(self):
        api_tests.VoCareApiTest.setUp(self)
        self.client = TestClient(main_module.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        def register(role, email):
            response = self.client.post(f"/api/v1/auth/register/{role}", json={
                "name": "測試使用者", "email": email, "password": "TestingPassword123!",
                **({"relationship_label": "女兒"} if role == "family" else {}),
            })
            self.assertEqual(response.status_code, 201, response.text)
            data = response.json()
            return data["user"], {"Authorization": f"Bearer {data['access_token']}"}
        self.senior, self.sh = register("senior", "contacts-senior@example.com")
        self.family, self.fh = register("family", "contacts-family@example.com")
        self.other, self.oh = register("senior", "other@example.com")
        self.sid = self.senior["profile_id"]
        self.base = f"/api/v1/seniors/{self.sid}"
        self.link = f"/api/v1/family-links/{self.sid}/{self.family['profile_id']}"
        self.assertEqual(self.client.post("/api/v1/family-links", headers=self.sh, json={"senior_id": self.sid, "family_member_id": self.family["profile_id"]}).status_code, 201)

    def contact(self, **kwargs):
        response = self.client.post(self.base + "/contacts", headers=self.sh, json={"name": "測試女兒", "relationship": "女兒", "phone": "0912-345-678", **kwargs})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def call(self, contact_id=None, **kwargs):
        response = self.client.post(self.base + "/call-records", headers=self.sh, json={"contact_id": contact_id, "source": "button", "idempotency_key": str(uuid4()), **kwargs})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def test_contact_crud_sort_duplicate_and_actor(self):
        first = self.contact(display_order=4)
        favorite = self.contact(name="照護員", is_favorite=True, display_order=9)
        early = self.contact(name="兒子", display_order=1)
        rows = self.client.get(self.base + "/contacts", headers=self.fh).json()
        self.assertEqual([r["id"] for r in rows], [favorite["id"], early["id"], first["id"]])
        self.assertEqual(first["phone"], "+886912345678")
        self.assertEqual(first["created_by_account_id"], self.senior["account_id"])
        duplicate = self.client.post(self.base + "/contacts", headers=self.sh, json={"name": "測試女兒", "relationship": "女兒", "phone": "+886 912345678"})
        self.assertEqual(duplicate.status_code, 409)
        changed = self.client.patch(f"/api/v1/contacts/{early['id']}", headers=self.fh, json={"display_order": 0, "is_favorite": True})
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(self.client.get(self.base + "/contacts", headers=self.sh).json()[0]["id"], early["id"])
        self.assertEqual(self.client.patch(f"/api/v1/contacts/{early['id']}", headers=self.sh, json={"phone": None}).status_code, 422)
        self.assertEqual(self.client.patch("/api/v1/contacts/99999", headers=self.sh, json={"name": "新姓名"}).status_code, 404)
        self.assertEqual(self.client.post(self.base + "/contacts", headers=self.sh, json={"name": "甲", "relationship": "家人", "phone": "0912345678", "created_by_account_id": 99}).status_code, 422)

    def test_database_errors_do_not_log_phone_values(self):
        private_phone = "+886912345678"
        failure = OperationalError("INSERT INTO senior_contacts", {"phone": private_phone}, Exception("database unavailable"))
        with patch("app.contact_calls.transaction", side_effect=failure):
            with self.assertLogs("vocare.http", level="ERROR") as logs:
                response = self.client.post(self.base + "/contacts", headers=self.sh, json={"name": "測試", "relationship": "家人", "phone": private_phone})
        self.assertEqual(response.status_code, 500)
        self.assertNotIn(private_phone, "".join(logs.output))
        self.assertNotIn(private_phone, response.text)

    def test_phone_and_protected_system_target(self):
        for phone in ["", "   ", "119", "abc0912345678", "0", "12345", "+000000000", "09" * 20, "091234567", "09123456789", "02x12345678"]:
            with self.subTest(phone=phone):
                response = self.client.post(self.base + "/contacts", headers=self.sh, json={"name": "測試", "relationship": "家人", "phone": phone})
                self.assertEqual(response.status_code, 422)
        for phone, expected in [("02-2345-6789", "+886223456789"), ("(07) 1234567", "+88671234567"), ("0912 345 678", "+886912345678"), ("+886 (0)912345678", "+886912345678"), ("+1 212 555 0123", "+12125550123")]:
            self.assertEqual(normalize_phone(phone), expected)
        self.assertEqual(self.client.post(self.base + "/contacts", headers=self.sh, json={"name": "119", "relationship": "家人", "phone": "0912345678"}).status_code, 422)

    def test_permissions_cross_senior_and_audit_dedupe(self):
        contact = self.contact()
        for endpoint in ["/contacts", "/call-records"]:
            self.assertEqual(self.client.get(f"/api/v1/seniors/{self.other['profile_id']}" + endpoint, headers=self.fh).status_code, 403)
            self.assertEqual(self.client.get(self.base + endpoint, headers=self.oh).status_code, 403)
        self.assertEqual(self.client.patch(f"/api/v1/contacts/{contact['id']}", headers=self.oh, json={"name": "偷改"}).status_code, 403)
        for _ in range(3):
            self.assertEqual(self.client.get(self.base + "/contacts", headers=self.fh).status_code, 200)
            self.assertEqual(self.client.get(self.base + "/call-records", headers=self.fh).status_code, 200)
        logs = self.client.get(self.base + "/access-logs", headers=self.sh).json()
        allowed = [r for r in logs if r["resource_type"] == "messages" and r["result"] == "allowed"]
        self.assertEqual(len(allowed), 1)
        self.assertNotIn(contact["phone"], str(logs))
        self.assertEqual(self.client.patch(self.link, headers=self.sh, json={"can_use_messages": False}).status_code, 200)
        for endpoint in ["/contacts", "/call-records"]:
            self.assertEqual(self.client.get(self.base + endpoint, headers=self.fh).status_code, 403)
        self.assertEqual(self.client.delete(f"/api/v1/contacts/{contact['id']}", headers=self.fh).status_code, 403)
        self.assertEqual(self.client.post(self.base + "/contacts", headers=self.fh, json={"name": "不允許", "relationship": "家人", "phone": "0912345678"}).status_code, 403)
        self.assertEqual(self.client.post(self.base + "/call-records", headers=self.fh, json={"contact_id": contact["id"], "source": "button", "idempotency_key": str(uuid4())}).status_code, 403)
        self.assertEqual(self.client.get(self.base + "/contacts", headers=self.sh).status_code, 200)

    def test_link_existing_account_and_invalid_link(self):
        contact = self.contact(family_account_id=self.family["account_id"])
        self.assertEqual(contact["family_account_id"], self.family["account_id"])
        response = self.client.post(self.base + "/contacts", headers=self.sh, json={"name": "其他", "relationship": "家人", "phone": "0912345678", "family_account_id": self.other["account_id"]})
        self.assertEqual(response.status_code, 403)
        auto = self.contact(name="測試使用者", relationship="女兒")
        self.assertEqual(auto["family_account_id"], self.family["account_id"])

    def test_call_state_time_snapshot_and_soft_delete(self):
        contact = self.contact()
        call = self.call(contact["id"], source="voice")
        self.assertEqual(call["source"], "voice")
        endpoint = f"/api/v1/call-records/{call['id']}"
        self.assertEqual(self.client.patch(endpoint, headers=self.sh, json={"status": "connected"}).status_code, 409)
        start = datetime(2026, 9, 11, 0, 0, tzinfo=timezone.utc)
        for state, offset in [("ringing", 0), ("connected", 3), ("ended", 48)]:
            with patch("app.contact_calls.utc_now", return_value=start + timedelta(seconds=offset)):
                response = self.client.patch(endpoint, headers=self.sh, json={"status": state})
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["duration_seconds"], 45)
        self.assertEqual(self.client.patch(endpoint, headers=self.sh, json={"status": "ended"}).json()["duration_seconds"], 45)
        self.assertEqual(self.client.patch(endpoint, headers=self.sh, json={"status": "connected"}).status_code, 409)
        self.assertEqual(self.client.patch(endpoint, headers=self.sh, json={"status": "ended", "duration_seconds": 999}).status_code, 422)
        self.assertEqual(self.client.patch(endpoint, headers=self.fh, json={"status": "ended"}).status_code, 403)
        self.client.patch(f"/api/v1/contacts/{contact['id']}", headers=self.sh, json={"name": "已改名"})
        self.assertEqual(self.client.delete(f"/api/v1/contacts/{contact['id']}", headers=self.sh).status_code, 200)
        self.assertEqual(self.client.get(self.base + "/contacts", headers=self.sh).json(), [])
        history = self.client.get(self.base + "/call-records", headers=self.fh).json()
        self.assertEqual(history[0]["name_snapshot"], "測試女兒")
        self.assertEqual(history[0]["contact_id"], contact["id"])

    def test_call_idempotency_concurrent_and_terminal_states(self):
        contact = self.contact()
        payload = {"contact_id": contact["id"], "source": "button", "idempotency_key": str(uuid4())}
        def create(_):
            return self.client.post(self.base + "/call-records", headers=self.sh, json=payload)
        with ThreadPoolExecutor(max_workers=3) as pool:
            responses = list(pool.map(create, range(3)))
        self.assertTrue(all(r.status_code == 201 for r in responses))
        self.assertEqual(len({r.json()["id"] for r in responses}), 1)
        self.assertEqual(len(self.client.get(self.base + "/call-records", headers=self.sh).json()), 1)
        self.assertEqual(self.client.post(self.base + "/call-records", headers=self.sh, json={**payload, "source": "voice"}).status_code, 409)
        for status in ["cancelled", "failed"]:
            record = self.call(contact["id"])
            endpoint = f"/api/v1/call-records/{record['id']}"
            payload = {"status": status, **({"failure_code": "demo_failure"} if status == "failed" else {})}
            response = self.client.patch(endpoint, headers=self.sh, json=payload)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["duration_seconds"], 0)
            self.assertIsNotNone(response.json()["ended_at"])
            self.assertEqual(self.client.patch(endpoint, headers=self.sh, json={"status": "ringing"}).status_code, 409)
        latest = self.client.get(self.base + "/call-records?limit=1", headers=self.fh).json()
        earlier = self.client.get(self.base + f"/call-records?limit=1&before_id={latest[0]['id']}", headers=self.fh).json()
        self.assertLess(earlier[0]["id"], latest[0]["id"])

    def test_inactive_contacts_cannot_be_called_or_duplicate_reactivated(self):
        contact = self.contact()
        self.client.delete(f"/api/v1/contacts/{contact['id']}", headers=self.sh)
        replacement = self.contact()
        self.assertNotEqual(contact["id"], replacement["id"])
        self.assertEqual(self.client.patch(f"/api/v1/contacts/{contact['id']}", headers=self.sh, json={"is_active": True}).status_code, 409)
        self.assertEqual(self.client.post(self.base + "/call-records", headers=self.sh, json={"contact_id": contact["id"], "source": "button", "idempotency_key": str(uuid4())}).status_code, 409)
        self.assertEqual(self.client.post(f"/api/v1/seniors/{self.other['profile_id']}/call-records", headers=self.oh, json={"contact_id": replacement["id"], "source": "button", "idempotency_key": str(uuid4())}).status_code, 403)

    def test_emergency_is_confirmed_demo_only(self):
        payload = {"system_target": "119", "source": "emergency", "idempotency_key": str(uuid4())}
        self.assertEqual(self.client.post(self.base + "/call-records", headers=self.sh, json=payload).status_code, 422)
        record = self.call(system_target="119", source="emergency", emergency_confirmed=True)
        self.assertTrue(record["is_demo"])
        self.assertEqual(record["source"], "emergency")
        self.assertEqual(record["system_target"], "119")
        self.assertIsNone(record["provider_reference"])
        self.assertEqual(self.client.post(self.base + "/call-records", headers=self.sh, json={**payload, "emergency_confirmed": True, "is_demo": False}).status_code, 422)

    @patch("scripts.seed_contacts.settings", replace(settings, app_env="development"))
    def test_demo_seed_idempotent_and_production_guard(self):
        with self.session_factory.begin() as db:
            db.get(UserAccount, self.senior["account_id"]).email = "senior@vocare.demo"
            db.get(UserAccount, self.family["account_id"]).email = "family@vocare.demo"
        ensure_demo_contacts(main_module.service)
        ensure_demo_contacts(main_module.service)
        with self.session_factory() as session:
            rows = session.scalars(select(SeniorContact)).all()
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0].family_account_id, self.family["account_id"])
        self.client.delete(f"/api/v1/contacts/{rows[0].id}", headers=self.sh)
        ensure_demo_contacts(main_module.service)
        self.assertEqual(len(self.client.get(self.base + "/contacts", headers=self.sh).json()), 2)
        with patch("scripts.seed_contacts.settings") as config:
            config.app_env = "production"
            with self.assertRaises(RuntimeError): ensure_demo_contacts(main_module.service)
