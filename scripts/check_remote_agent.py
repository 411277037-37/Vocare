"""Check every AI feature of a running VoCare through its web address, as a browser on another computer would.

    python3 scripts/check_remote_agent.py --url http://localhost:5173              # read-only checks
    python3 scripts/check_remote_agent.py --url http://localhost:5173 --allow-writes   # full round trip

Read-only: signs in as the 展示模式 senior and reports the Agent mode (local/remote), reachability, whether the
Agent uses this deployment's database, and the 真人陪伴 (Anam) session. --allow-writes also has real conversation
turns and so STORES them (use a test copy, never the account you demo with): TTS, STT of that speech, a health
question answered from the 衛教 corpus (RAG), a fact that should become a long-term memory, the decision record
(CareScore, LinUCB v2, the v3 shadow, DecisionTrace) and a barge-in report. Only Python's standard library.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
import uuid


class Client:
    def __init__(self, base):
        self.base = base.rstrip('/')
        self.token = None

    def call(self, path, body=None, *, raw=False, method=None, content_type=None, timeout=180):
        headers = {'x-vocare-csrf': '1', 'Origin': self.base, 'User-Agent': 'vocare-check'}
        if self.token:
            headers['Authorization'] = f'Bearer {self.token}'
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            headers['Content-Type'] = content_type or 'application/json'
        request = urllib.request.Request(self.base + path, data=data, headers=headers,
                                         method=method or ('POST' if data is not None else 'GET'))
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = response.read()
                return response.status, (payload if raw else json.loads(payload or b'null'))
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.loads(exc.read() or b'null')
            except ValueError:
                return exc.code, None
        except OSError as exc:
            return None, str(exc)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--url', default='http://127.0.0.1:5173')
    parser.add_argument('--allow-writes', action='store_true', help='實際對話並寫入（只用在測試資料）')
    args = parser.parse_args()
    client = Client(args.url)
    results = []

    def check(ok, text, detail=''):
        results.append((bool(ok), text))
        print(f"  {'✓' if ok else '✗'} {text}" + (f'\n      → {detail}' if detail and not ok else ''), flush=True)
        return ok

    def error_text(body):
        return (body or {}).get('error', {}).get('message') if isinstance(body, dict) else str(body)

    print(f'檢查 {client.base}')
    status, login = client.call('/api/v1/auth/demo', {'role': 'senior'})
    if not check(status == 200, f'以展示長者登入 {status}', error_text(login)):
        return 1
    client.token = login['access_token']
    senior = login['user']['profile_id']
    status, state = client.call('/api/v1/assistant/status')
    if not check(status == 200 and state.get('reachable'), f"AI 服務：{state.get('mode')}，{state.get('host')}，"
                 f"{state.get('latency_ms')} ms" if status == 200 else f'狀態 {status}', (state or {}).get('message')):
        return 1
    check(state.get('database_match') is True, '與 Agent 使用同一個資料庫', state.get('message'))
    status, faces = client.call('/api/v1/assistant/companion')
    check(status == 200 and faces.get('configured'), f"真人陪伴形象：{faces.get('default') if status == 200 else status}",
          error_text(faces))
    if status == 200 and faces.get('configured'):
        status, session = client.call('/api/v1/assistant/companion/session', {'avatar': faces['default']})
        check(status == 200 and session.get('session_token'), f'Anam 短期連線權杖 {status}（主機發給瀏覽器，金鑰不離開主機）')
    if not args.allow_writes:
        print('\n（未加 --allow-writes：沒有測試會寫入資料的對話）')
        return 0 if all(ok for ok, _ in results) else 1

    def respond(message):
        request_id = str(uuid.uuid4())
        started = time.monotonic()
        status, reply = client.call('/api/v1/assistant/respond', {'senior_id': senior, 'message': message,
                                                                   'request_id': request_id})
        return status, reply, request_id, round(time.monotonic() - started, 1)

    def completed(status, reply):
        return status == 200 and isinstance(reply, dict) and reply.get('status') == 'completed'

    status, reply, hello_id, seconds = respond('你好')
    check(completed(status, reply), f"對話（{seconds} 秒）：{(reply or {}).get('reply', '')[:50]}", error_text(reply))
    status, wav = client.call('/api/v1/assistant/speech', {'senior_id': senior, 'request_id': hello_id}, raw=True)
    if check(status == 200 and wav[:4] == b'RIFF', f'TTS 朗讀 {status}（{len(wav) if status == 200 else 0} bytes）'):
        status, heard = client.call(f'/api/v1/assistant/transcribe?senior_id={senior}', wav, content_type='audio/wav')
        check(status == 200 and heard.get('text'), f"STT 辨識剛才的朗讀：{(heard or {}).get('text', '')[:40]}", error_text(heard))
    status, reply, _, seconds = respond('高血壓平常要注意什麼？')
    if not completed(status, reply):  # the model service sometimes ends a reply early; the turn says so, and one retry
        print(f"  … 第一次沒有完成（{(reply or {}).get('status')}：{(reply or {}).get('reply', '')[:30]}），再問一次", flush=True)
        status, reply, _, seconds = respond('高血壓平常要注意什麼？')
    sources = (reply or {}).get('sources') or []
    check(completed(status, reply) and sources, f'衛教 RAG（{seconds} 秒）：引用 {len(sources)} 個來源', error_text(reply))
    marker = ['烏龍茶', '桂花茶', '菊花茶', '麥茶', '紅棗茶', '薑茶'][int(time.time()) % 6]
    status, memories = client.call(f'/api/v1/assistant/memories?senior_id={senior}')
    before = {entry.get('id') for entry in (memories or {}).get('entries', [])} if status == 200 else set()
    status, reply, _, _ = respond(f'跟你說，我最喜歡喝{marker}，每天下午都會泡一壺。')
    check(completed(status, reply), f'告訴 VoCare 一件事 {status}', error_text(reply))
    remembered, started = False, time.monotonic()
    print('  … 記憶在對話停止約 2 分鐘後才整理，最多等 4 分鐘', flush=True)
    for _ in range(48):
        status, memories = client.call(f'/api/v1/assistant/memories?senior_id={senior}')
        # A new memory about this drink; the model sometimes miswrites one character (seen: 紅棗茶 saved as 紅棣茶),
        # so the drink's first and last characters are enough, and the saved words are printed as evidence.
        new = [entry.get('content') or '' for entry in (memories or {}).get('entries', [])
               if status == 200 and entry.get('id') not in before]
        found = [content for content in new if marker in content or (marker[0] in content and marker[-1] in content)]
        if found:
            remembered = '、'.join(found)
            break
        time.sleep(5)
    check(remembered, f'長期記憶：說「{marker}」，{round(time.monotonic() - started)} 秒後存成「{remembered or "（沒有）"}」',
          '4 分鐘內沒有出現在記憶清單')
    status, adaptive = client.call(f'/api/v1/assistant/adaptive?senior_id={senior}&limit=5')
    keys = sorted(adaptive) if isinstance(adaptive, dict) else []
    check(status == 200 and {'care', 'linucb', 'learning'} <= set(keys),
          f"決策紀錄（CareScore、LinUCB v2／v3 影子、DecisionTrace）：{', '.join(keys)}", error_text(adaptive))
    status, interrupted = client.call(f'/api/v1/assistant/requests/{hello_id}/interrupted?senior_id={senior}', {})
    check(status == 200, f'Barge-in 中斷回報 {status}：{json.dumps(interrupted, ensure_ascii=False)[:80]}', error_text(interrupted))
    print()
    failed = [text for ok, text in results if not ok]
    print('全部通過。' if not failed else f'{len(failed)} 項沒有通過。')
    return 0 if not failed else 1


if __name__ == '__main__':
    sys.exit(main())
