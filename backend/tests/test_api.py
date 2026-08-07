from __future__ import annotations

import os
import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

import app.main as main_module
from app.models import Base
from app.services import VoCareService


TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://vocare_user:vocare_password@127.0.0.1:5432/vocare_test",
)
if TEST_DATABASE_URL.startswith("postgresql://"):
    TEST_DATABASE_URL = TEST_DATABASE_URL.replace(
        "postgresql://", "postgresql+psycopg://", 1
    )


class VoCareApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        database_name = make_url(TEST_DATABASE_URL).database or ""
        is_ephemeral_pglite = os.getenv("VOCARE_TEST_EPHEMERAL_PGLITE") == "1"
        if not database_name.endswith("_test") and not is_ephemeral_pglite:
            raise RuntimeError("TEST_DATABASE_URL 必須指向名稱以 _test 結尾的測試資料庫")
        connect_args = {"prepare_threshold": None} if is_ephemeral_pglite else {}
        cls.engine = create_engine(
            TEST_DATABASE_URL, pool_pre_ping=True, connect_args=connect_args
        )
        cls.session_factory = sessionmaker(
            bind=cls.engine, autoflush=False, expire_on_commit=False
        )

    @classmethod
    def tearDownClass(cls) -> None:
        if os.getenv("VOCARE_TEST_KEEP_SCHEMA") != "1":
            Base.metadata.drop_all(cls.engine)
        cls.engine.dispose()

    def setUp(self) -> None:
        Base.metadata.drop_all(self.engine)
        Base.metadata.create_all(self.engine)
        main_module.service = VoCareService(self.session_factory)

    def test_authenticated_v05_flow(self) -> None:
        with TestClient(main_module.app) as client:
            self.assertEqual(client.get("/api/v1/seniors").status_code, 401)

            senior_response = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "API 測試長者",
                    "birth_date": "1950-01-01",
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "api-senior@example.com",
                    "password": "SeniorPassword123!",
                },
            )
            family_response = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "API 測試家屬",
                    "relationship_label": "女兒",
                    "phone": None,
                    "email": "api-family@example.com",
                    "password": "FamilyPassword123!",
                },
            )
            self.assertEqual(senior_response.status_code, 201)
            self.assertEqual(family_response.status_code, 201)
            senior_data = senior_response.json()
            family_data = family_response.json()
            senior_id = senior_data["user"]["profile_id"]
            family_id = family_data["user"]["profile_id"]
            senior_headers = {
                "Authorization": f"Bearer {senior_data['access_token']}"
            }
            family_headers = {
                "Authorization": f"Bearer {family_data['access_token']}"
            }

            link_response = client.post(
                "/api/v1/family-links",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "family_member_id": family_id,
                    "can_view_health": True,
                    "can_receive_alerts": True,
                },
            )
            self.assertEqual(link_response.status_code, 201)

            reminder_response = client.post(
                "/api/v1/reminders",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "reminder_type": "hydration",
                    "title": "喝水",
                    "description": "喝 250 ml",
                    "scheduled_at": datetime(
                        2026, 8, 7, 8, 0, tzinfo=timezone.utc
                    ).isoformat(),
                    "missed_after_minutes": 30,
                },
            )
            self.assertEqual(reminder_response.status_code, 201)
            reminder_id = reminder_response.json()["id"]
            snooze_response = client.patch(
                f"/api/v1/reminders/{reminder_id}",
                headers=senior_headers,
                json={"status": "snoozed", "snooze_minutes": 10},
            )
            self.assertEqual(snooze_response.status_code, 200)
            self.assertEqual(snooze_response.json()["status"], "snoozed")

            life_response = client.post(
                "/api/v1/life-statuses",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "category": "hydration",
                    "amount_ml": 250,
                    "recorded_at": "2026-08-07T04:00:00+00:00",
                },
            )
            self.assertEqual(life_response.status_code, 201)
            denied_response = client.post(
                "/api/v1/life-statuses",
                headers=family_headers,
                json={
                    "senior_id": senior_id,
                    "category": "hydration",
                    "amount_ml": 250,
                },
            )
            self.assertEqual(denied_response.status_code, 403)

            summary_response = client.get(
                f"/api/v1/seniors/{senior_id}/daily-summary",
                headers=family_headers,
                params={"date": date(2026, 8, 7).isoformat()},
            )
            self.assertEqual(summary_response.status_code, 200)
            self.assertEqual(summary_response.json()["hydration_total_ml"], 250)
            self.assertEqual(summary_response.json()["reminder_snoozed"], 1)

    def test_v06_session_invitation_settings_and_audit_flow(self) -> None:
        with TestClient(main_module.app) as client:
            senior = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "邀請測試長者",
                    "birth_date": None,
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "v06-senior@example.com",
                    "password": "SeniorPassword123!",
                },
            ).json()
            family = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "邀請測試家屬",
                    "relationship_label": "女兒",
                    "phone": None,
                    "email": "v06-family@example.com",
                    "password": "FamilyPassword123!",
                },
            ).json()
            senior_headers = {
                "Authorization": f"Bearer {senior['access_token']}"
            }
            family_headers = {
                "Authorization": f"Bearer {family['access_token']}"
            }
            senior_id = senior["user"]["profile_id"]

            invitation_response = client.post(
                f"/api/v1/seniors/{senior_id}/family-invitations",
                headers=senior_headers,
                json={
                    "can_view_health": True,
                    "can_receive_alerts": False,
                    "expires_in_hours": 24,
                },
            )
            self.assertEqual(invitation_response.status_code, 201)
            invitation_code = invitation_response.json()["invitation_code"]

            redeem_response = client.post(
                "/api/v1/family-invitations/redeem",
                headers=family_headers,
                json={"invitation_code": invitation_code},
            )
            self.assertEqual(redeem_response.status_code, 200)
            self.assertFalse(redeem_response.json()["can_receive_alerts"])
            repeated_redeem = client.post(
                "/api/v1/family-invitations/redeem",
                headers=family_headers,
                json={"invitation_code": invitation_code},
            )
            self.assertEqual(repeated_redeem.status_code, 409)

            settings_response = client.patch(
                f"/api/v1/seniors/{senior_id}/settings",
                headers=senior_headers,
                json={
                    "font_scale": 1.4,
                    "microphone_enabled": True,
                    "do_not_disturb_start": "22:00:00",
                    "do_not_disturb_end": "07:00:00",
                },
            )
            self.assertEqual(settings_response.status_code, 200)
            self.assertEqual(settings_response.json()["font_scale"], 1.4)

            summary_response = client.get(
                f"/api/v1/seniors/{senior_id}/daily-summary",
                headers=family_headers,
                params={"date": "2026-08-07"},
            )
            self.assertEqual(summary_response.status_code, 200)
            access_logs = client.get(
                f"/api/v1/seniors/{senior_id}/access-logs",
                headers=senior_headers,
            )
            self.assertEqual(access_logs.status_code, 200)
            self.assertEqual(len(access_logs.json()), 1)
            self.assertEqual(
                access_logs.json()[0]["resource_type"], "daily_summary"
            )

            refresh_response = client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": family["refresh_token"]},
            )
            self.assertEqual(refresh_response.status_code, 200)
            refreshed = refresh_response.json()
            self.assertNotEqual(
                refreshed["refresh_token"], family["refresh_token"]
            )
            old_refresh_response = client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": family["refresh_token"]},
            )
            self.assertEqual(old_refresh_response.status_code, 401)

            refreshed_headers = {
                "Authorization": f"Bearer {refreshed['access_token']}"
            }
            logout_response = client.post(
                "/api/v1/auth/logout", headers=refreshed_headers
            )
            self.assertEqual(logout_response.status_code, 204)
            self.assertEqual(
                client.get("/api/v1/auth/me", headers=refreshed_headers).status_code,
                401,
            )

            password_response = client.post(
                "/api/v1/auth/change-password",
                headers=senior_headers,
                json={
                    "current_password": "SeniorPassword123!",
                    "new_password": "NewSeniorPassword456!",
                },
            )
            self.assertEqual(password_response.status_code, 204)
            self.assertEqual(
                client.get("/api/v1/auth/me", headers=senior_headers).status_code,
                401,
            )
            self.assertEqual(
                client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "v06-senior@example.com",
                        "password": "SeniorPassword123!",
                    },
                ).status_code,
                401,
            )
            self.assertEqual(
                client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "v06-senior@example.com",
                        "password": "NewSeniorPassword456!",
                    },
                ).status_code,
                200,
            )

    def test_v07_profile_recovery_and_weekly_trend_flow(self) -> None:
        with TestClient(main_module.app) as client:
            senior = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "v0.7 長者",
                    "birth_date": None,
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "v07-senior@example.com",
                    "password": "OldPassword123!",
                },
            ).json()
            family = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "v0.7 家屬",
                    "relationship_label": "兒子",
                    "phone": None,
                    "email": "v07-family@example.com",
                    "password": "FamilyPassword123!",
                },
            ).json()
            senior_headers = {
                "Authorization": f"Bearer {senior['access_token']}"
            }
            family_headers = {
                "Authorization": f"Bearer {family['access_token']}"
            }
            senior_id = senior["user"]["profile_id"]

            updated = client.patch(
                f"/api/v1/seniors/{senior_id}",
                headers=senior_headers,
                json={"name": "v0.7 新姓名", "phone": "0912-345-678"},
            )
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(updated.json()["name"], "v0.7 新姓名")
            denied = client.patch(
                f"/api/v1/seniors/{senior_id}",
                headers=family_headers,
                json={"name": "冒用姓名"},
            )
            self.assertEqual(denied.status_code, 403)

            trend = client.get(
                f"/api/v1/seniors/{senior_id}/weekly-trend",
                headers=senior_headers,
                params={"end_date": "2026-08-07"},
            )
            self.assertEqual(trend.status_code, 200)
            self.assertEqual(trend.json()["start_date"], "2026-08-01")
            self.assertEqual(len(trend.json()["days"]), 7)

            missing_request = client.post(
                "/api/v1/auth/forgot-password",
                json={"email": "missing@example.com"},
            )
            self.assertEqual(missing_request.status_code, 202)
            self.assertNotIn("reset_token", missing_request.json())

            reset_request = client.post(
                "/api/v1/auth/forgot-password",
                json={"email": "V07-SENIOR@example.com"},
            )
            self.assertEqual(reset_request.status_code, 202)
            reset_token = reset_request.json().get("reset_token")
            self.assertIsNotNone(reset_token)
            reset = client.post(
                "/api/v1/auth/reset-password",
                json={
                    "reset_token": reset_token,
                    "new_password": "NewPassword456!",
                },
            )
            self.assertEqual(reset.status_code, 204)
            self.assertEqual(
                client.get("/api/v1/auth/me", headers=senior_headers).status_code,
                401,
            )
            self.assertEqual(
                client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "v07-senior@example.com",
                        "password": "OldPassword123!",
                    },
                ).status_code,
                401,
            )
            self.assertEqual(
                client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "v07-senior@example.com",
                        "password": "NewPassword456!",
                    },
                ).status_code,
                200,
            )

    def test_v1_health_error_contract_and_request_controls(self) -> None:
        with patch.object(main_module, "check_database", return_value=None) as db_check:
            with TestClient(main_module.app) as client:
                live = client.get(
                    "/health/live", headers={"X-Request-ID": "request-123456"}
                )
                self.assertEqual(live.status_code, 200)
                self.assertEqual(live.json()["version"], "1.0.0")
                self.assertEqual(live.headers["X-Request-ID"], "request-123456")
                self.assertEqual(live.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(live.headers["X-Frame-Options"], "DENY")

                ready = client.get("/health/ready")
                self.assertEqual(ready.status_code, 200)
                self.assertEqual(ready.json()["checks"]["database"], "ok")

                unauthenticated = client.get("/api/v1/seniors")
                self.assertEqual(unauthenticated.status_code, 401)
                self.assertEqual(
                    unauthenticated.json()["error"]["code"], "unauthenticated"
                )
                self.assertEqual(
                    unauthenticated.json()["request_id"],
                    unauthenticated.headers["X-Request-ID"],
                )

                invalid = client.post(
                    "/api/v1/auth/login", json={"email": "not-an-email"}
                )
                self.assertEqual(invalid.status_code, 422)
                self.assertEqual(invalid.json()["error"]["code"], "validation_error")
                self.assertTrue(invalid.json()["error"]["details"])

                oversized = client.post(
                    "/api/v1/auth/login",
                    content=b"x" * (main_module.settings.max_request_body_bytes + 1),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(oversized.status_code, 413)
                self.assertEqual(
                    oversized.json()["error"]["code"], "payload_too_large"
                )

                def streamed_body():
                    yield b"x" * main_module.settings.max_request_body_bytes
                    yield b"x"

                streamed_oversized = client.post(
                    "/api/v1/auth/login",
                    content=streamed_body(),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(streamed_oversized.status_code, 413)
                self.assertEqual(
                    streamed_oversized.json()["error"]["code"],
                    "payload_too_large",
                )

                db_check.side_effect = RuntimeError("database unavailable")
                unavailable = client.get("/health/ready")
                self.assertEqual(unavailable.status_code, 503)
                self.assertEqual(
                    unavailable.json()["error"]["code"], "database_unavailable"
                )

                registered = client.post(
                    "/api/v1/auth/register/senior",
                    json={
                        "name": "錯誤處理測試",
                        "birth_date": None,
                        "phone": None,
                        "preferred_language": "zh-TW",
                        "email": "v08-errors@example.com",
                        "password": "ErrorTestPassword123!",
                    },
                ).json()
                headers = {
                    "Authorization": f"Bearer {registered['access_token']}"
                }
                with patch.object(
                    main_module.service,
                    "list_accessible_seniors",
                    side_effect=RuntimeError("sensitive database detail"),
                ):
                    internal_error = client.get(
                        "/api/v1/seniors", headers=headers
                    )
                self.assertEqual(internal_error.status_code, 500)
                self.assertEqual(
                    internal_error.json()["error"]["code"], "internal_error"
                )
                self.assertNotIn("sensitive", internal_error.text)


if __name__ == "__main__":
    unittest.main()
