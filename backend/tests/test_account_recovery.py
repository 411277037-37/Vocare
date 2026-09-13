from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import smtplib
import unittest
from unittest.mock import patch, MagicMock
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from app import main, mailer, account_recovery
from app.config import settings
from app.models import UserAccount, PasswordResetToken, AuthSession
from app.services import AuthenticationError, VoCareService
from app.security import hash_password_reset_token
import tests.test_api as api_tests


class AccountRecoveryTest(unittest.TestCase):
    setUpClass = classmethod(api_tests.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_tests.VoCareApiTest.tearDownClass.__func__)

    def setUp(self):
        api_tests.VoCareApiTest.setUp(self)
        self.sent = []
        for target, kwargs in [("validate_mail_settings", {}), ("send_account_email", {"side_effect": lambda *args: self.sent.append(args)})]:
            mock = patch.object(mailer, target, **kwargs)
            mock.start(); self.addCleanup(mock.stop)
        self.client = TestClient(main.app, headers={"X-VoCare-CSRF": "1"})
        self.client.__enter__(); self.addCleanup(self.client.__exit__, None, None, None)
        self.credentials = {"email": "recovery@example.com", "password": "InitialPassword123!"}
        self.register = self.client.post("/api/v1/auth/register", json={**self.credentials, "name": "復原測試", "role": "senior"})
        self.token = self.sent[-1][1]
        with self.session_factory() as db:
            self.aid = db.scalar(select(UserAccount.id).where(UserAccount.email == self.credentials["email"]))

    def verify(self):
        return self.client.post("/api/v1/auth/email-verification/confirm", json={"token": self.token})

    def test_registration_is_pending_and_verification_enables_login(self):
        self.assertEqual(self.register.status_code, 201)
        self.assertNotIn("access_token", self.register.json())
        self.assertNotIn("set-cookie", self.register.headers)
        self.assertEqual(self.client.post("/api/v1/auth/login", json=self.credentials).status_code, 401)
        with self.session_factory() as db:
            row = db.scalar(select(PasswordResetToken))
            self.assertNotEqual(row.token_hash, self.token)
            self.assertEqual(row.token_hash, hash_password_reset_token(self.token))
            self.assertEqual(row.purpose, "verify_email")
            self.assertFalse(db.get(UserAccount, self.aid).email_verified)
        self.assertEqual(self.verify().status_code, 204)
        self.assertEqual(self.client.post("/api/v1/auth/login", json=self.credentials).status_code, 200)
        with self.session_factory() as db:
            self.assertTrue(db.get(UserAccount, self.aid).email_verified)
            self.assertIsNotNone(db.scalar(select(PasswordResetToken)).used_at)

    def test_invalid_expired_reused_and_wrong_purpose_tokens(self):
        url = "/api/v1/auth/email-verification/confirm"
        self.assertEqual(self.client.post(url, json={"token": "x" * 64}).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/password-reset/confirm", json={"reset_token": self.token, "new_password": "Replacement123!"}).status_code, 401)
        with self.session_factory.begin() as db:
            db.execute(update(PasswordResetToken).values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
        self.assertEqual(self.verify().status_code, 401)
        self.client.post("/api/v1/auth/email-verification/request", json={"email": self.credentials["email"]})
        self.token = self.sent[-1][1]
        self.assertEqual(self.verify().status_code, 204)
        self.assertEqual(self.verify().status_code, 401)

    def test_resend_invalidates_old_link_and_rate_limits_known_and_unknown(self):
        url = "/api/v1/auth/email-verification/request"
        for email in [self.credentials["email"], "absent@example.com"]:
            responses = [self.client.post(url, json={"email": email}) for _ in range(4)]
            self.assertEqual([r.status_code for r in responses], [202, 202, 202, 401])
        self.assertEqual(self.verify().status_code, 401)
        self.token = self.sent[-1][1]
        self.assertEqual(self.verify().status_code, 204)

    def test_reset_generic_response_and_revoke_every_session(self):
        self.verify()
        access = [self.client.post("/api/v1/auth/login", json=self.credentials).json()["access_token"] for _ in range(2)]
        old_refresh = self.client.cookies.get("vocare_refresh")
        path = "/api/v1/auth/password-reset/request"
        existing = self.client.post(path, json={"email": self.credentials["email"]})
        missing = self.client.post(path, json={"email": "missing@example.com"})
        self.assertEqual(existing.status_code, 202)
        self.assertEqual(existing.json(), missing.json())
        raw = self.sent[-1][1]
        payload = {"reset_token": raw, "new_password": "ReplacementPassword123!"}
        self.assertEqual(self.client.post("/api/v1/auth/password-reset/confirm", json=payload).status_code, 204)
        self.assertEqual(self.client.post("/api/v1/auth/password-reset/confirm", json=payload).status_code, 401)
        for token in access:
            self.assertEqual(self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/refresh", headers={"Cookie": f"vocare_refresh={old_refresh}"}).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/login", json=self.credentials).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/login", json={**self.credentials, "password": payload["new_password"]}).status_code, 200)

    def test_password_length_and_actor_injection(self):
        for password in ["short", "a" * 129]:
            self.assertEqual(self.client.post("/api/v1/auth/password-reset/confirm", json={"reset_token": self.token, "new_password": password}).status_code, 422)
        self.assertEqual(self.client.post("/api/v1/auth/email-verification/confirm", json={"token": self.token, "account_id": 999}).status_code, 422)

    def test_parallel_confirm_only_one_succeeds(self):
        def confirm(_):
            try:
                account_recovery.confirm_token(VoCareService(self.session_factory), self.token, "verify_email")
                return True
            except AuthenticationError:
                return False
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(confirm, range(4))), 1)

    def test_parallel_issuance_leaves_one_usable_link(self):
        def issue(_):
            return account_recovery.issue_token(VoCareService(self.session_factory), self.credentials["email"], "verify_email", send=False)
        with ThreadPoolExecutor(max_workers=3) as pool:
            tokens = list(pool.map(issue, range(3)))
        successes = 0
        for token in tokens:
            try:
                account_recovery.confirm_token(main.service, token, "verify_email")
                successes += 1
            except AuthenticationError:
                pass
        self.assertEqual(successes, 1)

    def test_mail_failure_rolls_back_and_no_false_success(self):
        with patch.object(mailer, "send_account_email", side_effect=mailer.MailDeliveryError("寄信服務暫時無法使用，請稍後重試")):
            response = self.client.post("/api/v1/auth/email-verification/request", json={"email": self.credentials["email"]})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(self.token, response.text)
        self.assertEqual(self.verify().status_code, 204)

    def test_legacy_account_exemption_does_not_fake_verification(self):
        with self.session_factory.begin() as db:
            db.get(UserAccount, self.aid).email_verification_required = False
        response = self.client.post("/api/v1/auth/login", json=self.credentials)
        self.assertEqual(response.status_code, 200)
        with self.session_factory() as db:
            self.assertFalse(db.get(UserAccount, self.aid).email_verified)


class SMTPTest(unittest.TestCase):
    def test_multipart_chinese_email_and_tls(self):
        candidate = replace(settings, smtp_host="smtp.example.com", smtp_from="noreply@example.com", smtp_username="test-user", smtp_password="", smtp_tls=True)
        with patch.object(mailer, "settings", candidate), patch.object(mailer.smtplib, "SMTP") as transport:
            mailer.send_account_email("person@example.com", "test-token-only", "verify_email", 60)
            smtp = transport.return_value.__enter__.return_value
            smtp.starttls.assert_called_once()
            message = smtp.send_message.call_args.args[0]
            self.assertTrue(message.is_multipart())
            self.assertIn("60", message.get_body(preferencelist=("plain",)).get_content())
            self.assertIn("驗證 Email", message.get_body(preferencelist=("html",)).get_content())

    def test_missing_smtp_and_transport_failure(self):
        with patch.object(mailer, "settings", replace(settings, smtp_host="")):
            with self.assertRaises(mailer.MailDeliveryError): mailer.validate_mail_settings()
        with patch.object(mailer, "settings", replace(settings, smtp_host="smtp.example.com", smtp_from="noreply@example.com")), patch.object(mailer.smtplib, "SMTP", side_effect=smtplib.SMTPException("private transport detail")):
            with self.assertRaises(mailer.MailDeliveryError) as error:
                mailer.send_account_email("person@example.com", "test-only-token", "reset_password", 30)
            self.assertNotIn("private", str(error.exception))

    def test_production_requires_tls_and_https(self):
        with patch.object(mailer, "settings", replace(settings, app_env="production", smtp_host="smtp.example.com", smtp_from="noreply@example.com", smtp_tls=False)):
            with self.assertRaises(mailer.MailDeliveryError): mailer.validate_mail_settings()
