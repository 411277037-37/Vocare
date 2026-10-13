from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import httpx
from fastapi import FastAPI, Request, Response
from fastapi.testclient import TestClient
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from app import auth_http, main
from app.production import validate_production_settings
from app.config import _secret
from scripts.production_smoke import smoke
from scripts.release_plan import plan
from tests.production_fixtures import production_settings


class ProductionPolicyTest(unittest.TestCase):
    def test_invalid_settings_are_rejected_without_values(self):
        good = production_settings()
        validate_production_settings(good)
        cases = dict(jwt_secret=['', 'secret'*20, 'development-'*8, 'changeme'*8],
            demo_mode=[True], database_url=['', 'postgresql://u:password@localhost/vocare', 'postgresql://u:weak@db.example.com/vocare?sslmode=require', good.database_url.replace('/vocare?', '/vocare_ci_test?'), good.database_url.replace('require', 'disable')],
            migration_database_url=['', 'postgresql://u:password@localhost/vocare', good.migration_database_url.replace('/vocare?', '/vocare_ci_test?'), good.migration_database_url.replace('require', 'disable')],
            allowed_origins=[('*',), ('http://app.example.com',), ()],
            public_frontend_url=['http://app.example.com', ''], public_api_url=['http://api.example.com', ''],
            allowed_hosts=[('*',), ()], forwarded_allow_ips=['*', '0.0.0.0/0', ''],
            refresh_cookie_secure=[False], refresh_cookie_samesite=['unsafe'], refresh_cookie_domain=['.example.com'], refresh_cookie_path=['/'],
            smtp_host=['mailpit', ''], smtp_username=[''], smtp_password=[''], smtp_from=['test@example.com'], smtp_tls=[False],
            metrics_token=['', 'secret'*12], openai_api_key=[''], database_connect_timeout_seconds=[0])
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field), self.assertRaises(RuntimeError) as error:
                    validate_production_settings(replace(good, **{field:value}))
                self.assertNotIn(good.jwt_secret, str(error.exception))
                self.assertNotIn(good.database_url, str(error.exception))
        validate_production_settings(replace(good, app_env='local', jwt_secret=''))
        validate_production_settings(replace(good, metrics_enabled=False, metrics_token=''))


    def test_memory_storage_production_policy(self):
        good = production_settings()
        validate_production_settings(good)
        validate_production_settings(replace(good, memory_storage_backend="disabled"))
        validate_production_settings(replace(good, memory_storage_backend="s3", memory_s3_bucket="private-memories"))
        for candidate in (
            replace(good, memory_storage_backend="local"),
            replace(good, memory_storage_backend="s3", memory_s3_bucket=""),
            replace(good, memory_storage_backend="s3", memory_s3_bucket="private", memory_s3_endpoint_url="http://objects.example.com"),
            replace(good, memory_storage_backend="s3", memory_s3_bucket="private", memory_s3_access_key_id="only-one"),
        ):
            with self.assertRaises(RuntimeError):
                validate_production_settings(candidate)

    def test_missing_production_settings_fail_before_application_import(self):
        result = subprocess.run([sys.executable, '-c', 'import app.config'], env={'PATH':os.defpath, 'APP_ENV':'production'}, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Invalid production configuration', result.stderr)
        self.assertNotIn('vocare_password', result.stderr)

    def test_container_secret_loading_and_conflict(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'fixture'; path.write_text('generated-only-fixture\n')
            with patch.dict(os.environ, {'UNIT_SECRET_FILE':str(path)}, clear=True):
                self.assertEqual(_secret('UNIT_SECRET'), 'generated-only-fixture')
            with patch.dict(os.environ, {'UNIT_SECRET_FILE':str(path), 'UNIT_SECRET':'other'}, clear=True):
                with self.assertRaises(RuntimeError): _secret('UNIT_SECRET')

    def test_cross_site_cookie_clear_and_csrf(self):
        candidate=production_settings()
        with patch.object(auth_http, 'settings', candidate):
            set_response, cleared = Response(), Response()
            auth_http.set_refresh_cookie(set_response, 'ephemeral', 60)
            auth_http.clear_refresh_cookie(cleared)
            for response in (set_response, cleared):
                cookie=response.headers['set-cookie']
                for value in ('HttpOnly', 'Secure', 'SameSite=none', 'Path=/api/v1/auth'):
                    self.assertIn(value,cookie)
                self.assertNotIn('Domain=',cookie)
            for origin, header, permitted in [('https://app.example.com','1',True),('https://evil.invalid','1',False),('https://app.example.com','',False)]:
                request=Request({'type':'http','headers':[(b'origin',origin.encode()),(b'x-vocare-csrf',header.encode())]})
                if permitted: auth_http.csrf_guard(request)
                else:
                    with self.assertRaises(Exception): auth_http.csrf_guard(request)

    def test_cookie_custom_domain_and_path_match_on_logout(self):
        candidate=production_settings(refresh_cookie_domain='api.example.com', refresh_cookie_path='/api/v1')
        validate_production_settings(candidate)
        with patch.object(auth_http,'settings',candidate):
            created,removed=Response(),Response()
            auth_http.set_refresh_cookie(created,'fixture',60)
            auth_http.clear_refresh_cookie(removed)
            for response in (created,removed):
                self.assertIn('Domain=api.example.com',response.headers['set-cookie'])
                self.assertIn('Path=/api/v1',response.headers['set-cookie'])

    def test_real_production_import_disables_docs(self):
        from scripts.verify_production_ci import fixture_environment
        result=subprocess.run([sys.executable,'-c',"from app.main import app; assert not {'/docs','/redoc','/openapi.json'} & {r.path for r in app.routes}"],env=fixture_environment(),capture_output=True)
        self.assertEqual(result.returncode,0,'Production app import failed')

    @unittest.skipUnless(os.getenv('OPERATIONS_TEST_DATABASE_URL'), 'Requires isolated database')
    def test_single_migration_runner_lock_and_success(self):
        import psycopg
        from app.operations_backup import connection_options
        from app import config
        from scripts.migrate_release import migrate
        url=os.environ['OPERATIONS_TEST_DATABASE_URL']
        candidate=replace(config.settings,database_url=url,migration_database_url=url)
        with patch.object(config,'settings',candidate), patch.dict(os.environ,{'DATABASE_URL':url}):
            with psycopg.connect(**connection_options(url),autocommit=True) as lock:
                lock.execute('SELECT pg_advisory_lock(80401003)')
                with self.assertRaises(RuntimeError), patch('scripts.migrate_release.subprocess.run') as command:
                    migrate()
                command.assert_not_called()
            migrate()

    def test_trusted_proxy_changes_only_trusted_peer_and_hosts_reject(self):
        app=FastAPI()
        @app.get('/')
        def info(request: Request): return {'client':request.client.host, 'scheme':request.url.scheme}
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=['api.example.com'])
        trusted=ProxyHeadersMiddleware(app, trusted_hosts=['10.2.0.1'])
        for peer, expected in [('10.2.0.1','203.0.113.8'),('10.2.0.2','10.2.0.2')]:
            with TestClient(trusted, base_url='http://api.example.com', client=(peer,1234)) as client:
                response=client.get('/', headers={'X-Forwarded-For':'203.0.113.8','X-Forwarded-Proto':'https'})
                self.assertEqual(response.json()['client'],expected)
                self.assertEqual(response.json()['scheme'],'https' if peer == '10.2.0.1' else 'http')
                self.assertEqual(client.get('/',headers={'Host':'evil.invalid'}).status_code,400)

    def test_read_only_smoke_against_actual_api_routes(self):
        # Reuse actual endpoints/middleware with production policy; no DB writes.
        candidate=production_settings()
        app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
        for route in main.app.routes:
            if getattr(route,'path','') not in {'/docs','/docs/oauth2-redirect','/redoc','/openapi.json'}:
                app.router.routes.append(route)
        app.add_middleware(CORSMiddleware,allow_origins=list(candidate.allowed_origins),allow_credentials=True,allow_methods=['*'],allow_headers=['*'])
        from app.http_controls import RequestControlsMiddleware, install_exception_handlers
        app.add_middleware(RequestControlsMiddleware)
        install_exception_handlers(app)
        app.add_middleware(TrustedHostMiddleware,allowed_hosts=list(candidate.allowed_hosts))
        with patch.object(main,'settings',candidate), patch.object(main,'check_database'), patch.object(main,'check_schema_revision'), TestClient(app,base_url=candidate.public_api_url) as client:
            def handle(request):
                self.assertIn(request.method, {'GET','OPTIONS'})
                if request.url.host == 'app.example.com': return httpx.Response(200,headers={'content-type':'text/html'},text='<html>fixture</html>')
                response=client.request(request.method,str(request.url),headers=dict(request.headers))
                return httpx.Response(response.status_code,headers=response.headers,content=response.content)
            with httpx.Client(transport=httpx.MockTransport(handle)) as http:
                result=smoke(http,candidate.public_api_url,candidate.public_frontend_url)
            self.assertTrue(all(result.values()),result)
            self.assertEqual(client.get('/health/live',headers={'X-Request-ID':'production-fixture'}).headers['x-request-id'],'production-fixture')

    def test_startup_failure_has_no_traceback_or_values(self):
        script=Path(__file__).resolve().parents[1]/'scripts/check_startup.py'
        result=subprocess.run([sys.executable,str(script)],env={'PATH':os.defpath,'APP_ENV':'production'},capture_output=True,text=True)
        self.assertEqual(result.returncode,1)
        self.assertNotIn('Traceback',result.stderr)
        self.assertNotIn('vocare_password',result.stderr)
        self.assertIn('Startup refused',result.stderr)

    def test_uvicorn_handlers_use_safe_formatter(self):
        import logging
        from app.http_controls import configure_logging
        handler=logging.StreamHandler()
        logger=logging.getLogger('uvicorn')
        logger.addHandler(handler)
        try:
            configure_logging()
            record=logging.LogRecord('uvicorn.error',logging.ERROR,'',1,'private connection credentials',(),None)
            record.exc_info=(ValueError,ValueError('private-password'),None)
            self.assertNotIn('private',handler.format(record))
            self.assertNotIn('Traceback',handler.format(record))
        finally:
            logger.removeHandler(handler)

    def test_sentry_only_sends_allowlisted_operational_event(self):
        from app import observability
        candidate=production_settings(sentry_dsn='https://fixturekey@collector.example.com/123')
        validate_production_settings(candidate)
        with patch.object(observability,'settings',candidate), patch.object(observability.httpx,'post') as post:
            observability.report_error('email','operation-1234')
            payload=post.call_args.kwargs['json']
            self.assertEqual(set(payload), {'event_id','timestamp','platform','level','message','tags'})
            self.assertEqual(set(payload['tags']), {'operation','operation_id'})
            self.assertNotIn(candidate.jwt_secret,json.dumps(payload))

    def test_release_and_rollback_never_execute_database_changes(self):
        image='vocare:'+'a'*40
        self.assertEqual(plan('release',image,'head')['mode'],'plan')
        with self.assertRaises(ValueError): plan('rollback',image,'head','old')
        self.assertEqual(plan('rollback',image,'head','head')['mode'],'plan')
        with self.assertRaises(ValueError): plan('release','vocare:latest','head')
        entry=(Path(__file__).resolve().parents[1]/'docker/entrypoint.sh').read_text()
        self.assertNotIn('alembic upgrade',entry)
        self.assertIn('scripts/check_startup.py',entry)
        startup=(Path(__file__).resolve().parents[1]/'scripts/check_startup.py').read_text()
        self.assertIn('check_schema_revision()',startup)
