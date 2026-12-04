from __future__ import annotations

import unittest
from dataclasses import replace
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from app.config import settings
from app.main import app
from app.models import Base
from app.security import validate_security_settings


class RuntimeConfigurationTest(unittest.TestCase):
    def test_local_onboarding_example_contains_required_demo_settings(self) -> None:
        root = Path(__file__).resolve().parents[2]
        env_lines = {
            key: value
            for line in (root / ".env.example").read_text().splitlines()
            if line and not line.startswith("#") and "=" in line
            for key, value in [line.split("=", 1)]
        }
        self.assertGreaterEqual(len(env_lines["JWT_SECRET"]), 32)
        self.assertEqual(env_lines["DEMO_MODE"], "true")
        self.assertEqual(env_lines["APP_TIMEZONE"], "Asia/Taipei")

        compose = (root / "compose.local.yaml").read_text()
        self.assertIn("JWT_SECRET: ${JWT_SECRET:?", compose)
        self.assertIn("DEMO_MODE: ${DEMO_MODE:-false}", compose)

    def test_public_example_secret_is_local_only(self) -> None:
        from tests.production_fixtures import production_settings
        root = Path(__file__).resolve().parents[2]
        example = next(line.split("=", 1)[1] for line in
                       (root / ".env.example").read_text().splitlines()
                       if line.startswith("JWT_SECRET="))
        # A valid production candidate must pass before changing only its secret.
        candidate = production_settings()
        validate_security_settings(candidate)
        for secret in (example, "development-only-change-before-deployment-2026",
                       "example-only-change-before-deployment-2026", "changeme"):
            with self.subTest(kind="public/default secret"):
                with self.assertRaisesRegex(RuntimeError, "JWT_SECRET"):
                    validate_security_settings(replace(candidate, jwt_secret=secret))
        local = replace(settings, app_env="development", jwt_secret=example,
                        demo_mode=True, database_url="postgresql+psycopg://localhost/synthetic",
                        allowed_origins=("http://localhost:5173",), allowed_hosts=("localhost",))
        validate_security_settings(local)

    def test_fresh_start_script_creates_example_once_without_overwriting(self) -> None:
        import os
        import shutil
        import subprocess
        import tempfile
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory(prefix="vocare-onboarding-test-") as directory:
            local = Path(directory)
            shutil.copyfile(root / "start-local.sh", local / "start-local.sh")
            shutil.copyfile(root / ".env.example", local / ".env.example")
            bin_dir = local / "bin"
            bin_dir.mkdir()
            docker = bin_dir / "docker"
            docker.write_text('#!/bin/sh\n[ "$*" = "compose -f compose.local.yaml up --build" ]\n')
            docker.chmod(0o700)
            # Stub only Docker invocation; never start or modify the real local stack.
            env = {"PATH": str(bin_dir) + os.pathsep + os.defpath}
            def start():
                result = subprocess.run(["bash", "start-local.sh"], cwd=local,
                                        env=env, capture_output=True)
                self.assertEqual(result.returncode, 0)
            start()
            self.assertEqual((local / ".env").read_bytes(), (local / ".env.example").read_bytes())
            preserved = (local / ".env").read_text() + "\n# synthetic existing configuration\n"
            (local / ".env").write_text(preserved)
            start()
            self.assertEqual((local / ".env").read_text(), preserved)

    def test_local_compose_accepts_only_explicit_development_hosts(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from starlette.middleware.trustedhost import TrustedHostMiddleware

        root = Path(__file__).resolve().parents[2]
        compose = (root / "compose.local.yaml").read_text()
        shared = compose.split("environment: &backend-environment", 1)[1].split("\n  backend:", 1)[0]
        host_line = next(line for line in shared.splitlines() if line.strip().startswith("TRUSTED_HOSTS:"))
        hosts = host_line.split(":", 1)[1].strip().split(",")
        self.assertEqual(set(hosts), {"localhost", "127.0.0.1", "testserver", "backend", "10.0.2.2"})
        backend = compose.split("\n  backend:", 1)[1].split("\n  frontend:", 1)[0]
        self.assertIn("environment: *backend-environment", backend)
        probe = FastAPI()
        probe.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
        @probe.get("/health/ready")
        def ready():
            return {"status": "ok"}
        with TestClient(probe) as client:
            for host in ("10.0.2.2:8000", "localhost:8000", "127.0.0.1:8000", "backend:8000"):
                with self.subTest(host=host):
                    self.assertEqual(client.get("/health/ready", headers={"Host": host}).status_code, 200)
            for host in ("untrusted.example", "10.0.2.3:8000", "10.0.2.2.attacker.invalid"):
                with self.subTest(host=host):
                    self.assertEqual(client.get("/health/ready", headers={"Host": host}).status_code, 400)

    def test_emulator_host_is_not_added_to_production_or_global_defaults(self) -> None:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from starlette.middleware.trustedhost import TrustedHostMiddleware
        from tests.production_fixtures import production_settings

        root = Path(__file__).resolve().parents[2]
        production = (root / "backend/compose.production.yaml").read_text()
        self.assertIn("TRUSTED_HOSTS: localhost,127.0.0.1,${TRUSTED_HOSTS:?TRUSTED_HOSTS is required}", production)
        self.assertNotIn("10.0.2.2", production)
        self.assertNotIn("10.0.2.2", settings.allowed_hosts)
        self.assertTrue(any(item.cls is TrustedHostMiddleware for item in app.user_middleware))
        candidate = production_settings()
        self.assertNotIn("10.0.2.2", candidate.allowed_hosts)
        self.assertNotIn("*", candidate.allowed_hosts)
        probe = FastAPI()
        probe.add_middleware(TrustedHostMiddleware, allowed_hosts=list(candidate.allowed_hosts))
        with TestClient(probe) as client:
            self.assertEqual(client.get("/health/ready", headers={"Host": "10.0.2.2:8000"}).status_code, 400)

    def test_v1_release_identity_schema_and_migration_head(self) -> None:
        self.assertEqual(settings.app_version, "1.0.0")
        self.assertEqual(app.version, "1.0.0")
        self.assertEqual(len(Base.metadata.tables), 48)  # + medication_ocr_history (20261204_0034)

        project_root = Path(__file__).resolve().parent.parent
        alembic_config = Config(project_root / "alembic.ini")
        alembic_config.set_main_option(
            "script_location", str(project_root / "alembic")
        )
        heads = ScriptDirectory.from_config(alembic_config).get_heads()
        self.assertEqual(heads, ["20261204_0035"])

    def test_valid_production_settings_pass(self) -> None:
        from tests.production_fixtures import production_settings
        production = production_settings()
        validate_security_settings(production)

    def test_production_rejects_unsafe_defaults(self) -> None:
        unsafe = replace(
            settings,
            app_env="production",
            allowed_origins=("*",),
            allowed_hosts=("*",),
            password_reset_expose_token=True,
        )
        with self.assertRaises(RuntimeError):
            validate_security_settings(unsafe)

    def test_openapi_contract_contains_all_operations_and_bearer_security(self) -> None:
        schema = app.openapi()
        operations = [
            operation
            for path in schema["paths"].values()
            for method, operation in path.items()
            if method.lower() in {"get", "post", "put", "patch", "delete"}
        ]
        # 2026-12-01: + GET /api/v1/assistant/adaptive (AI 自適應決策分析, senior only)
        # and POST /api/v1/assistant/requests/{request_id}/interrupted (voice barge-in report, senior only).
        # 2026-12-04: + GET /api/v1/seniors/{senior_id}/medication-ocr-history and .../{entry_id} (OCR 辨識歷史).
        # 2026-12-04: + POST /api/v1/medications/document-draft/cancel (取消核對留下歷史並停用草稿).
        self.assertEqual(len(schema["paths"]), 113)
        self.assertEqual(len(operations), 133)
        self.assertIn("get", schema["paths"]["/api/v1/seniors/{senior_id}/medication-ocr-history/{entry_id}"])
        self.assertIn("get", schema["paths"]["/api/v1/assistant/adaptive"])
        self.assertIn("HTTPBearer", schema["components"]["securitySchemes"])
        telemetry_operations = {
            "/api/v1/seniors/{senior_id}/water-intake": ("get",),
            "/api/v1/seniors/{senior_id}/water-intake/{record_id}": ("delete",),
            "/api/v1/seniors/{senior_id}/daily-self-report": ("get", "patch"),
            "/api/v1/seniors/{senior_id}/locations": ("get", "post"),
            "/api/v1/seniors/{senior_id}/device-status": ("post",),
            "/api/v1/seniors/{senior_id}/device-status/latest": ("get",),
        }
        # Apple 健康: every reading and pairing operation needs a signed-in account; /sync is the one exception,
        # authenticated by the per-device credential the Shortcut sends as a Bearer header.
        for path, methods in {
            "/api/v1/health/apple/pair": ("post",), "/api/v1/health/apple/pair/confirm": ("post",),
            "/api/v1/health/apple/pair/status": ("get",), "/api/v1/health/apple/status": ("get",),
            "/api/v1/health/summary": ("get",), "/api/v1/health/history": ("get",),
            "/api/v1/health/apple/connection": ("delete",),
        }.items():
            telemetry_operations[path] = methods
        self.assertNotIn("security", schema["paths"]["/api/v1/health/apple/sync"]["post"])
        # The prebuilt Shortcut trades a one-time pairing code for its credential, without an account on the phone.
        self.assertNotIn("security", schema["paths"]["/api/v1/health/apple/shortcut/activate"]["post"])
        for path, methods in telemetry_operations.items():
            for method in methods:
                self.assertEqual(
                    schema["paths"][path][method]["security"],
                    [{"HTTPBearer": []}],
                    f"{method.upper()} {path} must require Bearer authentication",
                )


if __name__ == "__main__":
    unittest.main()
