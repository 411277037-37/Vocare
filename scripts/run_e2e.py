"""Real-stack browser acceptance. Only creates/removes its own disposable services.

No dotenv is read. Source is copied from Git's file inventory, excluding secrets.
Backend external networking is denied by a test-process socket guard.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]


def run(command, **kwargs):
    return subprocess.run(command, check=True, **kwargs)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_ready(url, processes):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if any(p.poll() is not None for p in processes):
            raise RuntimeError("Test service exited before readiness (private logs suppressed)")
        try:
            with urllib.request.urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except (OSError, TimeoutError):
            pass
        time.sleep(.2)  # bounded readiness polling, never browser synchronization
    raise RuntimeError("Test service readiness timed out")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat", type=int, default=2)
    parser.add_argument("--grep")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("repeat must be positive")
    tag = secrets.token_hex(6)
    database = f"vocare_e2e_{tag}_test"
    containers, processes = [], []
    # Inherit only tool locations, never application credentials or dotenv values.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "SYSTEMROOT", "PLAYWRIGHT_BROWSERS_PATH", "CI") if k in os.environ}
    env.update(APP_ENV="test", VOCARE_SKIP_DOTENV="1", DEMO_MODE="false", JWT_SECRET=secrets.token_urlsafe(48),
               OPENAI_API_KEY="", SMTP_PASSWORD="", SMTP_TLS="false", SMTP_FROM="noreply@example.com",
               REGISTRATION_LIMIT="500", LOGIN_REQUEST_LIMIT="500", ACCOUNT_EMAIL_SOURCE_LIMIT="500")
    python = str(ROOT / "backend/.venv/bin/python") if (ROOT / "backend/.venv/bin/python").exists() else sys.executable
    artifact = ROOT / "frontend/e2e-artifacts"
    artifact.mkdir(exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="vocare-e2e-") as temp:
            tree = Path(temp)
            avatar_storage = tree / "e2e-private-image-storage"
            avatar_storage.mkdir()
            inventory = subprocess.check_output(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=ROOT).decode().split("\0")
            for name in filter(None, inventory):
                path = Path(name)
                if any(part.startswith(".env") or part in {".git", "secrets", "backups"} for part in path.parts):
                    continue
                source = ROOT / path
                if source.is_file() and not source.is_symlink():
                    target = tree / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
            (tree / "frontend/node_modules").symlink_to(ROOT / "frontend/node_modules", target_is_directory=True)
            if (ROOT / "frontend/.vinext").exists():
                shutil.copytree(ROOT / "frontend/.vinext", tree / "frontend/.vinext", dirs_exist_ok=True)
            backend_port, frontend_port = free_port(), free_port()
            for kind, image, ports, extra in [
                ("postgres", "postgres:17-alpine", [5432], ["--tmpfs", "/var/lib/postgresql/data", "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "-e", f"POSTGRES_DB={database}"]),
                ("mailpit", "axllent/mailpit:v1.29.2", [1025, 8025], []),
            ]:
                name = f"vocare-e2e-{tag}-{kind}"
                command = ["docker", "run", "--detach", "--rm", "--name", name]
                for port in ports:
                    command += ["--publish", f"127.0.0.1::{port}"]
                run(command + extra + [image], stdout=subprocess.DEVNULL, env=env)
                containers.append(name)
            def port(container, internal):
                return subprocess.check_output(["docker", "port", container, str(internal)], env=env, text=True).strip().rsplit(":", 1)[1]
            dbport = port(containers[0], 5432)
            mailport, smtpport = port(containers[1], 8025), port(containers[1], 1025)
            origin = f"http://127.0.0.1:{frontend_port}"
            env.update(DATABASE_URL=f"postgresql+psycopg://postgres@127.0.0.1:{dbport}/{database}",
                       SMTP_HOST="127.0.0.1", SMTP_PORT=smtpport, PUBLIC_FRONTEND_URL=origin,
                       MEMORY_STORAGE_BACKEND="local", MEMORY_STORAGE_LOCAL_DIR=str(avatar_storage),
                       ALLOWED_ORIGINS=origin, VOCARE_E2E_ORIGIN=origin, VOCARE_E2E_DATABASE=database,
                       VOCARE_E2E_MAILPIT=f"http://127.0.0.1:{mailport}", VOCARE_E2E_PYTHON=python,
                       VOCARE_BACKEND_PROXY_TARGET=f"http://127.0.0.1:{backend_port}",
                       WRANGLER_SEND_METRICS="false", WRANGLER_WRITE_LOGS="false")
            wait_ready(env["VOCARE_E2E_MAILPIT"] + "/api/v1/messages", [])
            deadline = time.monotonic() + 60
            while subprocess.run(["docker", "exec", containers[0], "pg_isready", "-U", "postgres", "-d", database], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
                if time.monotonic() > deadline:
                    raise RuntimeError("Disposable PostgreSQL did not become ready")
                time.sleep(.2)
            with (tree / "private-service.log").open("w") as log:
                run([python, "-m", "alembic", "upgrade", "head"], cwd=tree / "backend", env=env, stdout=log, stderr=log)
                guard = tree / "network-guard"
                guard.mkdir()
                (guard / "sitecustomize.py").write_text('''import socket
_connect = socket.socket.connect
def connect(self, address):
    if self.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in ("127.0.0.1", "::1", "localhost"):
        raise OSError("E2E external connection blocked")
    return _connect(self, address)
socket.socket.connect = connect
''')
                server_env = dict(env, PYTHONPATH=str(guard))
                processes.append(subprocess.Popen([python, str(tree / "scripts/e2e_backend.py"), "--port", str(backend_port)], cwd=tree / "backend", env=server_env, stdout=log, stderr=log))
                wait_ready(f"http://127.0.0.1:{backend_port}/health/ready", processes)
                processes.append(subprocess.Popen([str(ROOT / "frontend/node_modules/.bin/vite"), "--host", "127.0.0.1", "--port", str(frontend_port), "--strictPort"], cwd=tree / "frontend", env=env, stdout=log, stderr=log))
                wait_ready(origin, processes)
                for index in range(args.repeat):
                    print(f"Isolated E2E run {index + 1}/{args.repeat}", flush=True)
                    command = [str(ROOT / "frontend/node_modules/.bin/playwright"), "test"]
                    if args.grep:
                        command += ["--grep", args.grep]
                    result = subprocess.run(command, cwd=tree / "frontend", env=env)
                    generated = tree / "frontend/e2e-artifacts"
                    if generated.exists():
                        run([python, str(ROOT / "scripts/check_e2e_artifacts.py"), str(generated)], env=env)
                        shutil.copytree(generated, artifact / f"{tag}-{index + 1}", dirs_exist_ok=True)
                    if result.returncode:
                        return result.returncode
                return 0
    finally:
        for process in reversed(processes):
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        for name in reversed(containers):
            subprocess.run(["docker", "stop", "--time", "5", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, subprocess.CalledProcessError):
        print("E2E infrastructure failed; no private service logs or credentials exported", file=sys.stderr)
        raise SystemExit(1)
