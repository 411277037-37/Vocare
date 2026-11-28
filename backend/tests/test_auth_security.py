from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import patch
import unittest

import jwt
from sqlalchemy import select

import app.main as main
from app.config import settings
from app.models import AuthSession, FamilyInvitation, UsedRefreshToken, UserAccount
from app.services import AuthenticationError, VoCareService
from app.security import decode_access_token, InvalidTokenError, validate_security_settings
from tests.http_client import TestClient
import tests.test_api as api_tests


class AuthSecurityTest(unittest.TestCase):
    setUpClass = classmethod(api_tests.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_tests.VoCareApiTest.tearDownClass.__func__)

    def setUp(self):
        api_tests.VoCareApiTest.setUp(self)
        self.client = TestClient(main.app)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)
        self.credentials = {"email": "security@example.com", "password": "TestingPassword123!"}
        response = self.client.post("/api/v1/auth/register", json={**self.credentials, "name": "正式長者", "role": "senior"})
        self.assertEqual(response.status_code, 201)
        self.identity = response.json()
        self.headers = {"Authorization": f"Bearer {self.identity['access_token']}"}
        self.account_id = self.identity["user"]["account_id"]

    def test_password_hash_normalized_email_and_registration_whitelist(self):
        with self.session_factory() as db:
            account = db.get(UserAccount, self.account_id)
            self.assertTrue(account.password_hash.startswith("$argon2id$"))
            self.assertNotEqual(account.password_hash, self.credentials["password"])
            self.assertTrue(account.email_verified)
            self.assertIsNotNone(account.password_changed_at)
        self.assertNotIn("password", str(self.identity))
        self.assertNotIn("refresh_token", self.identity)
        for payload in [{**self.credentials, "name": "重複", "role": "senior", "email": "SECURITY@example.com"}, {**self.credentials, "name": "重複", "role": "senior"}]:
            self.assertEqual(self.client.post("/api/v1/auth/register", json=payload).status_code, 409)
        for change in [{"role": "admin"}, {"user_id": 999}, {"password": "short"}, {"password": "a" * 129}]:
            self.assertEqual(self.client.post("/api/v1/auth/register", json={**self.credentials, "name": "無效", "role": "family", **change}).status_code, 422)

    def test_auth_me_returns_the_current_profile_name_for_each_role(self):
        senior = self.client.get("/api/v1/auth/me", headers=self.headers)
        self.assertEqual(senior.status_code, 200)
        self.assertEqual(senior.json()["name"], "正式長者")

        family = self.client.post(
            "/api/v1/auth/register",
            json={
                "email": "profile-family@example.com",
                "password": "TestingPassword123!",
                "name": "林家屬",
                "role": "family",
            },
        )
        self.assertEqual(family.status_code, 201)
        family_me = self.client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {family.json()['access_token']}"},
        )
        self.assertEqual(family_me.status_code, 200)
        self.assertEqual(family_me.json()["name"], "林家屬")

    def test_cookie_csrf_and_uniform_login_errors(self):
        response = self.client.post("/api/v1/auth/login", json=self.credentials)
        self.assertEqual(response.status_code, 200)
        cookie = response.headers["set-cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=strict", cookie)
        self.assertIn("Path=/api/v1/auth", cookie)
        self.assertEqual(response.headers["cache-control"], "no-store")
        bad = self.client.post("/api/v1/auth/login", json={**self.credentials, "password": "incorrect"})
        missing = self.client.post("/api/v1/auth/login", json={**self.credentials, "email": "missing@example.com", "password": "incorrect"})
        self.assertEqual(bad.status_code, 401)
        self.assertEqual(bad.json()["error"], missing.json()["error"])
        self.assertEqual(self.client.post("/api/v1/auth/refresh", headers={"X-VoCare-CSRF": ""}).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/auth/refresh", headers={"Origin": "https://attacker.invalid"}).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/auth/refresh", headers={"Origin": "http://localhost:5173"}).status_code, 200)
        with patch("app.auth_http.settings", replace(settings, app_env="production")):
            secure = self.client.post("/api/v1/auth/login", json=self.credentials)
            self.assertIn("Secure", secure.headers["set-cookie"])

    def test_access_claims_expiration_issuer_audience_type_signature_and_identity(self):
        raw = self.identity["access_token"]
        payload = jwt.decode(raw, settings.jwt_secret, algorithms=["HS256"], audience=settings.jwt_audience, issuer=settings.jwt_issuer)
        self.assertTrue({"sub", "role", "jti", "iat", "exp", "iss", "aud", "type"}.issubset(payload))
        self.assertEqual(payload["exp"] - payload["iat"], 900)
        for field, value in [("iss", "wrong"), ("aud", "wrong"), ("type", "refresh"), ("exp", 1), ("role", "admin")]:
            with self.subTest(field=field):
                token = jwt.encode({**payload, field: value}, settings.jwt_secret, algorithm="HS256")
                self.assertEqual(self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code, 401)
        tampered = jwt.encode(payload, "not-the-test-signing-key" * 3, algorithm="HS256")
        with self.assertRaises(InvalidTokenError): decode_access_token(tampered)
        self.assertEqual(self.client.get("/api/v1/auth/me", headers={"X-User-Id": str(self.account_id), "X-User-Role": "senior"}).status_code, 401)

    def test_refresh_rotation_reuse_revokes_session_family(self):
        old = self.client.cookies.get("vocare_refresh")
        first = self.client.post("/api/v1/auth/refresh")
        self.assertEqual(first.status_code, 200)
        new = self.client.cookies.get("vocare_refresh")
        self.assertNotEqual(old, new)
        with self.session_factory() as db:
            ledger = db.scalars(select(UsedRefreshToken)).all()
            self.assertEqual(len(ledger), 1)
            self.assertNotIn(old, str(ledger[0].token_hash))
            self.assertNotEqual(db.scalars(select(AuthSession)).first().refresh_token_hash, new)
        # Replayed after the grace window: theft, so the whole session goes.
        later = datetime.now(timezone.utc) + timedelta(seconds=settings.refresh_reuse_grace_seconds + 1)
        with patch("app.services.utc_now", return_value=later):
            replay = self.client.post("/api/v1/auth/refresh", headers={"Cookie": f"vocare_refresh={old}"})
        self.assertEqual(replay.status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/refresh", headers={"Cookie": f"vocare_refresh={new}"}).status_code, 401)
        self.assertEqual(self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {first.json()['access_token']}"}).status_code, 401)

    def test_a_token_replaced_seconds_ago_gets_a_fresh_one_instead_of_revoking(self):
        # 2026-11-23: two tabs refreshed 75 ms apart, a request 1.7 s later still had an earlier cookie, and the
        # person was logged out.
        old = self.client.cookies.get("vocare_refresh")
        first = self.client.post("/api/v1/auth/refresh")
        self.assertEqual(first.status_code, 200)
        new = self.client.cookies.get("vocare_refresh")
        raced = self.client.post("/api/v1/auth/refresh", headers={"Cookie": f"vocare_refresh={old}"})
        self.assertEqual(raced.status_code, 200)
        latest = raced.cookies.get("vocare_refresh")
        self.assertNotIn(latest, {old, new, None})
        with self.session_factory() as db:
            session = db.scalars(select(AuthSession)).first()
            self.assertIsNone(session.revoked_at)
            # The current token it replaced is in the ledger too, so neither earlier token can be used for long.
            self.assertEqual(len(db.scalars(select(UsedRefreshToken)).all()), 2)
        self.assertEqual(self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {first.json()['access_token']}"}).status_code, 200)
        self.assertEqual(self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {raced.json()['access_token']}"}).status_code, 200)
        self.assertEqual(self.client.post("/api/v1/auth/refresh", headers={"Cookie": f"vocare_refresh={latest}"}).status_code, 200)
        # The window is counted from when each token was replaced, so replaying cannot stretch it.
        later = datetime.now(timezone.utc) + timedelta(seconds=settings.refresh_reuse_grace_seconds + 1)
        with patch("app.services.utc_now", return_value=later):
            self.assertEqual(self.client.post("/api/v1/auth/refresh", headers={"Cookie": f"vocare_refresh={old}"}).status_code, 401)
        with self.session_factory() as db:
            self.assertIsNotNone(db.scalars(select(AuthSession)).first().revoked_at)

    def test_a_grace_reuse_does_not_revive_a_revoked_session(self):
        old = self.client.cookies.get("vocare_refresh")
        self.assertEqual(self.client.post("/api/v1/auth/refresh").status_code, 200)
        self.assertEqual(self.client.post("/api/v1/auth/logout", headers=self.headers).status_code, 204)
        self.assertEqual(self.client.post("/api/v1/auth/refresh", headers={"Cookie": f"vocare_refresh={old}"}).status_code, 401)

    def test_logout_logout_all_and_disabled_user(self):
        old_cookie = self.client.cookies.get("vocare_refresh")
        login = self.client.post("/api/v1/auth/login", json=self.credentials).json()
        other_cookie = self.client.cookies.get("vocare_refresh")
        response = self.client.post("/api/v1/auth/logout", headers=self.headers)
        self.assertEqual(response.status_code, 204)
        self.assertIn("Max-Age=0", response.headers["set-cookie"])
        self.assertEqual(self.client.post("/api/v1/auth/refresh", headers={"Cookie": f"vocare_refresh={old_cookie}"}).status_code, 401)
        other_headers = {"Authorization": f"Bearer {login['access_token']}"}
        self.assertEqual(self.client.post("/api/v1/auth/logout-all", headers=other_headers).status_code, 204)
        self.assertEqual(self.client.post("/api/v1/auth/refresh", headers={"Cookie": f"vocare_refresh={other_cookie}"}).status_code, 401)
        self.client.post("/api/v1/auth/login", json=self.credentials)
        with self.session_factory.begin() as db:
            db.get(UserAccount, self.account_id).is_active = False
        self.assertEqual(self.client.post("/api/v1/auth/login", json=self.credentials).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/refresh").status_code, 401)

    def test_database_login_limit_across_service_instances(self):
        def fail(_):
            service = VoCareService(self.session_factory)
            with self.assertRaises(AuthenticationError): service.authenticate(self.credentials["email"], "wrong", "same-source")
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(fail, range(5)))
        with self.session_factory() as db:
            account = db.get(UserAccount, self.account_id)
            self.assertEqual(account.failed_login_count, 5)
            self.assertIsNotNone(account.locked_until)
        with self.assertRaises(AuthenticationError): VoCareService(self.session_factory).authenticate(**self.credentials, source="same-source")
        with patch("app.services.utc_now", return_value=datetime.now(timezone.utc) + timedelta(minutes=16)):
            self.assertEqual(VoCareService(self.session_factory).authenticate(**self.credentials, source="same-source")["account_id"], self.account_id)
        with self.session_factory() as db:
            self.assertEqual(db.get(UserAccount, self.account_id).failed_login_count, 0)
        self.assertEqual(self.client.get("/health").status_code, 200)

    def test_login_failures_expire_with_the_window(self):
        service = VoCareService(self.session_factory)
        now = datetime.now(timezone.utc)
        for offset in [0, 16]:
            with patch("app.services.utc_now", return_value=now + timedelta(minutes=offset)):
                for _ in range(4):
                    with self.assertRaises(AuthenticationError):
                        service.authenticate(self.credentials["email"], "wrong", "window-source")
        with self.session_factory() as db:
            account = db.get(UserAccount, self.account_id)
            self.assertEqual(account.failed_login_count, 4)
            self.assertIsNone(account.locked_until)

    def test_concurrent_refresh_with_one_token_keeps_the_session_and_late_replay_revokes(self):
        token = self.client.cookies.get("vocare_refresh")
        def refresh(_):
            try: return VoCareService(self.session_factory).refresh_auth_session(token)
            except AuthenticationError: return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(refresh, range(2)))
        # The row lock still orders them: the second sees the first's rotation and gets its own fresh token.
        successes = [item for item in results if item]
        self.assertEqual(len(successes), 2)
        self.assertNotEqual(successes[0]["refresh_token"], successes[1]["refresh_token"])
        later = datetime.now(timezone.utc) + timedelta(seconds=settings.refresh_reuse_grace_seconds + 1)
        with patch("app.services.utc_now", return_value=later):
            with self.assertRaises(AuthenticationError): main.service.refresh_auth_session(token)
        with self.session_factory() as db:
            self.assertIsNotNone(db.scalars(select(AuthSession)).first().revoked_at)

    def test_invitation_is_single_use_hashed_and_defaults_to_no_permissions(self):
        family = self.client.post("/api/v1/auth/register", json={"email": "new-family@example.com", "password": "TestingPassword123!", "name": "家屬", "role": "family"}).json()
        fh = {"Authorization": f"Bearer {family['access_token']}"}
        sid = self.identity["user"]["profile_id"]
        self.assertEqual(self.client.get(f"/api/v1/seniors/{sid}/contacts", headers=fh).status_code, 403)
        invited = self.client.post(f"/api/v1/seniors/{sid}/family-invitations", headers=self.headers, json={}).json()
        raw = invited["invitation_code"]
        with self.session_factory() as db:
            row = db.get(FamilyInvitation, invited["id"])
            self.assertNotEqual(row.code_hash, raw)
            self.assertEqual(row.created_by_account_id, self.account_id)
        result = self.client.post("/api/v1/family-invitations/redeem", headers=fh, json={"invitation_code": raw})
        self.assertEqual(result.status_code, 200)
        for field in VoCareService.FAMILY_PERMISSION_FIELDS.values(): self.assertFalse(result.json()[field])
        self.assertEqual(self.client.get(f"/api/v1/seniors/{sid}/contacts", headers=fh).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/family-invitations/redeem", headers=fh, json={"invitation_code": raw}).status_code, 409)
        self.assertEqual(self.client.post("/api/v1/family-invitations/redeem", headers=fh, json={"invitation_code": "invalid-code"}).status_code, 404)
        expired = self.client.post(f"/api/v1/seniors/{sid}/family-invitations", headers=self.headers, json={}).json()
        with self.session_factory.begin() as db:
            db.get(FamilyInvitation, expired["id"]).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.assertEqual(self.client.post("/api/v1/family-invitations/redeem", headers=fh, json={"invitation_code": expired["invitation_code"]}).status_code, 409)

    def test_demo_disabled_and_production_configuration_fail_closed(self):
        self.assertEqual(self.client.get("/api/v1/auth/config").json(), {"demo_mode": False})
        self.assertEqual(self.client.post("/api/v1/auth/demo", json={"role": "senior"}).status_code, 404)
        for changes in [{"jwt_secret": ""}, {"allowed_origins": ("*",)}, {"app_env": "production", "demo_mode": True}]:
            with self.assertRaises(RuntimeError): validate_security_settings(replace(settings, **changes))

    def test_registration_source_limit(self):
        with patch("app.main.settings", replace(settings, registration_limit=1)):
            response = self.client.post("/api/v1/auth/register", json={**self.credentials, "email": "next@example.com", "role": "family", "name": "新家屬"})
            self.assertEqual(response.status_code, 401)

    def test_demo_enabled_issues_normal_tokens_then_disabling_revokes_access(self):
        main.service.register_senior({"name": "展示長者", "email": "senior@vocare.demo", "password": "DemoTestPassword123!"})
        enabled = replace(settings, demo_mode=True, app_env="development")
        with patch("app.main.settings", enabled), patch("app.dependencies.settings", enabled):
            response = self.client.post("/api/v1/auth/demo", json={"role": "senior"})
            self.assertEqual(response.status_code, 200)
            headers = {"Authorization": f"Bearer {response.json()['access_token']}"}
            self.assertTrue(self.client.get("/api/v1/auth/me", headers=headers).json()["is_demo"])
        self.assertEqual(self.client.get("/api/v1/auth/me", headers=headers).status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/refresh").status_code, 401)
        self.assertEqual(self.client.post("/api/v1/auth/login", json={"email": "senior@vocare.demo", "password": "DemoTestPassword123!"}).status_code, 401)
