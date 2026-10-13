"""Generated ephemeral credentials; reserved domains, no external connections."""
from dataclasses import replace
from secrets import token_urlsafe
from app.config import settings


def production_settings(**overrides):
    database_url = 'postgresql+psycopg://release_user:' + token_urlsafe(32) + '@db.example.com/vocare?sslmode=require'
    values = dict(app_env='production', jwt_secret=token_urlsafe(48),
        database_url=database_url, migration_database_url=database_url,
        public_frontend_url='https://app.example.com', public_api_url='https://api.example.com',
        allowed_origins=('https://app.example.com',), allowed_hosts=('api.example.com',),
        forwarded_allow_ips='127.0.0.1', smtp_host='smtp.example.com', smtp_port=587,
        smtp_username='fixture', smtp_password=token_urlsafe(32), smtp_from='delivery@mailer.example.com',
        smtp_tls=True, openai_api_key=token_urlsafe(32), metrics_enabled=True, metrics_token=token_urlsafe(48),
        refresh_cookie_secure=True, refresh_cookie_samesite='none', hsts_enabled=True,
        demo_mode=False, password_reset_expose_token=False, api_docs_enabled=False,
        memory_storage_backend='disabled', memory_s3_bucket='', memory_s3_endpoint_url='',
        memory_s3_access_key_id='', memory_s3_secret_access_key='')
    values.update(overrides)
    return replace(settings, **values)
