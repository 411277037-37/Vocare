from __future__ import annotations

import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import inspect, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.database import create_database_engine
from app.models import Alert, Base, PasswordResetToken, UserAccount
from app.schemas import AuthUser
from app.security import InvalidTokenError, create_access_token, decode_access_token
from app.services import (
    AuthenticationError,
    AuthorizationError,
    ConflictError,
    VoCareService,
)


TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://vocare_user:vocare_password@127.0.0.1:5432/vocare_test",
)
if TEST_DATABASE_URL.startswith("postgresql://"):
    TEST_DATABASE_URL = TEST_DATABASE_URL.replace(
        "postgresql://", "postgresql+psycopg://", 1
    )


class VoCareServiceTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        database_name = make_url(TEST_DATABASE_URL).database or ""
        is_ephemeral_pglite = os.getenv("VOCARE_TEST_EPHEMERAL_PGLITE") == "1"
        if not database_name.endswith("_test") and not is_ephemeral_pglite:
            raise RuntimeError("TEST_DATABASE_URL 必須指向名稱以 _test 結尾的測試資料庫")
        # The app's own engine settings, including the UTC session timezone, so
        # the results do not depend on the test server's default timezone.
        cls.engine = create_database_engine(TEST_DATABASE_URL)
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
        self.service = VoCareService(self.session_factory)

        self.senior = self.service.create_senior(
            {
                "name": "測試長者",
                "birth_date": date(1950, 1, 1),
                "phone": None,
                "preferred_language": "zh-TW",
            }
        )
        self.family = self.service.create_family_member(
            {
                "name": "測試家屬",
                "relationship_label": "女兒",
                "phone": None,
                "email": None,
            }
        )
        self.service.link_family(
            {
                "senior_id": self.senior["id"],
                "family_member_id": self.family["id"],
                "can_view_health": True,
                "can_receive_alerts": True,
            }
        )

    def test_database_is_postgresql_and_reminders_use_jsonb(self) -> None:
        self.assertEqual(self.engine.dialect.name, "postgresql")
        columns = {
            column["name"]: column
            for column in inspect(self.engine).get_columns("medications")
        }
        self.assertEqual(str(columns["reminder_times"]["type"]), "JSONB")
        self.assertIn("user_accounts", inspect(self.engine).get_table_names())
        self.assertIn("reminders", inspect(self.engine).get_table_names())
        self.assertIn("life_statuses", inspect(self.engine).get_table_names())

    def test_registration_login_and_password_hash(self) -> None:
        account = self.service.register_senior(
            {
                "name": "登入測試長者",
                "birth_date": date(1955, 5, 5),
                "phone": None,
                "preferred_language": "zh-TW",
                "email": "Senior@Example.com",
                "password": "correct-password",
            }
        )

        logged_in = self.service.authenticate(
            "senior@example.com", "correct-password"
        )
        self.assertEqual(logged_in["account_id"], account["account_id"])
        self.assertEqual(logged_in["role"], "senior")

        with self.session_factory() as session:
            stored = session.get(UserAccount, account["account_id"])
            self.assertNotEqual(stored.password_hash, "correct-password")
            self.assertTrue(stored.password_hash.startswith("$argon2"))
            self.assertIsNotNone(stored.last_login_at)

        with self.assertRaises(AuthenticationError):
            self.service.authenticate("senior@example.com", "wrong-password")

    def test_duplicate_account_email_is_rejected_case_insensitively(self) -> None:
        payload = {
            "name": "測試註冊",
            "birth_date": None,
            "phone": None,
            "preferred_language": "zh-TW",
            "email": "same@example.com",
            "password": "password-123",
        }
        self.service.register_senior(payload)
        payload["email"] = "SAME@example.com"
        with self.assertRaises(ConflictError):
            self.service.register_senior(payload)

    def test_jwt_round_trip_contains_server_identity(self) -> None:
        session_id = str(uuid4())
        token, expires_in = create_access_token(
            account_id=12,
            role="family",
            profile_id=34,
            session_id=session_id,
        )
        claims = decode_access_token(token)
        self.assertEqual(expires_in, 900)
        self.assertEqual(
            claims,
            {
                "account_id": 12,
                "role": "family",
                "profile_id": 34,
                "session_id": session_id,
            },
        )
        with self.assertRaises(InvalidTokenError):
            decode_access_token(token + "tampered")

    def test_refresh_token_rotation_logout_and_password_change(self) -> None:
        account = self.service.register_senior(
            {
                "name": "工作階段測試",
                "birth_date": None,
                "phone": None,
                "preferred_language": "zh-TW",
                "email": "session@example.com",
                "password": "old-password-123",
            }
        )
        first_session = self.service.create_auth_session(account["account_id"])
        refreshed = self.service.refresh_auth_session(first_session["refresh_token"])
        self.assertEqual(refreshed["session_id"], first_session["session_id"])
        self.assertNotEqual(refreshed["refresh_token"], first_session["refresh_token"])
        # Reuse within settings.refresh_reuse_grace_seconds is a tab race (test_auth_security); after it, theft.
        # A second session, so this one stays for the password change below.
        from app.config import settings
        other = self.service.create_auth_session(account["account_id"])
        self.service.refresh_auth_session(other["refresh_token"])
        later = datetime.now(timezone.utc) + timedelta(seconds=settings.refresh_reuse_grace_seconds + 1)
        with patch("app.services.utc_now", return_value=later), self.assertRaises(AuthenticationError):
            self.service.refresh_auth_session(other["refresh_token"])

        user = AuthUser(**account, session_id=refreshed["session_id"])
        self.service.change_password(user, "old-password-123", "new-password-456")
        with self.assertRaises(AuthenticationError):
            self.service.refresh_auth_session(refreshed["refresh_token"])
        self.assertEqual(
            self.service.authenticate("session@example.com", "new-password-456")[
                "account_id"
            ],
            account["account_id"],
        )

    def test_password_reset_is_one_time_and_revokes_sessions(self) -> None:
        account = self.service.register_senior(
            {
                "name": "密碼重設長者",
                "birth_date": None,
                "phone": None,
                "preferred_language": "zh-TW",
                "email": "reset@example.com",
                "password": "old-password-123",
            }
        )
        auth_session = self.service.create_auth_session(account["account_id"])
        reset_token = self.service.request_password_reset("RESET@example.com")
        self.assertIsNotNone(reset_token)

        with self.session_factory() as session:
            stored = session.query(PasswordResetToken).one()
            self.assertNotEqual(stored.token_hash, reset_token)
            self.assertEqual(len(stored.token_hash), 64)

        self.service.reset_password(reset_token, "new-password-456")
        with self.assertRaises(AuthenticationError):
            self.service.reset_password(reset_token, "another-password-789")
        with self.assertRaises(AuthenticationError):
            self.service.refresh_auth_session(auth_session["refresh_token"])
        with self.assertRaises(AuthenticationError):
            self.service.authenticate("reset@example.com", "old-password-123")
        self.assertEqual(
            self.service.authenticate("reset@example.com", "new-password-456")[
                "account_id"
            ],
            account["account_id"],
        )
        self.assertIsNone(self.service.request_password_reset("missing@example.com"))

    def test_expired_password_reset_token_is_rejected(self) -> None:
        self.service.register_family(
            {
                "name": "過期 Token 家屬",
                "relationship_label": "女兒",
                "phone": None,
                "email": "expired@example.com",
                "password": "old-password-123",
            }
        )
        reset_token = self.service.request_password_reset("expired@example.com")
        with self.session_factory.begin() as session:
            stored = session.query(PasswordResetToken).one()
            stored.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        with self.assertRaises(AuthenticationError):
            self.service.reset_password(reset_token, "new-password-456")

    def test_profile_updates_are_restricted_to_the_owner(self) -> None:
        senior_account = self.service.register_senior(
            {
                "name": "原長者姓名",
                "birth_date": None,
                "phone": None,
                "preferred_language": "zh-TW",
                "email": "profile-senior@example.com",
                "password": "password-123",
            }
        )
        family_account = self.service.register_family(
            {
                "name": "原家屬姓名",
                "relationship_label": "女兒",
                "phone": None,
                "email": "profile-family@example.com",
                "password": "password-123",
            }
        )
        senior_user = AuthUser(**senior_account)
        family_user = AuthUser(**family_account)

        senior = self.service.update_senior_profile(
            senior_user,
            senior_account["profile_id"],
            {"name": "新長者姓名", "preferred_language": "en-US"},
        )
        family = self.service.update_family_profile(
            family_user,
            family_account["profile_id"],
            {"name": "新家屬姓名", "phone": "0912-000-000"},
        )
        self.assertEqual(senior["name"], "新長者姓名")
        self.assertEqual(senior["preferred_language"], "en-US")
        self.assertEqual(family["phone"], "0912-000-000")
        self.assertEqual(
            self.service.get_senior_settings(senior_account["profile_id"])[
                "interface_language"
            ],
            "en-US",
        )
        with self.assertRaises(AuthorizationError):
            self.service.update_senior_profile(
                family_user, senior_account["profile_id"], {"name": "冒用"}
            )

    def test_single_use_family_invitation_preserves_permissions(self) -> None:
        invitation = self.service.create_family_invitation(
            self.senior["id"],
            {
                "can_view_health": False,
                "can_receive_alerts": True,
                "expires_in_hours": 24,
            },
        )
        account = self.service.register_family(
            {
                "name": "受邀家屬",
                "relationship_label": "兒子",
                "phone": None,
                "email": "invitee@example.com",
                "password": "password-123",
            }
        )
        family_user = AuthUser(**account)
        link = self.service.redeem_family_invitation(
            family_user, invitation["invitation_code"]
        )
        self.assertFalse(link["can_view_health"])
        self.assertFalse(link["can_receive_alerts"])
        with self.assertRaises(ConflictError):
            self.service.redeem_family_invitation(
                family_user, invitation["invitation_code"]
            )

    def test_senior_settings_and_family_access_log(self) -> None:
        updated = self.service.update_senior_settings(
            self.senior["id"],
            {
                "interface_language": "zh-TW",
                "timezone": "Asia/Taipei",
                "font_scale": 1.5,
                "microphone_enabled": True,
            },
        )
        self.assertEqual(float(updated["font_scale"]), 1.5)
        self.assertTrue(updated["microphone_enabled"])

        account = self.service.register_family(
            {
                "name": "查閱家屬",
                "relationship_label": "女兒",
                "phone": None,
                "email": "auditor@example.com",
                "password": "password-123",
            }
        )
        self.service.link_family(
            {
                "senior_id": self.senior["id"],
                "family_member_id": account["profile_id"],
                "can_view_health": True,
                "can_receive_alerts": True,
            }
        )
        family_user = AuthUser(**account)
        self.service.record_data_access(
            family_user, self.senior["id"], "daily_summary"
        )
        logs = self.service.list_data_access_logs(self.senior["id"])
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0]["actor_name"], "查閱家屬")
        self.assertEqual(logs[0]["resource_type"], "daily_summary")

    def test_unlinked_family_is_denied_by_authorization_layer(self) -> None:
        other_family = self.service.create_family_member(
            {
                "name": "未綁定家屬",
                "relationship_label": "其他",
                "phone": None,
                "email": None,
            }
        )
        user = AuthUser(
            account_id=999,
            email="other@example.com",
            name="未綁定家屬",
            role="family",
            profile_id=other_family["id"],
            is_active=True,
            created_at=datetime.now(timezone.utc),
        )

        with self.assertRaises(AuthorizationError):
            self.service.authorize_senior_access(
                user, self.senior["id"], "health"
            )

    def test_family_cannot_impersonate_another_family_to_handle_alert(self) -> None:
        alert = self.service.create_alert(
            {
                "senior_id": self.senior["id"],
                "alert_type": "device",
                "severity": "warning",
                "title": "裝置離線",
                "message": "裝置已離線",
            }
        )
        user = AuthUser(
            account_id=1,
            email="family@example.com",
            name="測試家屬",
            role="family",
            profile_id=self.family["id"],
            is_active=True,
            created_at=datetime.now(timezone.utc),
        )

        with self.assertRaises(AuthorizationError):
            self.service.authorize_alert_update(
                user, alert["id"], self.family["id"] + 100
            )

    def test_medication_flow_updates_daily_summary_in_taiwan_timezone(self) -> None:
        medication = self.service.create_medication(
            {
                "senior_id": self.senior["id"],
                "name": "血壓藥",
                "dosage": "1 顆",
                "instruction": "飯後",
                "reminder_times": ["08:00"],
            }
        )
        scheduled_at = datetime(2026, 8, 7, 0, 30, tzinfo=timezone.utc)
        self.service.record_medication(
            {
                "medication_id": medication["id"],
                "scheduled_at": scheduled_at,
                "status": "taken",
                "taken_at": scheduled_at,
                "note": None,
            }
        )

        summary = self.service.daily_summary(
            self.senior["id"], date(2026, 8, 7)
        )

        self.assertEqual(summary["medication_total"], 1)
        self.assertEqual(summary["medication_taken"], 1)
        self.assertEqual(summary["medication_missed"], 0)

    def test_need_help_check_in_creates_critical_alert(self) -> None:
        check_in = self.service.create_check_in(
            {
                "senior_id": self.senior["id"],
                "status": "need_help",
                "help_type": "discomfort",
                "note": "我有點不舒服",
                "checked_at": datetime.now(timezone.utc),
            }
        )

        alerts = self.service.list_alerts(self.senior["id"], "open")

        self.assertEqual(len(alerts), 1)
        self.assertEqual(check_in["help_type"], "discomfort")
        self.assertEqual(alerts[0]["severity"], "critical")
        self.assertEqual(alerts[0]["alert_type"], "fall")

    def test_duplicate_help_type_within_five_minutes_creates_one_alert(self) -> None:
        occurred_at = datetime.now(timezone.utc)
        for offset in (0, 60):
            self.service.create_check_in(
                {
                    "senior_id": self.senior["id"],
                    "status": "need_help",
                    "help_type": "family_assistance",
                    "note": "請家人來幫我",
                    "checked_at": occurred_at + timedelta(seconds=offset),
                }
            )

        check_ins = self.service.list_check_ins(self.senior["id"])
        alerts = self.service.list_alerts(self.senior["id"])
        self.assertEqual(len(check_ins), 2)
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["title"], "長者請求家人協助")

    def test_linked_family_can_resolve_alert(self) -> None:
        alert = self.service.create_alert(
            {
                "senior_id": self.senior["id"],
                "alert_type": "device",
                "severity": "warning",
                "title": "裝置離線",
                "message": "裝置已離線",
            }
        )

        updated = self.service.update_alert(
            alert["id"],
            {"status": "resolved", "family_member_id": self.family["id"]},
        )

        self.assertEqual(updated["status"], "resolved")
        self.assertIsNotNone(updated["handled_at"])
        self.assertEqual(
            updated["handled_by_family_member_id"], self.family["id"]
        )
        reloaded = self.service.list_alerts(self.senior["id"], "resolved")
        self.assertEqual(len(reloaded), 1)
        self.assertEqual(reloaded[0]["handled_at"], updated["handled_at"])

    def test_unlinked_family_cannot_send_message(self) -> None:
        other_family = self.service.create_family_member(
            {
                "name": "陌生家屬",
                "relationship_label": "其他",
                "phone": None,
                "email": None,
            }
        )

        with self.assertRaises(ConflictError):
            self.service.create_message(
                {
                    "senior_id": self.senior["id"],
                    "family_member_id": other_family["id"],
                    "sender_role": "family",
                    "content": "測試訊息",
                }
            )

    def test_duplicate_medication_report_is_rejected(self) -> None:
        medication = self.service.create_medication(
            {
                "senior_id": self.senior["id"],
                "name": "測試藥物",
                "dosage": "1 顆",
                "instruction": None,
                "reminder_times": ["20:00"],
            }
        )
        payload = {
            "medication_id": medication["id"],
            "scheduled_at": datetime(2026, 8, 7, 20, 0, tzinfo=timezone.utc),
            "status": "taken",
            "taken_at": None,
            "note": None,
        }
        self.service.record_medication(payload)

        with self.assertRaises(ConflictError):
            self.service.record_medication(payload)

    def test_senior_can_update_and_remove_family_permissions(self) -> None:
        senior_account = self.service.register_senior(
            {
                "name": "授權測試長者",
                "birth_date": None,
                "phone": None,
                "preferred_language": "zh-TW",
                "email": "permission-senior@example.com",
                "password": "password-123",
            }
        )
        senior_user = AuthUser(**senior_account)
        self.service.link_family(
            {
                "senior_id": senior_user.profile_id,
                "family_member_id": self.family["id"],
                "can_view_health": True,
                "can_receive_alerts": True,
            },
            senior_user.account_id,
        )
        family_user = AuthUser(
            account_id=1,
            email="family@example.com",
            name="測試家屬",
            role="family",
            profile_id=self.family["id"],
            is_active=True,
            created_at=datetime.now(timezone.utc),
        )
        updated = self.service.update_family_link(
            senior_user,
            senior_user.profile_id,
            self.family["id"],
            {"can_view_health": False},
        )
        self.assertFalse(updated["can_view_health"])
        with self.assertRaises(AuthorizationError):
            self.service.authorize_senior_access(
                family_user, senior_user.profile_id, "health"
            )

        self.service.delete_family_link(senior_user.profile_id, self.family["id"])
        with self.assertRaises(AuthorizationError):
            self.service.authorize_senior_access(family_user, senior_user.profile_id)

    def test_medication_can_be_updated_and_deactivated(self) -> None:
        medication = self.service.create_medication(
            {
                "senior_id": self.senior["id"],
                "name": "舊藥名",
                "dosage": "1 顆",
                "instruction": None,
                "reminder_times": ["08:00"],
            }
        )
        self.service.materialize_medication_schedule(
            self.senior["id"], date(2026, 8, 7)
        )
        updated = self.service.update_medication(
            medication["id"],
            {
                "name": "新藥名",
                "reminder_times": ["09:00"],
                "active": False,
            },
        )
        self.assertEqual(updated["name"], "新藥名")
        self.assertEqual(updated["reminder_times"], ["09:00"])
        self.assertFalse(updated["active"])
        self.assertEqual(
            self.service.list_medications(self.senior["id"], active_only=True), []
        )
        self.assertEqual(
            self.service.list_medication_records(self.senior["id"]), []
        )

    def test_medication_records_can_be_filtered_by_taiwan_date(self) -> None:
        medication = self.service.create_medication(
            {
                "senior_id": self.senior["id"],
                "name": "測試藥物",
                "dosage": "1 顆",
                "instruction": None,
                "reminder_times": ["08:00"],
            }
        )
        for scheduled_at in (
            datetime(2026, 8, 7, 15, 30, tzinfo=timezone.utc),
            datetime(2026, 8, 7, 16, 30, tzinfo=timezone.utc),
        ):
            self.service.record_medication(
                {
                    "medication_id": medication["id"],
                    "scheduled_at": scheduled_at,
                    "status": "taken",
                    "taken_at": scheduled_at,
                    "note": None,
                }
            )
        rows = self.service.list_medication_records(
            self.senior["id"], date(2026, 8, 7)
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["scheduled_at"].hour, 15)

    def test_check_ins_can_be_filtered_by_taiwan_date(self) -> None:
        for checked_at in (
            datetime(2026, 8, 7, 15, 30, tzinfo=timezone.utc),
            datetime(2026, 8, 7, 16, 30, tzinfo=timezone.utc),
        ):
            self.service.create_check_in(
                {
                    "senior_id": self.senior["id"],
                    "status": "safe",
                    "note": None,
                    "checked_at": checked_at,
                }
            )
        rows = self.service.list_check_ins(
            self.senior["id"], date(2026, 8, 7)
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["checked_at"].hour, 15)

    def test_only_message_recipient_can_mark_it_read(self) -> None:
        message = self.service.create_message(
            {
                "senior_id": self.senior["id"],
                "family_member_id": self.family["id"],
                "sender_role": "family",
                "content": "記得吃飯",
            }
        )
        family_user = AuthUser(
            account_id=1,
            email="family@example.com",
            name="測試家屬",
            role="family",
            profile_id=self.family["id"],
            is_active=True,
            created_at=datetime.now(timezone.utc),
        )
        senior_user = AuthUser(
            account_id=2,
            email="senior@example.com",
            name="測試長者",
            role="senior",
            profile_id=self.senior["id"],
            is_active=True,
            created_at=datetime.now(timezone.utc),
        )
        with self.assertRaises(AuthorizationError):
            self.service.mark_message_read(family_user, message["id"])
        updated = self.service.mark_message_read(senior_user, message["id"])
        self.assertIsNotNone(updated["read_at"])
        self.assertEqual(
            self.service.mark_message_read(senior_user, message["id"])["read_at"],
            updated["read_at"],
        )

    def test_resolved_alert_cannot_return_to_acknowledged(self) -> None:
        alert = self.service.create_alert(
            {
                "senior_id": self.senior["id"],
                "alert_type": "device",
                "severity": "warning",
                "title": "裝置離線",
                "message": "裝置已離線",
            }
        )
        self.service.update_alert(
            alert["id"],
            {"status": "resolved", "family_member_id": self.family["id"]},
        )
        with self.assertRaises(ConflictError):
            self.service.update_alert(
                alert["id"],
                {
                    "status": "acknowledged",
                    "family_member_id": self.family["id"],
                },
            )

    def test_medication_schedule_is_materialized_once_in_taiwan_timezone(self) -> None:
        medication = self.service.create_medication(
            {
                "senior_id": self.senior["id"],
                "name": "早晨藥物",
                "dosage": "1 顆",
                "instruction": None,
                "reminder_times": ["08:00", "20:00"],
            }
        )

        first = self.service.materialize_medication_schedule(
            self.senior["id"], date(2026, 8, 7)
        )
        second = self.service.materialize_medication_schedule(
            self.senior["id"], date(2026, 8, 7)
        )

        self.assertEqual(len(first), 2)
        self.assertEqual(len(second), 2)
        self.assertEqual({row["medication_id"] for row in first}, {medication["id"]})
        self.assertEqual(first[0]["scheduled_at"].hour, 0)
        self.assertEqual(first[1]["scheduled_at"].hour, 12)
        self.assertTrue(all(row["status"] == "pending" for row in first))

    def test_overdue_medication_creates_one_alert_and_late_dose_resolves_it(self) -> None:
        self.service.create_medication(
            {
                "senior_id": self.senior["id"],
                "name": "血壓藥",
                "dosage": "1 顆",
                "instruction": None,
                "reminder_times": ["08:00"],
            }
        )
        processed_at = datetime(2026, 8, 7, 1, 0, tzinfo=timezone.utc)

        first_result = self.service.process_due_reminders(processed_at)
        second_result = self.service.process_due_reminders(processed_at)
        records = self.service.list_medication_records(
            self.senior["id"], date(2026, 8, 7)
        )
        alerts = self.service.list_alerts(self.senior["id"])

        self.assertEqual(first_result["medication_missed"], 1)
        self.assertEqual(second_result["medication_missed"], 0)
        self.assertEqual(records[0]["status"], "missed")
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["alert_type"], "medication")

        updated = self.service.update_medication_record(
            records[0]["id"], {"status": "taken", "note": "稍後補服"}
        )
        resolved_alerts = self.service.list_alerts(self.senior["id"], "resolved")
        self.assertEqual(updated["status"], "taken")
        self.assertIsNotNone(updated["taken_at"])
        self.assertEqual(len(resolved_alerts), 1)

    def test_medication_can_be_snoozed_before_completion(self) -> None:
        self.service.create_medication(
            {
                "senior_id": self.senior["id"],
                "name": "晚間藥物",
                "dosage": "1 顆",
                "instruction": None,
                "reminder_times": ["20:00"],
            }
        )
        record = self.service.materialize_medication_schedule(
            self.senior["id"], date(2026, 8, 7)
        )[0]

        snoozed = self.service.update_medication_record(
            record["id"], {"status": "snoozed", "snooze_minutes": 15}
        )
        taken = self.service.update_medication_record(
            record["id"], {"status": "taken"}
        )

        self.assertEqual(snoozed["status"], "snoozed")
        self.assertIsNotNone(snoozed["snoozed_until"])
        self.assertEqual(taken["status"], "taken")
        self.assertIsNone(taken["snoozed_until"])

    def test_life_reminder_becomes_missed_and_can_be_completed_late(self) -> None:
        reminder = self.service.create_reminder(
            {
                "senior_id": self.senior["id"],
                "reminder_type": "appointment",
                "title": "回診",
                "description": "心臟內科",
                "scheduled_at": datetime(2026, 8, 7, 0, 0, tzinfo=timezone.utc),
                "missed_after_minutes": 30,
            }
        )

        result = self.service.process_due_reminders(
            datetime(2026, 8, 7, 0, 31, tzinfo=timezone.utc)
        )
        missed = self.service.list_reminders(
            self.senior["id"], date(2026, 8, 7), "missed"
        )[0]
        completed = self.service.update_reminder(
            reminder["id"], {"status": "completed"}
        )

        self.assertEqual(result["reminder_missed"], 1)
        self.assertEqual(missed["status"], "missed")
        self.assertEqual(completed["status"], "completed")
        self.assertIsNotNone(completed["completed_at"])

    def test_due_reminder_is_notified_once_and_survives_service_restart(self) -> None:
        due_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.service.create_reminder(
            {
                "senior_id": self.senior["id"],
                "reminder_type": "appointment",
                "title": "回診",
                "description": "攜帶健保卡",
                "location": "市立醫院",
                "scheduled_at": due_at,
                "missed_after_minutes": 30,
            }
        )

        first = self.service.process_due_reminders(due_at + timedelta(seconds=2))
        second = self.service.process_due_reminders(due_at + timedelta(seconds=2))
        restarted_service = VoCareService(self.session_factory)
        pending = restarted_service.list_reminder_notifications(
            self.senior["id"], pending_only=True
        )

        self.assertEqual(first["reminder_notified"], 1)
        self.assertEqual(second["reminder_notified"], 0)
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["location"], "市立醫院")
        self.assertEqual(pending[0]["action"], "notified")

    def test_concurrent_scans_create_one_notification(self) -> None:
        due_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.service.create_reminder(
            {
                "senior_id": self.senior["id"],
                "reminder_type": "other",
                "title": "同時掃描測試",
                "description": None,
                "location": None,
                "scheduled_at": due_at,
                "missed_after_minutes": 30,
            }
        )

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda _: VoCareService(self.session_factory).process_due_reminders(
                        due_at + timedelta(seconds=2)
                    ),
                    range(2),
                )
            )

        notifications = self.service.list_reminder_notifications(
            self.senior["id"]
        )
        self.assertEqual(sum(item["reminder_notified"] for item in results), 1)
        self.assertEqual(len(notifications), 1)

    def test_snooze_reappears_after_ten_minutes_and_completion_is_idempotent(self) -> None:
        due_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.service.create_reminder(
            {
                "senior_id": self.senior["id"],
                "reminder_type": "appointment",
                "title": "領藥",
                "description": None,
                "location": "藥局",
                "scheduled_at": due_at,
                "missed_after_minutes": 30,
            }
        )
        self.service.process_due_reminders(due_at + timedelta(seconds=2))
        first_notification = self.service.list_reminder_notifications(
            self.senior["id"], pending_only=True
        )[0]

        snoozed = self.service.update_reminder_notification(
            first_notification["id"], "snoozed"
        )
        self.assertEqual(snoozed["action"], "snoozed")
        self.assertAlmostEqual(
            (snoozed["snoozed_until"] - snoozed["action_at"]).total_seconds(),
            600,
            delta=1,
        )

        self.service.process_due_reminders(
            snoozed["snoozed_until"] + timedelta(seconds=1)
        )
        second_notification = self.service.list_reminder_notifications(
            self.senior["id"], pending_only=True
        )[0]
        self.assertNotEqual(second_notification["id"], first_notification["id"])
        completed = self.service.update_reminder_notification(
            second_notification["id"], "completed"
        )
        repeated = self.service.update_reminder_notification(
            second_notification["id"], "completed"
        )
        self.assertEqual(completed["action"], "completed")
        self.assertEqual(repeated["action_at"], completed["action_at"])
        self.assertEqual(
            self.service.list_reminders(self.senior["id"])[0]["status"],
            "completed",
        )

    def test_medication_notification_can_be_skipped_and_persists(self) -> None:
        medication = self.service.create_medication(
            {
                "senior_id": self.senior["id"],
                "name": "血壓藥",
                "dosage": "1 顆",
                "instruction": "飯後服用",
                "reminder_times": ["08:00"],
            }
        )
        target_date = datetime.now(ZoneInfo("Asia/Taipei")).date()
        record = self.service.materialize_medication_schedule(
            self.senior["id"], target_date
        )[0]
        self.service.process_due_reminders(
            record["scheduled_at"] + timedelta(seconds=1)
        )
        notification = self.service.list_reminder_notifications(
            self.senior["id"], pending_only=True
        )[0]
        skipped = self.service.update_reminder_notification(
            notification["id"], "skipped"
        )

        self.assertEqual(skipped["medication_name"], medication["name"])
        self.assertEqual(skipped["action"], "skipped")
        self.assertEqual(
            self.service.list_medication_records(self.senior["id"])[0]["status"],
            "skipped",
        )

    def test_unhandled_notification_becomes_missed_after_thirty_minutes(self) -> None:
        due_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        reminder = self.service.create_reminder(
            {
                "senior_id": self.senior["id"],
                "reminder_type": "appointment",
                "title": "復健",
                "description": None,
                "location": None,
                "scheduled_at": due_at,
                "missed_after_minutes": 30,
            }
        )
        self.service.process_due_reminders(due_at + timedelta(seconds=2))
        result = self.service.process_due_reminders(
            due_at + timedelta(minutes=30, seconds=1)
        )
        events = self.service.list_reminder_notifications(self.senior["id"])

        self.assertEqual(result["reminder_missed"], 1)
        self.assertEqual(events[0]["action"], "missed")
        self.assertEqual(
            self.service.list_reminders(self.senior["id"])[0]["id"],
            reminder["id"],
        )
        self.assertEqual(
            self.service.list_reminders(self.senior["id"])[0]["status"],
            "missed",
        )

    def test_life_statuses_are_aggregated_into_daily_summary(self) -> None:
        recorded_at = datetime(2026, 8, 7, 4, 0, tzinfo=timezone.utc)
        payloads = (
            {"category": "hydration", "amount_ml": 250},
            {"category": "hydration", "amount_ml": 300},
            {"category": "meal", "meal_status": "finished"},
            {"category": "meal", "meal_status": "partial"},
            {"category": "sleep", "sleep_hours": 7.5},
            {"category": "discomfort", "discomfort_level": 4},
            {"category": "discomfort", "discomfort_level": 7},
        )
        for payload in payloads:
            self.service.create_life_status(
                {
                    "senior_id": self.senior["id"],
                    **payload,
                    "note": None,
                    "recorded_at": recorded_at,
                }
            )

        summary = self.service.daily_summary(
            self.senior["id"], date(2026, 8, 7)
        )

        self.assertEqual(summary["hydration_total_ml"], 550)
        self.assertEqual(summary["meals_finished"], 1)
        self.assertEqual(summary["meals_partial"], 1)
        self.assertEqual(summary["sleep_hours"], 7.5)
        self.assertEqual(summary["discomfort_max_level"], 7)

    def test_weekly_trend_returns_seven_continuous_days(self) -> None:
        medication = self.service.create_medication(
            {
                "senior_id": self.senior["id"],
                "name": "趨勢測試藥物",
                "dosage": "1 顆",
                "instruction": None,
                "reminder_times": ["08:00"],
            }
        )
        for scheduled_at, medication_status in (
            (datetime(2026, 8, 6, 0, 0, tzinfo=timezone.utc), "taken"),
            (datetime(2026, 8, 7, 0, 0, tzinfo=timezone.utc), "missed"),
        ):
            self.service.record_medication(
                {
                    "medication_id": medication["id"],
                    "scheduled_at": scheduled_at,
                    "status": medication_status,
                    "taken_at": scheduled_at if medication_status == "taken" else None,
                    "note": None,
                }
            )
        for category_payload in (
            {"category": "hydration", "amount_ml": 700},
            {"category": "sleep", "sleep_hours": 7.5},
            {"category": "meal", "meal_status": "finished"},
            {"category": "discomfort", "discomfort_level": 3},
        ):
            self.service.create_life_status(
                {
                    "senior_id": self.senior["id"],
                    **category_payload,
                    "note": None,
                    "recorded_at": datetime(2026, 8, 7, 4, 0, tzinfo=timezone.utc),
                }
            )
        self.service.create_check_in(
            {
                "senior_id": self.senior["id"],
                "status": "safe",
                "note": None,
                "checked_at": datetime(2026, 8, 7, 5, 0, tzinfo=timezone.utc),
            }
        )
        with self.session_factory.begin() as session:
            session.add(
                Alert(
                    senior_id=self.senior["id"],
                    alert_type="health",
                    severity="critical",
                    title="趨勢測試警報",
                    message="測試",
                    status="open",
                    created_at=datetime(2026, 8, 7, 6, 0, tzinfo=timezone.utc),
                )
            )

        trend = self.service.weekly_trend(self.senior["id"], date(2026, 8, 7))

        self.assertEqual(trend["start_date"], date(2026, 8, 1))
        self.assertEqual(trend["end_date"], date(2026, 8, 7))
        self.assertEqual(len(trend["days"]), 7)
        self.assertEqual(trend["medication_adherence_rate"], 50.0)
        self.assertEqual(trend["average_daily_hydration_ml"], 700.0)
        self.assertEqual(trend["average_sleep_hours"], 7.5)
        self.assertEqual(trend["check_in_days"], 1)
        self.assertEqual(trend["alerts_created"], 1)
        self.assertEqual(trend["critical_alerts_created"], 1)
        self.assertEqual(trend["days"][-1]["latest_check_in_status"], "safe")

    def test_daily_and_weekly_summary_share_due_time_and_taipei_rules(self) -> None:
        medication = self.service.create_medication(
            {
                "senior_id": self.senior["id"],
                "name": "統計測試藥物",
                "dosage": "1 顆",
                "instruction": None,
                "reminder_times": ["08:00"],
            }
        )
        for hour, status_value in (
            (0, "taken"),
            (1, "snoozed"),
            (2, "skipped"),
            (3, "missed"),
            (3.5, "pending"),
            (5, "pending"),
        ):
            scheduled_at = datetime(2026, 8, 7, int(hour), int(hour % 1 * 60), tzinfo=timezone.utc)
            self.service.record_medication(
                {
                    "medication_id": medication["id"],
                    "scheduled_at": scheduled_at,
                    "status": status_value,
                    "taken_at": scheduled_at if status_value == "taken" else None,
                    "note": None,
                }
            )

        for amount, recorded_at in (
            (200, datetime(2026, 8, 6, 15, 30, tzinfo=timezone.utc)),
            (300, datetime(2026, 8, 6, 16, 30, tzinfo=timezone.utc)),
            (250, datetime(2026, 8, 7, 2, 0, tzinfo=timezone.utc)),
        ):
            self.service.create_life_status(
                {
                    "senior_id": self.senior["id"],
                    "category": "hydration",
                    "amount_ml": amount,
                    "note": None,
                    "recorded_at": recorded_at,
                }
            )
        self.service.create_life_status(
            {
                "senior_id": self.senior["id"],
                "category": "meal",
                "meal_status": "finished",
                "note": None,
                "recorded_at": datetime(2026, 8, 7, 3, 0, tzinfo=timezone.utc),
            }
        )
        self.service.create_check_in(
            {
                "senior_id": self.senior["id"],
                "status": "need_help",
                "help_type": "family_assistance",
                "note": "需要協助",
                "checked_at": datetime(2026, 8, 7, 3, 30, tzinfo=timezone.utc),
            }
        )
        with self.session_factory.begin() as session:
            alert = session.scalar(
                select(Alert)
                .where(Alert.senior_id == self.senior["id"])
                .order_by(Alert.id.desc())
                .limit(1)
            )
            alert.created_at = datetime(2026, 8, 7, 3, 30, tzinfo=timezone.utc)

        now = datetime(2026, 8, 7, 4, 0, tzinfo=timezone.utc)
        with patch("app.services.utc_now", return_value=now):
            daily = self.service.daily_summary(self.senior["id"], date(2026, 8, 7))
            weekly = self.service.weekly_trend(self.senior["id"], date(2026, 8, 7))

        today = weekly["days"][-1]
        self.assertEqual([item["date"] for item in weekly["days"]], [date(2026, 8, 1) + timedelta(days=index) for index in range(7)])
        self.assertIsNone(weekly["days"][0]["hydration_total_ml"])
        self.assertEqual(daily["hydration_total_ml"], 550)
        self.assertEqual(today["hydration_total_ml"], 550)
        self.assertEqual(today["meals_finished"], 1)
        self.assertIsNone(today["sleep_hours"])
        self.assertEqual(today["medication_total"], 5)
        self.assertEqual(today["medication_taken"], 1)
        self.assertEqual(today["medication_snoozed"], 1)
        self.assertEqual(today["medication_skipped"], 1)
        self.assertEqual(today["medication_missed"], 1)
        self.assertEqual(today["medication_pending"], 1)
        self.assertEqual(today["medication_adherence_rate"], 20.0)
        self.assertEqual(daily["medication_total"], today["medication_total"])
        self.assertEqual(daily["medication_adherence_rate"], today["medication_adherence_rate"])
        self.assertEqual(today["check_in_count"], 1)
        self.assertEqual(today["need_help_count"], 1)
        self.assertEqual(today["alerts_created"], 1)


    def test_memory_authorization_creator_snapshot_and_ready_listing(self) -> None:
        senior_account = self.service.register_senior({
            "name": "相簿長者", "birth_date": None, "phone": None,
            "preferred_language": "zh-TW", "email": "album-senior@example.com", "password": "safe-password-123",
        })
        family_a = self.service.register_family({
            "name": "家人甲", "relationship_label": "女兒", "phone": None,
            "email": "album-family-a@example.com", "password": "safe-password-123",
        })
        family_b = self.service.register_family({
            "name": "家人乙", "relationship_label": "兒子", "phone": None,
            "email": "album-family-b@example.com", "password": "safe-password-123",
        })
        unlinked = self.service.register_family({
            "name": "未連結家人", "relationship_label": "家人", "phone": None,
            "email": "album-unlinked@example.com", "password": "safe-password-123",
        })
        for family in (family_a, family_b):
            self.service.link_family({"senior_id": senior_account["profile_id"], "family_member_id": family["profile_id"]})
        senior_user, user_a, user_b, unlinked_user = map(AuthUser.model_validate, (senior_account, family_a, family_b, unlinked))
        payload = {"title": "  家庭旅行  ", "description": "海邊", "memory_date": date(2026, 1, 2)}
        created = self.service.create_memory(senior_user, senior_user.profile_id, payload)
        self.assertEqual(created["created_by_name"], "相簿長者")
        self.assertEqual(created["created_by_account_id"], senior_user.account_id)
        self.assertEqual(created["image_status"], "pending")
        self.assertEqual(self.service.list_memories(senior_user, senior_user.profile_id, 10), [])
        with self.assertRaises(AuthorizationError):
            self.service.list_memories(unlinked_user, senior_user.profile_id, 10)
        with self.assertRaises(AuthorizationError):
            self.service.update_memory(user_a, created["id"], {"title": "不允許"})
        family_memory = self.service.create_memory(user_a, senior_user.profile_id, {**payload, "title": "家人建立"})
        self.assertEqual(self.service.update_memory(user_a, family_memory["id"], {"description": "已更新"})["description"], "已更新")
        with self.assertRaises(AuthorizationError):
            self.service.delete_memory(user_b, family_memory["id"])
        self.assertEqual(self.service.update_memory(senior_user, family_memory["id"], {"title": "長者可管理"})["title"], "長者可管理")
        ready = self.service.mark_memory_image_ready(senior_user, created["id"], {
            "storage_key": "memory-moments/1/synthetic.jpg", "image_mime_type": "image/jpeg",
            "image_size_bytes": 10, "image_width": 2, "image_height": 2, "image_sha256": "a" * 64,
        })
        self.assertEqual(ready["image_status"], "ready")
        with self.assertRaises(ConflictError):
            self.service.mark_memory_image_ready(senior_user, created["id"], {})
        self.assertEqual([item["id"] for item in self.service.list_memories(user_b, senior_user.profile_id, 10)], [created["id"]])
        self.service.delete_memory(senior_user, family_memory["id"])



if __name__ == "__main__":
    unittest.main()
