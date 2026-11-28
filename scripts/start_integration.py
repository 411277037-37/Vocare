"""Native macOS stack: private PostgreSQL, existing Agent, gateway, and web UI.

Uses a dedicated local cluster and generated local secrets. It never reads or
modifies a shared/production DATABASE_URL, or imports old SQLite user records.
"""
from __future__ import annotations

import argparse
import errno
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def wait_url(url, children, headers=None, timeout=120):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in children):
            raise RuntimeError('服務啟動失敗，請查看 .integration/runtime.log')
        try:
            with urlopen(Request(url, headers=headers or {}), timeout=2) as response:
                if response.status == 200:
                    return
        except OSError:
            pass
        time.sleep(.25)
    raise RuntimeError('服務啟動逾時，請查看 .integration/runtime.log')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--voice-project', type=Path,
        default=Path(os.getenv('VOCARE_VOICE_PROJECT', str(ROOT.parents[1] / '語音模型'))))
    parser.add_argument('--database-port', type=int)
    parser.add_argument('--frontend-port', type=int)
    parser.add_argument('--backend-port', type=int)
    parser.add_argument('--agent-port', type=int)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    voice = args.voice_project.expanduser().resolve()
    python = voice / '.venv-companion/bin/python'
    if not python.exists() or not (voice / 'app/integration/server.py').is_file():
        raise RuntimeError('找不到語音專案，請用 --voice-project 指定「語音模型」資料夾')
    pg_bin = next((path for path in [
        Path(shutil.which('pg_ctl') or '/nonexistent').parent,
        Path('/opt/homebrew/opt/postgresql@17/bin'),
        Path('/usr/local/opt/postgresql@17/bin'),
    ] if (path/'pg_ctl').is_file()), None)
    if pg_bin is None:
        raise RuntimeError('需要 PostgreSQL 17；可先執行 brew install postgresql@17')
    if not shutil.which('npm'):
        raise RuntimeError('需要 Node.js 22.13 或更新版本與 npm')
    selected_ports = set()
    for field, preferred in [('frontend_port',5173),('backend_port',8000),('agent_port',5187),('database_port',55432)]:
        explicit = getattr(args,field)
        for port in ([explicit] if explicit is not None else range(preferred,preferred+20)):
            if port in selected_ports: continue
            with socket.socket() as probe:
                try: probe.bind(('127.0.0.1',port))
                except OSError as exc:
                    if exc.errno != errno.EADDRINUSE:
                        raise RuntimeError('連接埠檢查需要本機網路權限') from None
                    continue
            selected_ports.add(port)
            setattr(args,field,port)
            break
        else:
            raise RuntimeError(f'找不到可用的本機連接埠：{field}')
    if args.check:
        print('已找到語音環境、PostgreSQL、Node.js，所需連接埠可用。')
        return
    os.umask(0o077)
    runtime = ROOT / '.integration'
    runtime.mkdir(mode=0o700,exist_ok=True)
    config = runtime / 'local-secrets.json'
    if not config.exists():
        config.write_text(json.dumps({name:secrets.token_urlsafe(48) for name in ['database_password','jwt_secret','agent_token']}))
        config.chmod(0o600)
    values = json.loads(config.read_text())
    env = dict(os.environ)
    # Ignore unrelated shell/deployment settings and backend .env in this
    # explicitly local launcher. Only generated local credentials are used.
    for name in list(env):
        if name.endswith('_FILE') or name in {'MIGRATION_DATABASE_URL','DATABASE_URL','JWT_SECRET'}:
            env.pop(name,None)
    dsn = f"postgresql+psycopg://vocare_runtime:{quote(values['database_password'])}@127.0.0.1:{args.database_port}/vocare_integration"
    origin = f'http://localhost:{args.frontend_port}'
    env.update(APP_ENV='development', VOCARE_SKIP_DOTENV='1',DATABASE_URL=dsn,JWT_SECRET=values['jwt_secret'],
        VOCARE_ASSISTANT_PROVIDER='agent',VOCARE_AGENT_TOKEN=values['agent_token'],
        VOCARE_AGENT_URL=f'http://127.0.0.1:{args.agent_port}',DEMO_MODE='true',
        ALLOWED_ORIGINS=f'{origin},http://127.0.0.1:{args.frontend_port}',
        TRUSTED_HOSTS='localhost,127.0.0.1,testserver',API_DOCS_ENABLED='true',
        MEMORY_STORAGE_BACKEND='local',MEMORY_STORAGE_LOCAL_DIR=str(runtime/'memory-images'),
        VOCARE_BACKEND_PROXY_TARGET=f'http://127.0.0.1:{args.backend_port}',
        PUBLIC_FRONTEND_URL=origin,REFRESH_COOKIE_SECURE='false',
        WRANGLER_SEND_METRICS='false',WRANGLER_WRITE_LOGS='false',
        VITE_API_BASE_URL='/api/v1',LOG_FORMAT='text')
    children=[]
    postgres_started=False
    socket_directory=None
    def terminate(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,terminate)
    try:
        with (runtime/'runtime.log').open('a') as log:
            check = subprocess.run([str(python),'-c','import fastapi,uvicorn,psycopg,sqlalchemy,alembic,jwt,pwdlib,boto3,prometheus_client,PIL,email_validator'],stdout=log,stderr=log)
            if check.returncode:
                print('安裝整合所需的 Python 套件…',flush=True)
                subprocess.run(['uv','pip','install','--python',str(python),'-r',str(ROOT/'backend/requirements.txt'),'-r',str(voice/'requirements-integration.txt')],check=True,stdout=log,stderr=log)
            if not (ROOT/'frontend/node_modules/.bin/vite').is_file():
                print('安裝前端套件…',flush=True)
                subprocess.run(['npm','run','install:ci'],cwd=ROOT/'frontend',env=env,stdout=log,stderr=log,check=True)
            data = runtime/'postgres'
            sockets = runtime/'sockets'
            # Unix socket paths are limited to about 103 bytes on macOS. A deep
            # checkout would otherwise fail in pg_ctl with nothing on screen.
            if len(os.fsencode(str(sockets/'.s.PGSQL.65535'))) > 100:
                sockets = socket_directory = Path(tempfile.mkdtemp(prefix='vocare-pg-'))
            sockets.mkdir(exist_ok=True)
            if not (data/'PG_VERSION').is_file():
                subprocess.run([str(pg_bin/'initdb'),'-D',str(data),'-U','vocare_owner',
                    '--auth-local=trust','--auth-host=scram-sha-256','--no-locale','-E','UTF8'],check=True,stdout=log,stderr=log)
            subprocess.run([str(pg_bin/'pg_ctl'),'-D',str(data),'-l',str(runtime/'postgres.log'),
                '-o',f'-h 127.0.0.1 -p {args.database_port} -k {sockets} -c timezone=UTC','start'],check=True,stdout=log,stderr=log)
            postgres_started=True
            # Use the private Unix socket for initial owner-only provisioning.
            setup_env = dict(env, PGHOST=str(sockets), PGPORT=str(args.database_port), PGUSER='vocare_owner')
            setup = '''import os,psycopg
from psycopg import sql
with psycopg.connect(dbname='postgres',autocommit=True) as conn:
    if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='vocare_runtime'").fetchone():
        conn.execute(sql.SQL('CREATE ROLE vocare_runtime LOGIN NOSUPERUSER PASSWORD {}').format(sql.Literal(os.environ['VOCARE_LOCAL_DB_PASSWORD'])))
    if not conn.execute("SELECT 1 FROM pg_database WHERE datname='vocare_integration'").fetchone():
        conn.execute('CREATE DATABASE vocare_integration OWNER vocare_runtime')
'''
            setup_env['VOCARE_LOCAL_DB_PASSWORD']=values['database_password']
            subprocess.run([str(python),'-c',setup],env=setup_env,check=True,stdout=log,stderr=log)
            subprocess.run([str(python),'-m','alembic','upgrade','head'],cwd=ROOT/'backend',env=env,check=True,stdout=log,stderr=log)
            subprocess.run([str(python),'scripts/ensure_demo.py'],cwd=ROOT/'backend',env=env,check=True,stdout=log,stderr=log)
            print('啟動本機 Agent 與 FastAPI…',flush=True)
            children.append(subprocess.Popen([str(python),'-m','uvicorn','app.integration.server:create_app','--factory','--host','127.0.0.1','--port',str(args.agent_port),'--no-access-log'],cwd=voice,env=env,stdout=log,stderr=log))
            wait_url(env['VOCARE_AGENT_URL']+'/health',children,{'Authorization':'Bearer '+values['agent_token']})
            children.append(subprocess.Popen([str(python),'-m','uvicorn','app.main:app','--host','127.0.0.1','--port',str(args.backend_port),'--no-access-log'],cwd=ROOT/'backend',env=env,stdout=log,stderr=log))
            wait_url(f'http://127.0.0.1:{args.backend_port}/health/ready',children)
            children.append(subprocess.Popen(['npm','run','dev','--','--host','127.0.0.1','--port',str(args.frontend_port),'--strictPort'],cwd=ROOT/'frontend',env=env,stdout=log,stderr=log))
            wait_url(f'http://127.0.0.1:{args.frontend_port}',children)
            print(f'VoCare 已啟動：{origin}\nFastAPI：http://localhost:{args.backend_port}/docs\n按 Ctrl+C 停止，PostgreSQL 資料會保留。',flush=True)
            while all(child.poll() is None for child in children):
                time.sleep(1)
            raise RuntimeError('其中一個服務已停止，請查看 .integration/runtime.log')
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
                try:child.wait(timeout=30)
                except subprocess.TimeoutExpired:child.kill();child.wait()
        if postgres_started:
            subprocess.run([str(pg_bin/'pg_ctl'),'-D',str(runtime/'postgres'),'-m','fast','stop'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        if socket_directory is not None:
            shutil.rmtree(socket_directory,ignore_errors=True)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\n已停止本次啟動的服務，資料已保留。')
    except (OSError,RuntimeError,subprocess.CalledProcessError) as exc:
        print(str(exc) if isinstance(exc,RuntimeError) else '本機整合啟動失敗，請查看 .integration/runtime.log',file=sys.stderr)
        raise SystemExit(1)
