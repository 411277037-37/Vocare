"""Read-only HTTP checks. Explicit endpoints only; no credentials or data writes."""
import argparse
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit
import httpx

CHECKS = ('live', 'ready', 'frontend', 'cors_allowed', 'cors_denied', 'unauthenticated', 'metrics_denied', 'docs_disabled')


def smoke(client, api, frontend):
    def get(path): return client.get(api + path)
    allowed = client.options(api + '/api/v1/auth/refresh', headers={'Origin': frontend, 'Access-Control-Request-Method': 'POST', 'Access-Control-Request-Headers': 'x-vocare-csrf,content-type'})
    denied = client.options(api + '/api/v1/auth/refresh', headers={'Origin': 'https://untrusted.invalid', 'Access-Control-Request-Method': 'POST'})
    page = client.get(frontend + '/')
    results = dict(
        live=get('/health/live').status_code == 200,
        ready=get('/health/ready').status_code == 200,
        frontend=page.status_code == 200 and 'text/html' in page.headers.get('content-type', ''),
        cors_allowed=allowed.status_code == 200 and allowed.headers.get('access-control-allow-origin') == frontend and allowed.headers.get('access-control-allow-credentials') == 'true',
        cors_denied=denied.status_code == 400 and not denied.headers.get('access-control-allow-origin'),
        unauthenticated=get('/api/v1/auth/me').status_code == 401,
        metrics_denied=get('/metrics').status_code in {403, 404},
        docs_disabled=all(get(path).status_code == 404 for path in ('/docs', '/redoc', '/openapi.json')),
    )
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api', required=True)
    parser.add_argument('--frontend', required=True)
    parser.add_argument('--report', type=Path)
    args = parser.parse_args()
    try:
        for address in (args.api, args.frontend):
            url = urlsplit(address)
            if url.scheme != 'https' or not url.hostname or url.username or url.password or url.query or url.fragment or url.path not in {'', '/'}:
                raise ValueError()
        with httpx.Client(timeout=10, follow_redirects=False, trust_env=False) as client:
            result = smoke(client, args.api.rstrip('/'), args.frontend.rstrip('/'))
        if args.report:
            fd = os.open(args.report, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as handle: json.dump(result, handle)
        print(json.dumps(result))
        return 0 if all(result.values()) else 1
    except Exception:
        print('Smoke checks failed; verify endpoint configuration and readiness', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
