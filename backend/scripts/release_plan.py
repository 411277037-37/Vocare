"""Offline plans only. This tool has no deployment, downgrade or restore executor."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'backend'))


def plan(action, image, revision, previous_revision=None, acknowledge_compatible=False):
    if not re.fullmatch(r'[a-zA-Z0-9./_-]+(?:@sha256:[0-9a-f]{64}|:[0-9a-f]{40})', image):
        raise ValueError('image must use a digest or full Git SHA tag')
    if action == 'rollback' and previous_revision != revision and not acknowledge_compatible:
        raise ValueError('Migration compatibility requires manual review and --ack-compatible-schema')
    steps = ['validate configuration and secrets', 'record Git SHA', 'build immutable backend image and Sites artifact', 'create database backup and verify checksum', 'run one locked migration release job', 'start application image', 'wait for ready', 'run read-only smoke checks', 'record release manifest']
    if action == 'rollback':
        steps = ['verify previous immutable image and schema compatibility', 'take and verify a fresh backup', 'select previous application image only', 'wait for ready', 'run read-only smoke checks', 'record rollback manifest; never downgrade or restore database automatically']
    return {'mode': 'plan', 'action': action, 'image_tag': image, 'alembic_revision': revision, 'steps': steps}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['release', 'rollback'])
    parser.add_argument('--image', required=True)
    parser.add_argument('--previous-revision')
    parser.add_argument('--ack-compatible-schema', action='store_true')
    parser.add_argument('--dry-run', action='store_true', help='Default; no executor exists')
    parser.add_argument('--validate-config', action='store_true')
    parser.add_argument('--record', type=Path, help='Write private manifest only, after successful smoke checks')
    parser.add_argument('--backup-manifest', type=Path)
    parser.add_argument('--smoke-report', type=Path)
    args = parser.parse_args()
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory
        config = Config(ROOT / 'backend/alembic.ini')
        config.set_main_option('script_location', str(ROOT / 'backend/alembic'))
        heads = ScriptDirectory.from_config(config).get_heads()
        if len(heads) != 1: raise ValueError('Alembic must have one head')
        sha = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
        if args.validate_config:
            from app.config import settings
            from app.security import validate_security_settings
            if settings.app_env != 'production': raise ValueError('APP_ENV must be production')
            validate_security_settings()
        result = plan(args.action, args.image, heads[0], args.previous_revision, args.ack_compatible_schema)
        result.update(git_commit=sha, created_at=datetime.now(timezone.utc).isoformat(), configuration='validated' if args.validate_config else 'pending operator validation')
        if args.record:
            if not args.validate_config or not args.backup_manifest or not args.smoke_report:
                raise ValueError('record requires validated config, backup manifest and smoke report')
            from app.operations_backup import verify_backup
            from scripts.production_smoke import CHECKS
            backup = verify_backup(args.backup_manifest.with_suffix('').with_suffix('.dump'))
            smoke = json.loads(args.smoke_report.read_text())
            if set(smoke) != set(CHECKS) or not all(v is True for v in smoke.values()): raise ValueError('smoke checks must all pass')
            result = {key: result[key] for key in ('git_commit', 'image_tag', 'created_at', 'alembic_revision')}
            result.update(backup_manifest=args.backup_manifest.name, backup_sha256=backup['sha256'], healthcheck=smoke)
            import os
            fd = os.open(args.record, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as handle: json.dump(result, handle, indent=2)
        print(json.dumps(result, indent=2))
    except Exception:
        print('Release plan rejected: check configuration, immutable image, schema compatibility or evidence', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
