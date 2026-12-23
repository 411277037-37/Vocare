"""Simulator-only tests: fake transport, no database, sockets or env files."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import UUID

spec = importlib.util.spec_from_file_location('simulator', Path(__file__).resolve().parents[1] / 'simulate_telemetry.py')
sim = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sim)
SECRET = 'DO-NOT-PRINT-token-cookie-password'
ARGS = ['--latitude', '0', '--longitude', '0', '--accuracy-m', '10', '--battery-percent', '50', '--is-charging', 'false', '--network-type', 'wifi', '--app-version', '0.1-test']


class SimulatorTest(unittest.TestCase):
    def values(self, **changes):
        data = dict(latitude=0, longitude=0, accuracy_m=10, battery_percent=50, is_charging=False, network_type='wifi', app_version='0.1-test')
        data.update(changes)
        return sim.payloads(**data)

    def invoke(self, args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = sim.main(args)
        text = out.getvalue() + err.getvalue()
        self.assertNotIn(SECRET, text)
        self.assertNotIn('Traceback', text)
        return code, text

    def test_loopback(self):
        for url in ['http://localhost:8000', 'https://127.0.0.1:8000/', 'http://[::1]:8000', 'https://[0:0:0:0:0:0:0:1]']:
            with self.subTest(url=url):
                self.assertIn(sim.endpoint(url)[1], ('127.0.0.1', '::1', '0:0:0:0:0:0:0:1'))

    def test_external_and_ambiguous_urls(self):
        for url in ['https://example.com', 'http://192.168.1.1', 'http://8.8.8.8', 'http://[2001:db8::1]', 'http://127.0.0.2', 'http://127.1', 'http://localhost.evil', 'http://localhost@evil', 'http://user:pass@localhost', 'http://localhost/path', 'http://localhost?token=x', 'http://localhost#x', 'ftp://localhost', 'http://localhost:0', 'http://[::1%lo0]', 'http://localhost\n']:
            with self.subTest(url=url), self.assertRaises(sim.SafeError): sim.endpoint(url)

    def test_validation(self):
        for field, invalid in {'latitude': [-91, 91, True, '0', float('nan')], 'longitude': [-181, 181, float('inf')], 'accuracy_m': [0, -1, 10001, True], 'battery_percent': [-1, 101, True, False, 50.0, 1.5, '50'], 'is_charging': [0, 'false'], 'network_type': ['ethernet', ''], 'app_version': ['', 'x'*65, 'invalid version', '\n']}.items():
            for value in invalid:
                with self.subTest(field=field, value=value), self.assertRaises(sim.SafeError): self.values(**{field: value})

    def test_boundaries_and_event_ids(self):
        for battery in [0, 100]:
            location, device = self.values(latitude=-90, longitude=180, accuracy_m=10000, battery_percent=battery)
            self.assertNotEqual(UUID(location['client_event_id']), UUID(device['client_event_id']))
            self.assertEqual(location['source'], 'manual')
            self.assertIn('+00:00', location['captured_at'])
            self.assertNotIn('senior_id', location)
        first, second = self.values()[0], self.values()[0]
        self.assertNotEqual(first['client_event_id'], second['client_event_id'])

    def test_dry_run_no_auth_no_http(self):
        with patch.object(sim.Client, 'request', side_effect=AssertionError) as request, patch.object(sim.getpass, 'getpass', side_effect=AssertionError) as password:
            code, text = self.invoke(ARGS + ['--dry-run', '--email', SECRET])
            self.assertEqual(code, 0); self.assertIn('未送出', text)
            request.assert_not_called(); password.assert_not_called()

    def test_no_password_or_senior_cli_override(self):
        for extra in [['--password', SECRET], ['--senior-id', '999'], ['--battery-percent', '1.5'], ['--battery-percent', 'true']]:
            with self.subTest(extra=extra): self.assertEqual(self.invoke(ARGS + extra)[0], 1)

    def test_send_and_idempotency_identity(self):
        for repeat in [False, True]:
            calls = []
            def request(path, body=None, token=None):
                calls.append((path, body, token))
                if path == '/auth/login': return {'access_token': SECRET}
                if path == '/auth/me': return {'role': 'senior', 'profile_id': 42}
                return {'id': 11 if path.endswith('locations') else 12}
            with patch.object(sim.Client, 'request', side_effect=request), patch.object(sim.getpass, 'getpass', return_value=SECRET):
                code, text = self.invoke(ARGS + ['--email', 'test@example.invalid'] + (['--repeat-idempotency-check'] if repeat else []))
            self.assertEqual(code, 0); self.assertIn('位置紀錄成功：11', text); self.assertIn('裝置紀錄成功：12', text)
            posts = calls[2:]; self.assertEqual(len(posts), 4 if repeat else 2)
            for path, body, token in posts:
                self.assertTrue(path.startswith('/seniors/42/')); self.assertEqual(token, SECRET); self.assertNotIn('senior_id', body)
            if repeat:
                self.assertEqual(posts[0], posts[1]); self.assertEqual(posts[2], posts[3])

    def test_non_senior_refused_before_write(self):
        for me in [{'role': 'family', 'profile_id': 42}, {'role': 'senior', 'profile_id': True}, {'role': 'senior', 'profile_id': '42'}]:
            with patch.object(sim.Client, 'request', side_effect=[{'access_token': SECRET}, me]) as req, patch.object(sim.getpass, 'getpass', return_value=SECRET):
                self.assertEqual(self.invoke(ARGS + ['--email', 'test@example.invalid'])[0], 1)
                self.assertEqual(req.call_count, 2)

    def test_idempotency_mismatch(self):
        with patch.object(sim.Client, 'request', side_effect=[{'access_token': SECRET}, {'role': 'senior', 'profile_id': 42}, {'id': 1}, {'id': 2}]), patch.object(sim.getpass, 'getpass', return_value=SECRET):
            code, text = self.invoke(ARGS + ['--email', 'test@example.invalid', '--repeat-idempotency-check'])
            self.assertEqual(code, 1); self.assertIn('冪等檢查失敗', text)

    def test_http_errors_and_no_redirect(self):
        for status in [301, 302, 307, 308, 401, 403, 409, 422, 500]:
            with self.subTest(status=status), patch.object(sim.http.client, 'HTTPConnection') as factory:
                conn = factory.return_value; response = conn.getresponse.return_value
                response.status = status; response.read.return_value = SECRET.encode()
                with self.assertRaises(sim.SafeError) as caught: sim.Client('http://localhost:8000').request('/auth/login', {'password': SECRET})
                self.assertNotIn(SECRET, str(caught.exception)); self.assertIsNone(caught.exception.__context__)
                response.read.assert_not_called(); conn.request.assert_called_once(); conn.close.assert_called_once()
                factory.assert_called_once_with('127.0.0.1', 8000, timeout=10)

    def test_transport_and_non_json_safe_failures(self):
        for failure in [TimeoutError(SECRET), OSError(SECRET), ValueError(SECRET), None]:
            with self.subTest(failure=type(failure)), patch.object(sim.http.client, 'HTTPConnection') as factory, patch.object(sim.getpass, 'getpass', return_value=SECRET):
                conn = factory.return_value
                if failure: conn.request.side_effect = failure
                else:
                    conn.getresponse.return_value.status = 200
                    conn.getresponse.return_value.read.return_value = SECRET.encode()
                self.assertEqual(self.invoke(ARGS + ['--email', 'test@example.invalid'])[0], 1)
                with self.assertRaises(sim.SafeError) as caught: sim.Client('http://localhost').request('/auth/login', {'password': SECRET})
                self.assertIsNone(caught.exception.__context__); self.assertNotIn(SECRET, str(caught.exception))

    def test_success_transport_no_cookie_persistence(self):
        with patch.object(sim.http.client, 'HTTPSConnection') as factory:
            conn = factory.return_value; conn.getresponse.return_value.status = 201
            conn.getresponse.return_value.read.return_value = json.dumps({'id': 7}).encode()
            self.assertEqual(sim.Client('https://[::1]:8443').request('/seniors/42/locations', {'latitude': 0}, SECRET), {'id': 7})
            args, kwargs = conn.request.call_args
            self.assertEqual(args[:2], ('POST', '/api/v1/seniors/42/locations'))
            self.assertEqual(kwargs['headers']['X-VoCare-CSRF'], '1')
            self.assertEqual(kwargs['headers']['Authorization'], 'Bearer ' + SECRET)
            self.assertNotIn('Cookie', kwargs['headers'])

    def test_getpass_failure_is_closed_and_redacted(self):
        with patch.object(sim.getpass, 'getpass', side_effect=sim.getpass.GetPassWarning(SECRET)), patch.object(sim.Client, 'request') as request:
            self.assertEqual(self.invoke(ARGS + ['--email', 'test@example.invalid'])[0], 1)
            request.assert_not_called()


if __name__ == '__main__':
    unittest.main()
