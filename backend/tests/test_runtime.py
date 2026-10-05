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
        self.assertEqual(len(Base.metadata.tables), 24)

        project_root = Path(__file__).resolve().parent.parent
        alembic_config = Config(project_root / "alembic.ini")
        alembic_config.set_main_option(
            "script_location", str(project_root / "alembic")
        )
        heads = ScriptDirectory.from_config(alembic_config).get_heads()
        self.assertEqual(heads, ["20261004_0016"])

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
        self.assertEqual(len(schema["paths"]), 66)
        self.assertEqual(len(operations), 77)
        self.assertIn("HTTPBearer", schema["components"]["securitySchemes"])
        telemetry_operations = {
            "/api/v1/seniors/{senior_id}/water-intake": ("get",),
            "/api/v1/seniors/{senior_id}/water-intake/{record_id}": ("delete",),
            "/api/v1/seniors/{senior_id}/daily-self-report": ("get", "patch"),
            "/api/v1/seniors/{senior_id}/locations": ("get", "post"),
            "/api/v1/seniors/{senior_id}/device-status": ("post",),
            "/api/v1/seniors/{senior_id}/device-status/latest": ("get",),
        }
        for path, methods in telemetry_operations.items():
            for method in methods:
                self.assertEqual(
                    schema["paths"][path][method]["security"],
                    [{"HTTPBearer": []}],
                    f"{method.upper()} {path} must require Bearer authentication",
                )


if __name__ == "__main__":
    unittest.main()
