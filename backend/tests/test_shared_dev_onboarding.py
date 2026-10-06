from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

from scripts import setup_shared_dev
from scripts.setup_shared_dev import configure_shared_dev, validate_runtime_database_url


ROOT = Path(__file__).resolve().parents[2]
VALID_URL = (
    "postgresql://vocare_app:synthetic-password@"
    "ep-synthetic-pooler.us-east-2.aws.neon.tech/vocare_shared?sslmode=require"
)


def env_values(path: Path) -> dict[str, str]:
    return {
        key: value
        for line in path.read_text(encoding="utf-8").splitlines()
        if line and not line.startswith("#") and "=" in line
        for key, value in [line.split("=", 1)]
    }


def test_creates_new_env_with_safe_shared_dev_defaults(tmp_path):
    target = tmp_path / ".env"
    template = tmp_path / ".env.example"
    template.write_text(
        "APP_ENV=development\n"
        "DATABASE_URL=postgresql://local-placeholder\n"
        "MIGRATION_DATABASE_URL=\n"
        "OPENAI_API_KEY=\n"
        "SMTP_HOST=mailpit\n"
        "DATABASE_POOL_SIZE=5\n"
        "JWT_SECRET=development-only-template-value\n"
        "DEMO_MODE=true\n"
        "PASSWORD_RESET_EXPOSE_TOKEN=true\n",
        encoding="utf-8",
    )
    assert configure_shared_dev(VALID_URL, target, template) is True
    values = env_values(target)
    assert values["APP_ENV"] == "shared-dev"
    assert values["DATABASE_URL"] == VALID_URL
    assert values["DEMO_MODE"] == "false"
    assert values["PASSWORD_RESET_EXPOSE_TOKEN"] == "false"
    assert len(values["JWT_SECRET"]) >= 32
    assert VALID_URL not in values["JWT_SECRET"]
    assert values["MIGRATION_DATABASE_URL"] == ""
    assert values["OPENAI_API_KEY"] == ""
    assert values["SMTP_HOST"] == "mailpit"
    assert values["DATABASE_POOL_SIZE"] == "5"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_preserves_unrelated_settings_and_optional_migration_url(tmp_path):
    target = tmp_path / ".env"
    migration = (
        "postgresql://migration-owner:synthetic@"
        "ep-synthetic.us-east-2.aws.neon.tech/vocare_shared?sslmode=require"
    )
    target.write_text(
        "OPENAI_API_KEY=synthetic-preserved-value\n"
        "SMTP_HOST=mail.example.invalid\n"
        f"MIGRATION_DATABASE_URL={migration}\n",
        encoding="utf-8",
    )
    configure_shared_dev(VALID_URL, target)
    values = env_values(target)
    assert values["OPENAI_API_KEY"] == "synthetic-preserved-value"
    assert values["SMTP_HOST"] == "mail.example.invalid"
    assert values["MIGRATION_DATABASE_URL"] == migration


def test_new_env_preserves_blank_migration_url_from_template(tmp_path):
    target = tmp_path / ".env"
    template = tmp_path / ".env.example"
    template.write_text(
        "MIGRATION_DATABASE_URL=\nOPENAI_API_KEY=\n",
        encoding="utf-8",
    )
    configure_shared_dev(VALID_URL, target, template)
    values = env_values(target)
    assert values["MIGRATION_DATABASE_URL"] == ""
    assert values["OPENAI_API_KEY"] == ""


def test_replaces_weak_jwt_but_preserves_existing_safe_jwt(tmp_path):
    weak_target = tmp_path / "weak.env"
    weak_target.write_text("JWT_SECRET=development-only-change-me\n", encoding="utf-8")
    assert configure_shared_dev(VALID_URL, weak_target) is True
    assert env_values(weak_target)["JWT_SECRET"] != "development-only-change-me"

    repeated_target = tmp_path / "repeated.env"
    repeated_target.write_text("JWT_SECRET=abcdefghijabcdefghijabcdefghijabcdefghij\n", encoding="utf-8")
    assert configure_shared_dev(VALID_URL, repeated_target) is True
    assert env_values(repeated_target)["JWT_SECRET"] != "abcdefghij" * 4

    safe_target = tmp_path / "safe.env"
    safe_secret = "UniqueLocalSigningValue_2026-abcDEF-789_xyz"
    safe_target.write_text(f"JWT_SECRET={safe_secret}\n", encoding="utf-8")
    assert configure_shared_dev(VALID_URL, safe_target) is False
    assert env_values(safe_target)["JWT_SECRET"] == safe_secret


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://vocare_app:p@localhost/vocare_shared?sslmode=require",
        "postgresql://vocare_app:p@127.0.0.1/vocare_shared?sslmode=require",
        "postgresql://vocare_app:p@[::1]/vocare_shared?sslmode=require",
        "postgresql://vocare_app:p@postgres/vocare_shared?sslmode=require",
        "postgresql://vocare_app:p@db/vocare_shared?sslmode=require",
        "postgresql://vocare_app:p@ep-test-pooler.us-east-2.aws.neon.tech/vocare_test?sslmode=require",
        "postgresql://vocare_app:p@ep-test-pooler.us-east-2.aws.neon.tech/postgres?sslmode=require",
        "postgresql://vocare_app:p@ep-test-pooler.us-east-2.aws.neon.tech/vocare_shared",
        "postgresql://neondb_owner:p@ep-test-pooler.us-east-2.aws.neon.tech/vocare_shared?sslmode=require",
        "postgresql://vocare_app:p@ep-test.us-east-2.aws.neon.tech/vocare_shared?sslmode=require",
        "mysql://vocare_app:p@ep-test-pooler.us-east-2.aws.neon.tech/vocare_shared?sslmode=require",
    ],
)
def test_rejects_unsafe_or_non_runtime_database_urls(url):
    with pytest.raises(ValueError):
        validate_runtime_database_url(url)


def test_accepts_vocare_app_neon_pooled_tls_url():
    assert validate_runtime_database_url(VALID_URL) == VALID_URL


def test_interactive_setup_uses_hidden_prompt_and_never_prints_url(capsys):
    with pytest.MonkeyPatch.context() as monkeypatch:
        prompted: list[str] = []

        def hidden_prompt(prompt: str) -> str:
            prompted.append(prompt)
            return VALID_URL

        monkeypatch.setattr(setup_shared_dev.getpass, "getpass", hidden_prompt)
        monkeypatch.setattr(setup_shared_dev, "configure_shared_dev", lambda value: True)
        assert setup_shared_dev.main() == 0
    output = capsys.readouterr().out
    assert prompted
    assert VALID_URL not in output


def test_shared_compose_and_scripts_never_start_database_or_migrate():
    compose = (ROOT / "compose.shared-dev.yaml").read_text(encoding="utf-8")
    start = (ROOT / "start-shared-dev.sh").read_text(encoding="utf-8")
    mailpit_service = compose.split("  mailpit:\n", 1)[1].split("\n  backend:", 1)[0]
    backend_service = compose.split("  backend:\n", 1)[1].split("\n  verify-shared:", 1)[0]
    verifier_service = compose.split("  verify-shared:\n", 1)[1].split("\n  frontend:", 1)[0]
    assert "\n  postgres:" not in compose
    assert "alembic" not in compose + start
    assert "seed" not in compose + start
    assert "reset" not in compose + start
    assert "./backend/.env" in compose
    assert "verify_shared_database.py" in compose
    assert "image: axllent/mailpit:v1.27" in mailpit_service
    assert '"127.0.0.1:1025:1025"' in mailpit_service
    assert '"127.0.0.1:8025:8025"' in mailpit_service
    assert "SMTP_HOST: mailpit" in backend_service
    assert 'SMTP_PORT: "1025"' in backend_service
    assert 'SMTP_TLS: "false"' in backend_service
    for service in (backend_service, verifier_service):
        assert 'MIGRATION_DATABASE_URL: ""' in service
    verify_command = "docker compose -f compose.shared-dev.yaml run --rm verify-shared"
    up_command = "docker compose -f compose.shared-dev.yaml up"
    assert start.index(verify_command) < start.index(up_command)


def test_setup_cli_never_echoes_database_url_or_generated_secret(tmp_path):
    target = tmp_path / ".env"
    script = ROOT / "backend/scripts/setup_shared_dev.py"
    probe = (
        "import sys; from pathlib import Path; "
        "from scripts.setup_shared_dev import configure_shared_dev; "
        "generated=configure_shared_dev(sys.argv[1], Path(sys.argv[2])); "
        "print('generated=' + str(generated))"
    )
    result = subprocess.run(
        [os.fspath(Path(os.sys.executable)), "-c", probe, VALID_URL, os.fspath(target)],
        cwd=script.parent.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    output = result.stdout + result.stderr
    values = env_values(target)
    assert VALID_URL not in output
    assert values["JWT_SECRET"] not in output
