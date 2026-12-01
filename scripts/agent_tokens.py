"""Service tokens for backends that use this computer's Agent remotely (remote Agent mode, docs/REMOTE_AGENT.md).

    python3 scripts/agent_tokens.py add teammate-windows   # prints a new token once; only its hash is kept
    python3 scripts/agent_tokens.py list
    python3 scripts/agent_tokens.py revoke teammate-windows

The file is .integration/agent-tokens.json (mode 0600): {name: "sha256:<hex>"}. The running Agent re-reads it when
it changes, so revoking takes effect at the next request without a restart. Give each backend its own name, so one
can be revoked alone. Send the token over a private channel; never commit it or paste it into an issue or chat log.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FILE = ROOT / '.integration/agent-tokens.json'


def load(path):
    return json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}


def save(path, tokens):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(tokens, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    os.chmod(temporary, 0o600)
    temporary.replace(path)  # atomic, so the Agent never reads half a file


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('action', choices=['add', 'list', 'revoke'])
    parser.add_argument('name', nargs='?')
    parser.add_argument('--file', type=Path, default=DEFAULT_FILE)
    args = parser.parse_args()
    tokens = load(args.file)
    if args.action == 'list':
        print('\n'.join(sorted(tokens)) or '（沒有遠端後端）')
        return 0
    if not args.name or not re.fullmatch(r'[A-Za-z0-9._-]{1,64}', args.name):
        parser.error('名稱只能用英數字、點、底線、連字號（1–64 字）')
    if args.action == 'revoke':
        if tokens.pop(args.name, None) is None:
            print(f'沒有 {args.name}')
            return 1
        save(args.file, tokens)
        print(f'已撤銷 {args.name}；正在執行的 Agent 下一個請求起就會拒絕它')
        return 0
    if args.name in tokens:
        print(f'{args.name} 已存在；要換新請先 revoke')
        return 1
    token = secrets.token_urlsafe(36)
    tokens[args.name] = 'sha256:' + hashlib.sha256(token.encode()).hexdigest()
    save(args.file, tokens)
    print(f'{args.name} 的服務金鑰（只顯示這一次，請用私人管道交給對方，填在對方 backend/.env 的 VOCARE_AGENT_TOKEN）：')
    print(token)
    return 0


if __name__ == '__main__':
    sys.exit(main())
