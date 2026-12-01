"""One-time setup of the VoCare Agent shipped in agent-patches/runtime, for a fresh clone (macOS on Apple Silicon).

    bash setup-agent.sh                    # asks for the API keys (hidden input) and prepares everything
    bash setup-agent.sh --non-interactive  # keys from GROQ_API_KEY / GEMINI_API_KEY / ANAM_API_KEY in the environment
    bash setup-agent.sh --check            # only report what is ready and what is missing; changes nothing

What it does, in order: checks the platform and Python 3.12, creates agent-patches/runtime/.venv-companion,
installs the pinned Agent, integration and backend packages, writes agent-patches/runtime/.env (never committed),
downloads and tries the models the Agent uses (multilingual-e5-small, bge-reranker-v2-m3, Kokoro, Whisper),
searches the shipped health-education index once, and checks the Groq, Gemini and Anam keys with their own
services. The development Mac keeps using its original 語音模型 folder; nothing here touches it.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / 'agent-patches/runtime'
VENV = AGENT / '.venv-companion'
PYTHON = VENV / 'bin/python'
ENV_FILE = AGENT / '.env'
REQUIREMENTS = [AGENT / 'requirements-companion.txt', AGENT / 'requirements-integration.txt', ROOT / 'backend/requirements.txt']
INDEXES = {'v7.1': AGENT / 'data/rag/index/health_education_v7_1_c220.sqlite3',
           'ogdl-subset': AGENT / 'data/rag/index/health_education_ogdl_c220.sqlite3'}
KEYS = [  # name, required, what it is for
    ('GROQ_API_KEY', True, 'Groq：規劃與回覆（必填）'),
    ('GEMINI_API_KEY', False, 'Gemini：雲端語音辨識與朗讀（選填；沒填就用這台 Mac 的 Whisper 與 Kokoro）'),
    ('ANAM_API_KEY', False, 'Anam：真人陪伴形象（選填；沒填首頁只能用卡通陪伴）'),
]
OK, MISSING = '✓', '✗'


def say(mark, text):
    print(f'  {mark} {text}', flush=True)


def read_env(path=ENV_FILE):
    values = {}
    if path.exists():
        for line in path.read_text(encoding='utf-8').splitlines():
            name, sep, value = line.strip().partition('=')
            if sep and not name.startswith('#'):
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in '\'"':
                    value = value[1:-1]
                values[name.strip()] = value
    return values


def write_env(updates):
    """Fill or replace NAME=value lines, keeping comments and order; the file stays private (0600)."""
    if not ENV_FILE.exists():
        shutil.copyfile(AGENT / '.env.example', ENV_FILE)
    lines = ENV_FILE.read_text(encoding='utf-8').splitlines()
    done = set()
    for index, line in enumerate(lines):
        name = line.split('=', 1)[0].strip()
        if '=' in line and not line.lstrip().startswith('#') and name in updates:
            lines[index] = f'{name}={updates[name]}'
            done.add(name)
    lines += [f'{name}={value}' for name, value in updates.items() if name not in done]
    ENV_FILE.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    ENV_FILE.chmod(0o600)


def find_python312():
    for candidate in [shutil.which('python3.12'), '/opt/homebrew/bin/python3.12', '/usr/local/bin/python3.12']:
        if candidate and Path(candidate).exists():
            return candidate
    return None


def http_status(url, headers):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as response:
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except OSError:
        return None


def check_keys(env):
    """Ask each service whether its key works (read-only calls); the key itself is never printed."""
    results = {}
    if env.get('GROQ_API_KEY'):
        results['GROQ_API_KEY'] = http_status('https://api.groq.com/openai/v1/models',
                                              {'Authorization': f"Bearer {env['GROQ_API_KEY']}", 'User-Agent': 'vocare-setup'})
    if env.get('GEMINI_API_KEY'):
        results['GEMINI_API_KEY'] = http_status('https://generativelanguage.googleapis.com/v1beta/models?pageSize=1',
                                                {'x-goog-api-key': env['GEMINI_API_KEY'], 'User-Agent': 'vocare-setup'})
    if env.get('ANAM_API_KEY'):
        results['ANAM_API_KEY'] = http_status('https://api.anam.ai/v1/avatars?page=1&perPage=1',
                                              {'Authorization': f"Bearer {env['ANAM_API_KEY']}", 'User-Agent': 'vocare-setup'})
    return results


# The models the Agent loads (app/rag/embedder.py, app/rag/reranker.py, app/tts/kokoro_provider.py,
# app/stt/mlx_whisper_provider.py), fetched one by one before the trial so a stalled download cannot hang it.
TOKENIZED = ['config.json', 'model.safetensors', 'sentencepiece.bpe.model', 'special_tokens_map.json',
             'tokenizer.json', 'tokenizer_config.json']
# Only the files the Agent reads (the same set as the development Mac's cache); a whole repository would add
# PyTorch and ONNX copies of the same weights, about twice the download.
MODELS = [('intfloat/multilingual-e5-small', '0.5 GB', TOKENIZED), ('BAAI/bge-reranker-v2-m3', '2.1 GB', TOKENIZED),
          ('mlx-community/Kokoro-82M-bf16', '0.3 GB', ['config.json', 'kokoro-v1_0.safetensors', 'voices/z*.safetensors']),
          ('mlx-community/whisper-large-v3-turbo', '1.5 GB', ['config.json', 'weights.safetensors'])]
DOWNLOAD_TIMEOUT = 30 * 60
NO_XET = {'HF_HUB_DISABLE_XET': '1', 'HF_HUB_DOWNLOAD_TIMEOUT': '60'}
SMOKE_TIMEOUT = 15 * 60
DOWNLOAD = 'import sys\nfrom huggingface_hub import snapshot_download\nsnapshot_download(sys.argv[1], allow_patterns=sys.argv[2:])\n'


def download(repo, size, files):
    """One model into the Hugging Face cache; resumes what is already there. On 2026-12-01 the hf-xet downloader
    stalled twice in a clean setup (a closed connection it never noticed), so downloads use plain HTTP
    (HF_HUB_DISABLE_XET=1), where a read that waits 60 s fails and the next try resumes."""
    for attempt in (1, 2, 3):
        try:
            done = subprocess.run([str(PYTHON), '-c', DOWNLOAD, repo, *files], cwd=AGENT, timeout=DOWNLOAD_TIMEOUT,
                                  env=dict(os.environ, **NO_XET),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            if done.returncode == 0:
                say(OK, f'{repo}（{size}）')
                return True
            reason = (done.stderr.strip().splitlines() or ['?'])[-1][:160]
        except subprocess.TimeoutExpired:
            reason = f'{DOWNLOAD_TIMEOUT // 60} 分鐘內沒有下載完'
        say('…', f'{repo} 第 {attempt} 次下載沒有完成：{reason}')
    say(MISSING, f'{repo} 下載失敗；確認網路後重新執行 setup-agent.sh，會從中斷處繼續')
    return False


SMOKE = r'''
import asyncio, json, sys
from app.agent.cli import build_parser, build_retrieval_models
from app.rag.storage import RAGStore
from app.rag.retriever import build_health_rag_retriever
from app.integration.server import rag_index
report = {}
index, report['rag_corpus'] = rag_index()
args = build_parser().parse_args(['--rag-index', str(index), '--data-dir', 'data/integration-unused'])
embedder, reranker = build_retrieval_models(args)
retriever = build_health_rag_retriever(RAGStore(args.rag_index), embedder, reranker=reranker, use_reranker=reranker is not None)
results = retriever.search('高血壓平常要注意什麼')
report['rag_results'] = len(results)
report['rag_reranker'] = reranker is not None
if '--skip-speech' not in sys.argv:
    from app.integration.server import _OnDeviceSpeech
    async def speech():
        local = _OnDeviceSpeech()
        wav = await local.speech_wav('你好，我是 VoCare。')
        text = await local.transcribe(wav, 'audio/wav')
        return len(wav), text
    size, text = asyncio.run(speech())
    report['kokoro_wav_bytes'] = size
    report['whisper_text'] = text if isinstance(text, str) else str(text)
from app.reminiscence import anam
if anam.api_key():
    faces = anam.custom_avatars(max_age=0)
    report['anam_custom_faces'] = len(faces)
    report['anam_same_face_as_dev_mac'] = anam.PREFERRED_CUSTOM in {face['key'] for face in faces}
print('SMOKE ' + json.dumps(report, ensure_ascii=False))
'''


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--non-interactive', action='store_true', help='不詢問，金鑰從環境變數讀取')
    parser.add_argument('--check', action='store_true', help='只檢查，不安裝也不改檔案')
    parser.add_argument('--skip-models', action='store_true', help='不先下載模型（第一次對話時才下載）')
    args = parser.parse_args()
    problems = []

    print('1. 平台與工具')
    if sys.platform != 'darwin' or platform.machine() != 'arm64':
        say(MISSING, f'需要 Apple Silicon 的 Mac（這台是 {sys.platform}/{platform.machine()}）：本機語音 Whisper、Kokoro 使用 Apple 的 MLX。')
        say(' ', 'Windows／Intel 電腦請改用 README 的 Docker 版（start-local.sh），那個版本沒有 Agent 與真人陪伴。')
        return 1
    say(OK, 'macOS（Apple Silicon）')
    python312 = find_python312()
    say(OK if python312 else MISSING, f'Python 3.12：{python312 or "找不到，請先 brew install python@3.12"}')
    tools = {'pg_ctl（PostgreSQL 17）': shutil.which('pg_ctl') or next((p for p in ['/opt/homebrew/opt/postgresql@17/bin/pg_ctl'] if Path(p).exists()), None),
             'npm（Node.js 22.13+）': shutil.which('npm'),
             'ffmpeg（網頁錄音轉檔）': shutil.which('ffmpeg')}
    for label, found in tools.items():
        say(OK if found else MISSING, f'{label}：{found or "找不到"}')
    if not python312:
        problems.append('Python 3.12')
    problems += [label for label, found in tools.items() if not found]
    if problems:
        print('\n請先安裝：brew install python@3.12 postgresql@17 node@22 ffmpeg，再重新執行。')
        return 1

    print('2. Agent 的 Python 環境（agent-patches/runtime/.venv-companion）')
    if PYTHON.exists():
        say(OK, '已存在')
    elif args.check:
        say(MISSING, '尚未建立')
        problems.append('venv')
    else:
        subprocess.run([python312, '-m', 'venv', str(VENV)], check=True)
        say(OK, '已建立')
    if PYTHON.exists() and not args.check:
        uv = shutil.which('uv')
        requirements = [arg for path in REQUIREMENTS for arg in ('-r', str(path))]
        print('  安裝套件（第一次約 5–10 分鐘）…', flush=True)
        if uv:
            subprocess.run([uv, 'pip', 'install', '--python', str(PYTHON), *requirements], check=True)
        else:
            subprocess.run([str(PYTHON), '-m', 'pip', 'install', '--upgrade', 'pip'], check=True, stdout=subprocess.DEVNULL)
            subprocess.run([str(PYTHON), '-m', 'pip', 'install', *requirements], check=True)
        say(OK, '套件已安裝')

    print('3. 金鑰（agent-patches/runtime/.env，不會進 git）')
    env = read_env()
    updates = {}
    for name, required, label in KEYS:
        value = env.get(name, '')
        if not value and not args.check:
            value = os.environ.get(name, '').strip()
            if not value and not args.non_interactive and sys.stdin.isatty():
                value = getpass.getpass(f'  {label}\n  {name}（輸入時不會顯示，直接 Enter 略過）：').strip()
            if value:
                updates[name] = value
        if value:
            say(OK, f'{name} 已設定')
        else:
            say(MISSING if required else '-', f'{name} 未設定（{label}）')
            if required:
                problems.append(name)
    if updates.get('GEMINI_API_KEY') and env.get('VOCARE_SPEECH_PROVIDER', 'local') == 'local':
        updates['VOCARE_SPEECH_PROVIDER'] = 'gemini'
    if (updates or not ENV_FILE.exists()) and not args.check:
        write_env(updates)
    env = read_env()
    say(OK if ENV_FILE.exists() else MISSING, f"語音：{env.get('VOCARE_SPEECH_PROVIDER', 'local')}（雲端失敗時自動改用本機）")
    for name, status in check_keys(env).items():
        good = status == 200
        say(OK if good else MISSING, f'{name} 服務回應 {status or "連不上"}' + ('' if good else '：請確認金鑰是否正確、額度是否用完'))
        if not good and name == 'GROQ_API_KEY':
            problems.append('GROQ_API_KEY 無效')

    print('4. 衛教索引')
    full = INDEXES['v7.1'].is_file() and INDEXES['v7.1'].stat().st_size > 0
    if full:
        say(OK, '正式版 v7.1（這台電腦自己有，不隨 repo 提供）')
    elif INDEXES['ogdl-subset'].is_file():
        say('!', '授權子集（11 篇政府開放授權文章）：正式版 v7.1 有 51 篇未經授權不可散布，所以 repo 只附子集；'
                 '健康問題涵蓋較少，不是論文評估的語料。要完整語料請用遠端模式（docs/REMOTE_AGENT.md）')
    else:
        say(MISSING, '沒有衛教索引')
        problems.append('衛教索引')

    if PYTHON.exists() and not args.skip_models and not args.check:
        print('5. 模型下載與試跑（第一次約 4.5 GB，存在 Hugging Face 快取，預設 ~/.cache/huggingface）…', flush=True)
        for repo, size, files in MODELS:
            if not download(repo, size, files):
                problems.append(f'下載 {repo}')
        try:
            run = subprocess.run([str(PYTHON), '-c', SMOKE], cwd=AGENT, capture_output=True, text=True, timeout=SMOKE_TIMEOUT,
                                 env=dict(os.environ, VOCARE_SPEECH_PROVIDER='local', **NO_XET))
        except subprocess.TimeoutExpired:
            run = subprocess.CompletedProcess([], 1, '', f'試跑超過 {SMOKE_TIMEOUT // 60} 分鐘沒有完成')
        line = next((row for row in run.stdout.splitlines() if row.startswith('SMOKE ')), None)
        if run.returncode or line is None:
            say(MISSING, '試跑失敗，最後幾行訊息：')
            print('\n'.join((run.stderr or run.stdout).strip().splitlines()[-12:]))
            problems.append('模型試跑')
        else:
            smoke = json.loads(line[6:])
            say(OK if smoke['rag_results'] else MISSING, f"衛教檢索（{smoke['rag_corpus']}）：找到 {smoke['rag_results']} 段（reranker {'開' if smoke['rag_reranker'] else '關'}）")
            if 'kokoro_wav_bytes' in smoke:
                say(OK, f"本機朗讀 Kokoro：{smoke['kokoro_wav_bytes'] // 1024} KB；本機辨識 Whisper：「{smoke['whisper_text']}」")
            if 'anam_custom_faces' in smoke:
                same = smoke['anam_same_face_as_dev_mac']
                say(OK, '真人陪伴：' + ('會看到和開發機相同的「VoCare 陪伴員」' if same else
                    'Anam 金鑰可用，但這個帳號沒有開發機的「VoCare 陪伴員」，會顯示 Anam 內建形象（女生・橘色毛衣）'))
            if not smoke['rag_results']:
                problems.append('衛教檢索')

    print()
    if problems:
        print('還沒完成：' + '、'.join(dict.fromkeys(problems)))
        return 1
    print('Agent 已準備好。啟動：bash start-integration.sh；另開終端機檢查真人陪伴：bash check-avatar.sh')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as exc:
        print(f'\n安裝步驟失敗（{exc.cmd[0]}，代碼 {exc.returncode}），請看上方訊息。', file=sys.stderr)
        raise SystemExit(1)
    except KeyboardInterrupt:
        print('\n已取消。')
        raise SystemExit(130)
