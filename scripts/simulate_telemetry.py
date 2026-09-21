#!/usr/bin/env python3
"""One-shot, loopback-only telemetry client. Never loads environment files."""
import argparse
from datetime import datetime, timezone
import getpass
import http.client
import ipaddress
import json
import math
import re
import sys
from urllib.parse import urlsplit
from uuid import uuid4
import warnings


class SafeError(Exception):
    """Only fixed, non-sensitive messages may be surfaced."""


def endpoint(value):
    try:
        if any(ord(c) <= 32 or ord(c) >= 127 for c in value):
            raise ValueError
        url = urlsplit(value)
        host = url.hostname
        if url.scheme not in ('http', 'https') or url.username is not None or url.password is not None:
            raise ValueError
        if url.path not in ('', '/') or url.query or url.fragment:
            raise ValueError
        if host == 'localhost':
            host = '127.0.0.1'  # No DNS resolution or proxy discovery.
        elif host != '127.0.0.1' and not (host and ':' in host and '%' not in host and ipaddress.IPv6Address(host).is_loopback):
            raise ValueError
        port = url.port or (443 if url.scheme == 'https' else 80)
        if url.port == 0:
            raise ValueError
        return url.scheme, host, port
    except (ValueError, TypeError):
        raise SafeError('API 必須為合法的 loopback http/https origin。') from None


def payloads(latitude, longitude, accuracy_m, battery_percent, is_charging, network_type, app_version):
    for name, value, low, high in [('latitude', latitude, -90, 90), ('longitude', longitude, -180, 180), ('accuracy_m', accuracy_m, 0, 10000)]:
        if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high or (name == 'accuracy_m' and value == 0):
            raise SafeError('位置欄位不符合範圍或型別。')
    if type(battery_percent) is not int or not 0 <= battery_percent <= 100:
        raise SafeError('battery_percent 必須是 0 至 100 的整數。')
    if type(is_charging) is not bool or network_type not in ('wifi', 'cellular', 'offline', 'unknown'):
        raise SafeError('充電或網路類型不合法。')
    if not isinstance(app_version, str) or not 1 <= len(app_version) <= 64 or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.+_-]*', app_version):
        raise SafeError('app_version 格式不合法。')
    captured = datetime.now(timezone.utc).isoformat()
    return (
        dict(latitude=latitude, longitude=longitude, accuracy_m=accuracy_m, source='manual', captured_at=captured, client_event_id=str(uuid4())),
        dict(battery_percent=battery_percent, is_charging=is_charging, network_type=network_type, app_version=app_version, captured_at=captured, client_event_id=str(uuid4())),
    )


class Client:
    def __init__(self, base):
        self.scheme, self.host, self.port = endpoint(base)

    def request(self, path, body=None, token=None):
        connection = None
        result = None
        failure = None
        try:
            factory = http.client.HTTPSConnection if self.scheme == 'https' else http.client.HTTPConnection
            connection = factory(self.host, self.port, timeout=10)
            headers = {'Content-Type': 'application/json', 'X-VoCare-CSRF': '1'}
            if token:
                headers['Authorization'] = 'Bearer ' + token
            connection.request('GET' if body is None else 'POST', '/api/v1' + path,
                               body=None if body is None else json.dumps(body), headers=headers)
            response = connection.getresponse()
            # Do not follow redirects, retain cookies, or expose server error bodies.
            if response.status not in (200, 201):
                failure = f'HTTP {response.status}：請求失敗，回應內容已隱藏。' if response.status in (401, 403, 409, 422) else 'HTTP 請求失敗，回應內容已隱藏。'
            else:
                raw = response.read(1048577)
                if len(raw) > 1048576:
                    failure = '回應過大。'
                else:
                    result = json.loads(raw)
                    if not isinstance(result, dict):
                        failure = '回應格式不合法。'
        except Exception:
            failure = '連線、逾時或 JSON 回應錯誤；詳細內容已隱藏。'
        finally:
            if connection is not None:
                connection.close()
        # Raise outside the exception handler: no sensitive chained exception.
        if failure:
            raise SafeError(failure)
        return result


def send(client, email, password, location, device, repeat):
    login = client.request('/auth/login', {'email': email, 'password': password})
    token = login.get('access_token')
    if not isinstance(token, str) or not token or '\r' in token or '\n' in token:
        raise SafeError('登入回應格式不合法。')
    me = client.request('/auth/me', token=token)
    senior = me.get('profile_id')
    if me.get('role') != 'senior' or type(senior) is not int or senior <= 0:
        raise SafeError('只允許登入的長者本人送出。')
    ids = []
    for route, payload in [('locations', location), ('device-status', device)]:
        path = f'/seniors/{senior}/{route}'
        record = client.request(path, payload, token)
        record_id = record.get('id')
        if type(record_id) is not int or record_id <= 0:
            raise SafeError('紀錄回應格式不合法；可能已送出，請勿盲目重試。')
        if repeat:
            repeated = client.request(path, payload, token).get('id')
            if type(repeated) is not int or repeated != record_id:
                raise SafeError('冪等檢查失敗。')
        ids.append(record_id)
    return ids


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes invalid arguments, which may contain credentials.
        raise SafeError('命令列參數不合法；請使用 --help。')


def run(argv=None):
    parser = Parser(description=__doc__)
    parser.add_argument('--api', default='http://127.0.0.1:8000')
    parser.add_argument('--email')
    for field in ('latitude', 'longitude', 'accuracy-m'):
        parser.add_argument('--' + field, type=float, required=True)
    parser.add_argument('--battery-percent', type=int, required=True)
    parser.add_argument('--is-charging', choices=('true', 'false'), required=True)
    parser.add_argument('--network-type', choices=('wifi', 'cellular', 'offline', 'unknown'), required=True)
    parser.add_argument('--app-version', required=True)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--repeat-idempotency-check', action='store_true')
    args = parser.parse_args(argv)
    client = Client(args.api)
    location, device = payloads(args.latitude, args.longitude, args.accuracy_m, args.battery_percent,
                               args.is_charging == 'true', args.network_type, args.app_version)
    if args.dry_run:
        print('未送出（dry-run）；未登入、未發送 HTTP。')
        print(json.dumps({'location': location, 'device': device}, ensure_ascii=False))
        return
    email = args.email or input('Email: ')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)  # Never fall back to echoed input.
        password = getpass.getpass('密碼: ')
    ids = send(client, email, password, location, device, args.repeat_idempotency_check)
    print(f'位置紀錄成功：{ids[0]}')
    print(f'裝置紀錄成功：{ids[1]}')
    print('冪等檢查：' + ('通過' if args.repeat_idempotency_check else '未執行'))


def main(argv=None):
    try:
        run(argv)
        return 0
    except SafeError as error:
        print(str(error), file=sys.stderr)
    except (Exception, KeyboardInterrupt):
        print('操作失敗或已取消；詳細內容已隱藏。', file=sys.stderr)
    return 1


if __name__ == '__main__':
    sys.exit(main())
