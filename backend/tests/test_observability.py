from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import logging
import os
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text, select, func
from app import main, observability
from app.config import settings
from app.database import check_schema_revision
from app.http_controls import JsonFormatter
from app.models import Base, UserAccount, PasswordResetToken, AuthSession, UsedRefreshToken, AuthAttemptBucket, Senior, DataAccessLog, LifeStatus
from app.operations_cleanup import cleanup_security_data, CLEANUP_LOCK
from app.operations_backup import OperationsError
import tests.test_api as api_tests


class ObservabilityTest(unittest.TestCase):
    setUpClass = classmethod(api_tests.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(api_tests.VoCareApiTest.tearDownClass.__func__)

    def setUp(self):
        api_tests.VoCareApiTest.setUp(self)

    def test_request_ids_route_metrics_and_no_personal_labels(self):
        candidate = replace(settings, metrics_enabled=True, metrics_token="independent-test-metrics-token-12345")
        with patch.object(main, "settings", candidate), TestClient(main.app) as client:
            response = client.get("/health/live", headers={"X-Request-ID": "valid-request-123"})
            self.assertEqual(response.headers["x-request-id"], "valid-request-123")
            generated = client.get("/health/live", headers={"X-Request-ID": "bad request value"})
            self.assertNotEqual(generated.headers["x-request-id"], "bad request value")
            client.get("/api/v1/seniors/123456/contacts?email=private-person", headers={"Cookie": "private-cookie", "Authorization": "Bearer private-token"})
            client.get("/arbitrary-private-person")
            self.assertEqual(client.get("/metrics").status_code, 403)
            self.assertEqual(client.get("/metrics", headers={"Authorization": b"Bearer \xff"}).status_code, 403)
            response = client.get("/metrics", headers={"Authorization": "Bearer " + candidate.metrics_token})
            self.assertEqual(response.status_code, 200)
            for private in ["123456", "private-person", "private-cookie", "private-token", "senior_id=", "email="]:
                self.assertNotIn(private, response.text)
            self.assertIn('/api/v1/seniors/{senior_id}/contacts', response.text)
            self.assertIn('vocare_http_requests_total', response.text)
            self.assertIn('vocare_http_request_duration_seconds', response.text)
        with TestClient(main.app) as client:
            self.assertEqual(client.get("/metrics").status_code, 404)

    def test_live_ready_database_failure_and_stale_migration(self):
        with TestClient(main.app) as client:
            with patch.object(main, "check_database", side_effect=RuntimeError("private connection string")):
                self.assertEqual(client.get("/health/live").status_code, 200)
                failed = client.get("/health/ready")
                self.assertEqual(failed.status_code, 503)
                self.assertNotIn("private", failed.text)
            with patch.object(main, "check_database"), patch.object(main, "check_schema_revision", side_effect=RuntimeError("behind")):
                self.assertEqual(client.get("/health/ready").status_code, 503)
            with patch.object(main, "check_database"), patch.object(main, "check_schema_revision"):
                self.assertEqual(client.get("/health/ready").status_code, 200)

    def test_real_revision_check(self):
        with self.engine.begin() as db:
            db.execute(text("CREATE TABLE IF NOT EXISTS alembic_version (version_num varchar(32) PRIMARY KEY)"))
            db.execute(text("DELETE FROM alembic_version"))
            db.execute(text("INSERT INTO alembic_version VALUES ('old_revision')"))
        try:
            with self.assertRaises(RuntimeError): check_schema_revision(self.engine)
            with self.engine.begin() as db:
                db.execute(text("UPDATE alembic_version SET version_num='20260930_0013'"))
            check_schema_revision(self.engine)
        finally:
            with self.engine.begin() as db: db.execute(text("DROP TABLE alembic_version"))

    def test_json_log_excludes_exception_body_and_credentials(self):
        record = logging.LogRecord("vocare.http", logging.ERROR, "", 1, "unhandled_exception", (), None)
        record.request_id = "request-1234"
        record.authorization = "private-token"
        record.cookie = "private-cookie"
        record.body = "private-password"
        record.exc_info = (ValueError, ValueError("private-password"), None)
        result = JsonFormatter().format(record)
        self.assertNotIn("private", result)
        self.assertEqual(json.loads(result)["request_id"], "request-1234")
        record.msg = "password=private-password"
        self.assertNotIn("private", JsonFormatter().format(record))

    def test_tracker_disabled_and_allowlisted_event(self):
        with patch.object(observability, "settings", replace(settings, error_tracking_dsn="https://[invalid")), patch.object(observability.httpx, "post") as post:
            observability.report_error("email", "operation-1234")
            post.assert_not_called()
        with patch.object(observability, "settings", replace(settings, error_tracking_dsn="")), patch.object(observability.httpx, "post") as post:
            observability.report_error("email", "operation-1234"); post.assert_not_called()
        with patch.object(observability, "settings", replace(settings, error_tracking_dsn="https://collector.example.invalid/events")), patch.object(observability.httpx, "post") as post:
            observability.report_error("email", "operation-1234")
            self.assertEqual(set(post.call_args.kwargs["json"]), {"event", "operation", "operation_id", "timestamp"})

    def test_backup_metrics_persist_across_collectors(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(observability, "settings", replace(settings, backup_directory=directory)):
            observability.record_backup_result(True); observability.record_backup_result(False)
            output = observability.metrics_bytes().decode()
            self.assertIn('vocare_backups_total{result="success"} 1.0', output)
            self.assertIn('vocare_backups_total{result="failure"} 1.0', output)
            self.assertIn('vocare_backup_last_success_timestamp_seconds', output)

    def test_metrics_aggregate_two_worker_processes(self):
        with tempfile.TemporaryDirectory() as directory:
            env = {**os.environ, "PROMETHEUS_MULTIPROC_DIR": directory}
            code = "from app.observability import http_requests; http_requests.labels('GET', '/worker-fixture', '200').inc()"
            for _ in range(2):
                result = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True)
                self.assertEqual(result.returncode, 0, "Metric worker failed")
            result = subprocess.run([sys.executable, "-c", "from app.observability import metrics_bytes; print(metrics_bytes().decode())"], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0)
            self.assertIn('vocare_http_requests_total{method="GET",route="/worker-fixture",status_code="200"} 2.0', result.stdout)

    def test_cleanup_dry_run_preserves_care_and_audit_tables_and_lock(self):
        now = datetime.now(timezone.utc)
        old = now - timedelta(days=90)
        with self.session_factory.begin() as db:
            senior = Senior(name="保留長者"); db.add(senior); db.flush()
            account = UserAccount(email="cleanup@example.com", password_hash="fixture-hash", role="senior", senior_id=senior.id)
            db.add(account); db.flush()
            db.add(DataAccessLog(senior_id=senior.id, actor_account_id=account.id, actor_role="senior", resource_type="life_statuses", accessed_at=old))
            db.add(LifeStatus(senior_id=senior.id, category="hydration", amount_ml=200, recorded_at=old))
            sid = str(uuid4())
            db.add(AuthSession(id=sid, account_id=account.id, refresh_token_hash="a" * 64, expires_at=old, revoked_at=old))
            db.flush()
            db.add(UsedRefreshToken(token_hash="b" * 64, session_id=sid, used_at=old))
            db.add(PasswordResetToken(id=str(uuid4()), account_id=account.id, token_hash="c" * 64, expires_at=old, used_at=old))
            db.add(PasswordResetToken(id=str(uuid4()), account_id=account.id, token_hash="d" * 64, expires_at=old, used_at=None))
            db.add(AuthAttemptBucket(key_hash="e" * 64, window_started_at=old))
        excluded = {"password_reset_tokens", "auth_sessions", "used_refresh_tokens", "auth_attempt_buckets"}
        def care_counts():
            with self.engine.connect() as db:
                return {name: db.scalar(select(func.count()).select_from(table)) for name, table in Base.metadata.tables.items() if name not in excluded}
        before = care_counts()
        counts = cleanup_security_data(self.session_factory, dry_run=True, now=now)
        self.assertEqual(counts, {"account_action_tokens": 1, "used_refresh_hashes": 1, "revoked_sessions": 1, "rate_limit_buckets": 1})
        with self.session_factory.begin() as lock:
            lock.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": CLEANUP_LOCK})
            with self.assertRaises(OperationsError): cleanup_security_data(self.session_factory, dry_run=False, now=now)
        self.assertEqual(cleanup_security_data(self.session_factory, dry_run=False, now=now), counts)
        self.assertEqual(care_counts(), before)
        with self.session_factory() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(PasswordResetToken)), 1)
