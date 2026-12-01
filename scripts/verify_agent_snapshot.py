"""Check that agent-patches/runtime matches its manifest and, optionally, the Agent a launcher will run.

    python3 scripts/verify_agent_snapshot.py                      # snapshot files vs source-manifest.json
    python3 scripts/verify_agent_snapshot.py --agent ../語音模型   # also: does that Agent run the same code?
    python3 scripts/verify_agent_snapshot.py --refresh FILE ...    # record new hashes for files copied in

The demo must run the same Agent code that teammates get from this repository; a file that differs in either
place is listed by path. Only Python's standard library.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / 'agent-patches/runtime'
MANIFEST = SNAPSHOT / 'source-manifest.json'


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--agent', type=Path, help='an Agent folder to compare with the snapshot (e.g. 語音模型)')
    parser.add_argument('--refresh', nargs='+', metavar='FILE', help='snapshot-relative paths whose hashes to record')
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text())
    entries = {entry['path']: entry for entry in manifest['files']}
    if args.refresh:
        for path in args.refresh:
            file = SNAPSHOT / path
            entries[path] = {'path': path, 'sha256': digest(file), 'bytes': file.stat().st_size}
        manifest['files'] = [entries[path] for path in sorted(entries)]
        MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
        print(f'recorded {len(args.refresh)} file(s)')
    bad = [path for path, entry in entries.items()
           if not (SNAPSHOT / path).is_file() or digest(SNAPSHOT / path) != entry['sha256']]
    print(f'snapshot: {len(entries)} files, {len(bad)} differ from the manifest' + (f': {bad[:20]}' if bad else ''))
    if args.agent:
        agent = args.agent.expanduser().resolve()
        differ = [path for path in entries if not (agent / path).is_file() or digest(agent / path) != entries[path]['sha256']]
        extra = [str(p.relative_to(agent)) for folder in ('app', 'tests', 'scripts') for p in (agent / folder).rglob('*.py')
                 if '__pycache__' not in p.parts and str(p.relative_to(agent)) not in entries]
        print(f'{agent}: {len(differ)} differ, {len(extra)} Python files not in the snapshot'
              + (f'\n  differ: {differ[:20]}' if differ else '') + (f'\n  missing: {extra[:20]}' if extra else ''))
        bad += differ + extra
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
