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
from urllib.parse import urlparse, quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]


def wait_url(url, children, headers=None, timeout=120, context=None):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if any(process.poll() is not None for process in children):
            raise RuntimeError('服務啟動失敗，請查看 .integration/runtime.log')
        try:
            with urlopen(Request(url, headers=headers or {}), timeout=2, context=context) as response:
                if response.status == 200:
                    return
        except OSError:
            pass
        time.sleep(.25)
    raise RuntimeError('服務啟動逾時，請查看 .integration/runtime.log')


def lan_address():
    """This computer's address on the local network (no packet is sent; the OS only picks the outgoing interface)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(('192.0.2.1', 9))
            address = probe.getsockname()[0]
        except OSError:
            address = ''
    if not address or address.startswith('127.'):
        raise RuntimeError('找不到這台電腦的區網 IP，請確認已連上 Wi-Fi，或改用 --public-url')
    return address


BUNDLED_AGENT = ROOT / 'agent-patches/runtime'


def agent_ready(path):
    return (path / '.venv-companion/bin/python').exists() and (path / 'app/integration/server.py').is_file()


def default_voice_project():
    """Where the Agent lives: VOCARE_VOICE_PROJECT, else the original 語音模型 folder next to this checkout
    (the development Mac), else the Agent source shipped in this repository (prepared by setup-agent.sh).
    The old default only looked for ../../語音模型, so a clone anywhere else found no Agent at all."""
    if os.getenv('VOCARE_VOICE_PROJECT'):
        return Path(os.environ['VOCARE_VOICE_PROJECT'])
    for candidate in (ROOT.parents[1] / '語音模型', BUNDLED_AGENT):
        if agent_ready(candidate):
            return candidate
    return BUNDLED_AGENT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--voice-project', type=Path, default=None,
        help='Agent（語音模型）資料夾；預設依序找 VOCARE_VOICE_PROJECT、../../語音模型、agent-patches/runtime')
    parser.add_argument('--database-port', type=int)
    parser.add_argument('--frontend-port', type=int)
    parser.add_argument('--backend-port', type=int)
    parser.add_argument('--agent-port', type=int)
    parser.add_argument('--check', action='store_true')
    # Apple 健康 pairing: the QR must open on an iPhone, so by default the page listens on 0.0.0.0 and is announced
    # with this computer's LAN address (plain http: development testing only). APP_PUBLIC_URL or --public-url
    # (an HTTPS tunnel) take precedence; --local-only keeps everything on 127.0.0.1 as before.
    parser.add_argument('--public-url', help='其他裝置連得到的前端網址（正式請用 HTTPS），也可用環境變數 APP_PUBLIC_URL')
    parser.add_argument('--local-only', action='store_true', help='只讓這台電腦連線（iPhone 無法配對 Apple 健康）')
    parser.add_argument('--lan', action='store_true', help=argparse.SUPPRESS)  # the default now; kept for old commands
    # Remote Agent mode (docs/REMOTE_AGENT.md): this computer's Agent also serves backends elsewhere, over HTTPS
    # only, to the service tokens in .integration/agent-tokens.json (scripts/agent_tokens.py). Those backends must
    # use this same database; the Agent refuses any other.
    parser.add_argument('--share-agent', action='store_true', help='讓其他後端以 HTTPS 使用這台的 Agent（需先執行 scripts/agent_tls.py）')
    parser.add_argument('--agent-tls-dir', type=Path, default=ROOT / '.integration/agent-tls')
    parser.add_argument('--agent-tls-name', default='127.0.0.1', help='本機後端連 Agent 用的名稱（必須在憑證裡）')
    parser.add_argument('--agent-bind', default='0.0.0.0', help='分享時 Agent 聽的位址（例如只給 Tailscale 的 100.x 位址）')
    args = parser.parse_args()
    voice = (args.voice_project or default_voice_project()).expanduser().resolve()
    python = voice / '.venv-companion/bin/python'
    if not agent_ready(voice):
        raise RuntimeError(f'找不到可執行的 Agent（{voice}）。第一次使用請先執行 bash setup-agent.sh；'
                           '或用 --voice-project 指定原本的「語音模型」資料夾')
    print(f'Agent：{voice}', flush=True)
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
    public = origin
    configured = args.public_url or os.environ.get('APP_PUBLIC_URL', '')
    if configured:
        public = configured.rstrip('/')
    elif not args.local_only:
        try:
            public = f'http://{lan_address()}:{args.frontend_port}'
        except RuntimeError as exc:
            print(f'{exc}；Apple 健康配對需要 iPhone 連得到的網址。', flush=True)
    origins = list(dict.fromkeys([origin, f'http://127.0.0.1:{args.frontend_port}', public]))
    public_host = urlparse(public).hostname or ''
    env.update(APP_ENV='development', VOCARE_SKIP_DOTENV='1',DATABASE_URL=dsn,JWT_SECRET=values['jwt_secret'],
        VOCARE_ASSISTANT_PROVIDER='agent',VOCARE_AGENT_TOKEN=values['agent_token'],
        VOCARE_AGENT_URL=f'http://127.0.0.1:{args.agent_port}',DEMO_MODE='true',
        ALLOWED_ORIGINS=','.join(origins),
        TRUSTED_HOSTS='localhost,127.0.0.1,testserver',API_DOCS_ENABLED='true',
        MEMORY_STORAGE_BACKEND='local',MEMORY_STORAGE_LOCAL_DIR=str(runtime/'memory-images'),
        VOCARE_BACKEND_PROXY_TARGET=f'http://127.0.0.1:{args.backend_port}',
        PUBLIC_FRONTEND_URL=public,APP_PUBLIC_URL=public,REFRESH_COOKIE_SECURE='false',
        VOCARE_EXTRA_ALLOWED_HOSTS=public_host,
        WRANGLER_SEND_METRICS='false',WRANGLER_WRITE_LOGS='false',
        VITE_API_BASE_URL='/api/v1',LOG_FORMAT='text')
    agent_context = None
    agent_host = '127.0.0.1'
    uvicorn_tls = []
    if args.share_agent:
        tls = args.agent_tls_dir.expanduser().resolve()
        if not all((tls/name).is_file() for name in ('ca.pem','server.pem','server-key.pem')):
            raise RuntimeError('分享 Agent 需要 HTTPS 憑證：先執行 python3 scripts/agent_tls.py')
        tokens_file = runtime/'agent-tokens.json'
        if not tokens_file.exists():
            tokens_file.write_text('{}\n')
            tokens_file.chmod(0o600)
        import ssl
        agent_context = ssl.create_default_context(cafile=str(tls/'ca.pem'))
        agent_host = args.agent_bind
        uvicorn_tls = ['--ssl-certfile',str(tls/'server.pem'),'--ssl-keyfile',str(tls/'server-key.pem')]
        env.update(VOCARE_AGENT_URL=f'https://{args.agent_tls_name}:{args.agent_port}',VOCARE_AGENT_CA_FILE=str(tls/'ca.pem'),
                   VOCARE_AGENT_TOKENS_FILE=str(tokens_file))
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
            children.append(subprocess.Popen([str(python),'-m','uvicorn','app.integration.server:create_app','--factory','--host',agent_host,'--port',str(args.agent_port),'--no-access-log',*uvicorn_tls],cwd=voice,env=env,stdout=log,stderr=log))
            wait_url(env['VOCARE_AGENT_URL']+'/health',children,{'Authorization':'Bearer '+values['agent_token']},context=agent_context)
            children.append(subprocess.Popen([str(python),'-m','uvicorn','app.main:app','--host','127.0.0.1','--port',str(args.backend_port),'--no-access-log'],cwd=ROOT/'backend',env=env,stdout=log,stderr=log))
            wait_url(f'http://127.0.0.1:{args.backend_port}/health/ready',children)
            # Every interface, so the iPhone reaches the page (the API stays on 127.0.0.1 behind the /api/v1 proxy).
            frontend_host = '127.0.0.1' if args.local_only else '0.0.0.0'
            children.append(subprocess.Popen(['npm','run','dev','--','--host',frontend_host,'--port',str(args.frontend_port),'--strictPort'],cwd=ROOT/'frontend',env=env,stdout=log,stderr=log))
            wait_url(f'http://127.0.0.1:{args.frontend_port}',children)
            print(f'VoCare 已啟動：{origin}\nFastAPI：http://localhost:{args.backend_port}/docs\n按 Ctrl+C 停止，PostgreSQL 資料會保留。',flush=True)
            if args.share_agent:
                print(f'Agent 已以 HTTPS 分享：https://<這台的名稱或 IP>:{args.agent_port}（只接受 agent-tokens.json 的服務金鑰，且必須使用同一個資料庫）',flush=True)
            if public != origin:
                print(f'iPhone（Apple 健康配對）使用：{public}',flush=True)
                if public.startswith('http://'):
                    print('提醒：區域網路 HTTP 僅供開發連線測試；正式配對與健康資料同步請用 HTTPS（APP_PUBLIC_URL=https://…）。',flush=True)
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
