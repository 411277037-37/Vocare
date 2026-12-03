"""Check the 真人陪伴 (Anam) chain of a running VoCare, the same way the browser reaches it.

    bash check-avatar.sh                       # page on http://127.0.0.1:5173
    bash check-avatar.sh --url http://127.0.0.1:5273
    bash check-avatar.sh --speak               # also one 「你好」 turn and its face audio (writes a chat turn!)

Signs in with the 展示模式 senior (DEMO_MODE), then: the Anam SDK file, /assistant/companion (is a key set,
which faces), the face's still picture, a short-lived Anam session token (proves the key works; no video is
streamed, so no Anam minutes are used). --speak adds one real reply and its 16 kHz face audio; it stores a
conversation turn, so use it on a test copy, not on the account you demo with. Only Python's standard library.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
import uuid

DEV_MAC_FACE = '17eb41c9-835f-427c-a0d9-46954d6b7196'  # the account's own 「陪伴員・微笑」 (app/reminiscence/anam.py)


class Client:
    def __init__(self, base):
        self.base = base.rstrip('/')
        self.token = None

    def call(self, path, body=None, *, raw=False, timeout=60):
        headers = {'x-vocare-csrf': '1', 'Origin': self.base, 'User-Agent': 'vocare-check'}
        if self.token:
            headers['Authorization'] = f'Bearer {self.token}'
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method='POST' if data else 'GET')
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = response.read()
                return response.status, (payload if raw else json.loads(payload or b'null'))
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:300].decode('utf-8', 'replace')
            return exc.code, detail
        except OSError as exc:
            return None, str(exc)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--url', default='http://127.0.0.1:5173', help='VoCare 網頁網址（start-integration.sh 印出的那個）')
    parser.add_argument('--speak', action='store_true', help='另外試一輪對話與嘴型聲音（會寫入一筆對話）')
    args = parser.parse_args()
    client = Client(args.url)
    failures = []

    def check(ok, text, hint=''):
        print(f"  {'✓' if ok else '✗'} {text}" + ('' if ok or not hint else f'\n      → {hint}'), flush=True)
        if not ok:
            failures.append(text)
        return ok

    print(f'檢查 {client.base}')
    status, _ = client.call('/', raw=True)
    if not check(status == 200, f'網頁 {status or "連不上"}', '先執行 bash start-integration.sh，並用它印出的網址'):
        return 1
    status, sdk = client.call('/vendor/anam/anam.js', raw=True)
    check(status == 200 and len(sdk) > 50_000, f'Anam 瀏覽器 SDK（{len(sdk) if status == 200 else status}）',
          'frontend/public/vendor/anam/anam.js 應該在 repo 裡')
    status, config = client.call('/api/v1/auth/config')
    if not check(status == 200 and isinstance(config, dict) and config.get('demo_mode'), f'展示模式 {status}',
                 '後端沒有回應或 DEMO_MODE 沒開；看 .integration/runtime.log'):
        return 1
    status, login = client.call('/api/v1/auth/demo', {'role': 'senior'})
    if not check(status == 200, f'以展示長者登入 {status}', str(login)[:200]):
        return 1
    client.token = login['access_token']
    senior = login['user']['profile_id']

    status, faces = client.call('/api/v1/assistant/companion')
    if not check(status == 200, f'後端 → Agent 的形象設定 {status}',
                 'Agent 沒有啟動或 VOCARE_ASSISTANT_PROVIDER 不是 agent（Docker 版沒有真人陪伴）'):
        return 1
    if not check(faces.get('configured'), 'Anam 金鑰已設定' if faces.get('configured') else 'Anam 金鑰未設定',
                 '在 agent-patches/runtime/.env（或原本語音模型的 .env）填 ANAM_API_KEY，重新啟動整合版'):
        return 1
    default = faces.get('default')
    label = next((face['label'] for face in faces.get('avatars', []) if face['key'] == default), default)
    same = default == DEV_MAC_FACE
    check(bool(default), f"預設形象：{label}（{'和開發機相同的 VoCare 陪伴員' if same else 'Anam 內建形象；要和開發機相同需用同一個 Anam 帳號的金鑰'}）；可選 {len(faces.get('avatars', []))} 個")
    status, poster = client.call(f'/api/v1/assistant/companion/poster/{default}', raw=True)
    check(status == 200 and len(poster) > 5_000, f'形象靜態圖 {status}（{len(poster) if status == 200 else 0} bytes）',
          'Agent 連不上 Anam 或金鑰無效')
    status, session = client.call('/api/v1/assistant/companion/session', {'avatar': default})
    check(status == 200 and bool(isinstance(session, dict) and session.get('session_token')), f'Anam 連線權杖 {status}',
          '金鑰無效、額度用完（429），或這個帳號不能使用此形象')

    if args.speak:
        request_id = str(uuid.uuid4())
        status, reply = client.call('/api/v1/assistant/respond', {'senior_id': senior, 'message': '你好', 'request_id': request_id},
                                    timeout=120)
        if check(status == 200, f"對話一輪 {status}：{(reply.get('reply') if isinstance(reply, dict) else str(reply))[:60]}"):
            status, audio = client.call('/api/v1/assistant/companion/speech',
                                        {'senior_id': senior, 'request_id': request_id, 'part': 0}, timeout=120)
            check(status == 200 and isinstance(audio, dict) and audio.get('seconds', 0) > 0,
                  f"嘴型用的聲音 {status}（{audio.get('seconds') if isinstance(audio, dict) else '-'} 秒）",
                  '雲端朗讀失敗且本機 Kokoro 也失敗；看 .integration/runtime.log')

    print()
    if failures:
        print(f'有 {len(failures)} 項沒有通過。')
        return 1
    print('真人陪伴的設定都正常。長者首頁的「卡通陪伴／真人陪伴」選「真人陪伴」，開始說話後形象就會跟著回覆說話。')
    return 0


if __name__ == '__main__':
    sys.exit(main())
