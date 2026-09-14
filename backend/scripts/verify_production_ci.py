"""CI-only generated fixtures. Never loads .env, prints secrets or deploys."""
import argparse
import json
import os
from pathlib import Path
from secrets import token_urlsafe
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[2]


def fixture_environment():
    # Explicit environment, not a copy of the caller's credentials.
    return dict(PATH=os.environ.get('PATH',os.defpath), APP_ENV='production', VOCARE_SKIP_DOTENV='1',
        COMPOSE_DISABLE_ENV_FILE='1', BACKEND_IMAGE='vocare-ci:'+'a'*40,
        DATABASE_URL='postgresql+psycopg://release_user:'+token_urlsafe(32)+'@db.example.com/vocare?sslmode=require',
        JWT_SECRET=token_urlsafe(48), SMTP_PASSWORD=token_urlsafe(32), OPENAI_API_KEY=token_urlsafe(32), METRICS_TOKEN=token_urlsafe(48),
        PUBLIC_APP_URL='https://app.example.com', PUBLIC_API_URL='https://api.example.com',
        ALLOWED_ORIGINS='https://app.example.com', TRUSTED_HOSTS='api.example.com', FORWARDED_ALLOW_IPS='127.0.0.1',
        SMTP_HOST='smtp.example.com', SMTP_USERNAME='fixture', SMTP_FROM='delivery@mailer.example.com',
        SMTP_TLS='true', REFRESH_COOKIE_SECURE='true', HSTS_ENABLED='true')


def verify_image(image, env):
    """Run the shipped image without networking, mounts or writable rootfs."""
    inspection = subprocess.run(['docker', 'image', 'inspect', image], capture_output=True, check=True)
    config = json.loads(inspection.stdout)[0]['Config']
    assert config['User'] == 'vocare'
    assert config['Entrypoint'] == ['vocare-entrypoint']
    assert '/health/ready' in ' '.join(config['Healthcheck']['Test'])
    base = ['docker', 'run', '--rm', '--network', 'none', '--read-only', '--cap-drop', 'ALL',
            '--security-opt', 'no-new-privileges:true', '--tmpfs', '/tmp:size=64m,mode=1777']
    probe = """import os, pathlib, stat, subprocess
uid = os.getuid()
assert uid != 0
assert pathlib.Path('/app').stat().st_uid == uid
assert pathlib.Path('/backups').stat().st_uid == uid
entry = pathlib.Path('/usr/local/bin/vocare-entrypoint')
assert entry.stat().st_mode & 0o777 == 0o755
assert 'alembic upgrade' not in entry.read_text()
assert 'scripts/check_startup.py' in entry.read_text()
assert '--timeout-graceful-shutdown' in entry.read_text()
assert 'pg_try_advisory_lock' in pathlib.Path('/app/scripts/migrate_release.py').read_text()
for path in pathlib.Path('/app').rglob('*'):
    assert not path.name.startswith('.env')
    assert path.name not in {'.git', '.pytest_cache', '__pycache__', 'node_modules', 'backups', 'secrets', 'tests'}
    assert path.suffix not in {'.dump', '.pem', '.key', '.pfx', '.p12'}
    assert not path.stat().st_mode & stat.S_IWOTH
for tool in ('pg_dump', 'pg_restore'):
    assert subprocess.check_output([tool, '--version'], text=True).startswith(tool + ' (PostgreSQL) 17.')
"""
    subprocess.run(base + ['--entrypoint', 'python', image, '-c', probe], capture_output=True, check=True)
    cases = [
        {'APP_ENV': 'production'},
        {**env, 'JWT_SECRET': 'changeme' * 12},
        {**env, 'DEMO_MODE': 'true'},
        {**env, 'DATABASE_URL': env['DATABASE_URL'].replace('db.example.com', 'localhost')},
        {**env, 'ALLOWED_ORIGINS': '*'},
        {**env, 'PUBLIC_APP_URL': 'http://app.example.com'},
        {**env, 'PUBLIC_API_URL': 'http://api.example.com'},
        {**env, 'METRICS_ENABLED': 'true', 'METRICS_TOKEN': ''},
        {**env, 'SMTP_HOST': 'mailpit'},
        {**env, 'REFRESH_COOKIE_SECURE': 'false'},
        {**env, 'DATABASE_POOL_SIZE': 'private-input-sentinel'},
    ]
    for candidate in cases:
        command = base.copy()
        for key in candidate:
            if key not in {'PATH', 'COMPOSE_DISABLE_ENV_FILE', 'BACKEND_IMAGE'}:
                command += ['-e', key]
        result = subprocess.run(command + [image], env={**candidate, 'PATH': env['PATH']}, capture_output=True, text=True, timeout=30)
        assert result.returncode == 1
        # Exact allowlisted output also excludes all secrets and tracebacks.
        assert (result.stdout + result.stderr).strip() == 'Startup refused: configuration / DATABASE_URL / ALEMBIC_REVISION'
    print('Image UID/permissions, PG17 tools, hygiene and 11 startup redaction cases passed')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose',action='store_true')
    parser.add_argument('--image')
    args=parser.parse_args()
    env=fixture_environment()
    commands=[[sys.executable,'-c','from app.security import validate_security_settings; validate_security_settings()']]
    if args.compose:
        commands.append(['docker','compose','--env-file','/dev/null','-f',str(ROOT/'backend/compose.production.yaml'),'config','--quiet'])
    if args.image:
        command=['docker','run','--rm','--network','none']
        for key in env:
            if key not in {'PATH','COMPOSE_DISABLE_ENV_FILE','BACKEND_IMAGE'}: command += ['-e',key]
        command += ['--entrypoint','python',args.image,'-c','from app.security import validate_security_settings; validate_security_settings()']
        commands.append(command)
    for command in commands:
        result=subprocess.run(command,cwd=ROOT/'backend',env=env,capture_output=True)
        if result.returncode:
            print('Production CI verification failed (output suppressed to protect configuration)',file=sys.stderr)
            return 1
    if args.image:
        try:
            verify_image(args.image, env)
        except Exception:
            print('Production image hygiene/startup verification failed (output suppressed)', file=sys.stderr)
            return 1
    print('Production configuration/container checks passed using generated disposable fixtures')
    return 0


if __name__=='__main__': raise SystemExit(main())
