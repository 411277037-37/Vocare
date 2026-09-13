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
    def test_v1_release_identity_schema_and_migration_head(self) -> None:
        self.assertEqual(settings.app_version, "1.0.0")
        self.assertEqual(app.version, "1.0.0")
        self.assertEqual(len(Base.metadata.tables), 21)

        project_root = Path(__file__).resolve().parent.parent
        alembic_config = Config(project_root / "alembic.ini")
        alembic_config.set_main_option(
            "script_location", str(project_root / "alembic")
        )
        heads = ScriptDirectory.from_config(alembic_config).get_heads()
        self.assertEqual(heads, ["20260913_0010"])

    def test_valid_production_settings_pass(self) -> None:
        production = replace(
            settings,
            app_env="production",
            jwt_secret="a-production-secret-that-is-longer-than-32-characters",
            allowed_origins=("https://vocare.example.com",),
            allowed_hosts=("api.vocare.example.com",),
            password_reset_expose_token=False,
        )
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
        self.assertEqual(len(schema["paths"]), 56)
        self.assertEqual(len(operations), 65)
        self.assertIn("HTTPBearer", schema["components"]["securitySchemes"])


if __name__ == "__main__":
    unittest.main()
