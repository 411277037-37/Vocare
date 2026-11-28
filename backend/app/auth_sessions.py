"""Database-backed authentication; no credentials are logged here."""
from datetime import timedelta
from hashlib import sha256
import hmac
from secrets import token_urlsafe

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.database import transaction
from app.models import AuthAttemptBucket, AuthSession, UsedRefreshToken, UserAccount
from app.security import hash_password, verify_password, create_refresh_token, hash_refresh_token

_DUMMY_HASH = hash_password(token_urlsafe(32))
LOGIN_ERROR = "Email 或密碼錯誤"


def _bucket(session, kind, identifier, source, now):
    digest = hmac.new(settings.jwt_secret.encode(), f"{kind}|{identifier}|{source}".encode(), sha256).hexdigest()
    session.execute(insert(AuthAttemptBucket).values(key_hash=digest, window_started_at=now).on_conflict_do_nothing())
    row = session.scalar(select(AuthAttemptBucket).where(AuthAttemptBucket.key_hash == digest).with_for_update())
    if row.window_started_at + timedelta(minutes=settings.auth_window_minutes) <= now:
        row.count = 0
        row.locked_until = None
        row.window_started_at = now
    return row


def limit_requests(service, kind, source, limit):
    from app.services import AuthenticationError, utc_now
    now = utc_now()
    with transaction(service.session_factory) as session:
        row = _bucket(session, kind, "", source, now)
        denied = row.count >= limit
        row.count += 1
    if denied:
        raise AuthenticationError(LOGIN_ERROR)


def authenticate(service, email, password, source):
    from app.services import AuthenticationError, utc_now
    email = service._normalize_email(email)
    now = utc_now()
    result = None
    with transaction(service.session_factory) as session:
        bucket = _bucket(session, "login", email, source, now)
        account = session.scalar(select(UserAccount).where(UserAccount.email == email).with_for_update())
        blocked = bucket.locked_until and bucket.locked_until > now
        blocked = blocked or (account and account.locked_until and account.locked_until > now)
        valid = verify_password(password, account.password_hash if account else _DUMMY_HASH)
        if not blocked and account and account.is_active and (account.email_verified or not account.email_verification_required or (settings.demo_mode and email.endswith("@vocare.demo"))) and valid and (not email.endswith("@vocare.demo") or settings.demo_mode):
            bucket.count = 0
            bucket.locked_until = None
            account.failed_login_count = 0
            account.login_failure_window_started_at = None
            account.locked_until = None
            account.last_login_at = now
            result = service._account_dict(account, session)
        elif not blocked:
            bucket.count += 1
            if account:
                if account.login_failure_window_started_at is None or account.login_failure_window_started_at + timedelta(minutes=settings.auth_window_minutes) <= now:
                    account.failed_login_count = 0
                    account.login_failure_window_started_at = now
                account.failed_login_count += 1
            if bucket.count >= settings.login_failure_limit:
                bucket.locked_until = now + timedelta(minutes=settings.auth_window_minutes)
            if account and account.failed_login_count >= settings.login_failure_limit:
                account.locked_until = now + timedelta(minutes=settings.auth_window_minutes)
    # Raise only after commit: failed attempts and revocations must persist.
    if result is None:
        raise AuthenticationError(LOGIN_ERROR)
    return result


def refresh(service, raw):
    from app.services import AuthenticationError, utc_now
    digest = hash_refresh_token(raw)
    now = utc_now()
    result = None
    with transaction(service.session_factory) as session:
        sid = session.scalar(select(AuthSession.id).where(AuthSession.refresh_token_hash == digest))
        if sid is None:
            sid = session.scalar(select(UsedRefreshToken.session_id).where(UsedRefreshToken.token_hash == digest))
        row = session.scalar(select(AuthSession).where(AuthSession.id == sid).with_for_update()) if sid else None
        if row:
            account = session.get(UserAccount, row.account_id)
            # Read after the row lock, so a rotation that committed while this request waited is seen.
            used_at = (session.scalar(select(UsedRefreshToken.used_at).where(UsedRefreshToken.token_hash == digest))
                       if row.refresh_token_hash != digest else None)
            # A token replaced only seconds ago is a race, not theft: on 2026-11-23 two tabs refreshed 75 ms apart and
            # a request 1.7 s later still carried an earlier cookie, which revoked the session and logged the person out.
            # It gets a fresh token instead; later reuse still revokes the whole session.
            in_grace = used_at is not None and now - used_at <= timedelta(seconds=settings.refresh_reuse_grace_seconds)
            if (row.refresh_token_hash != digest and not in_grace) or not account.is_active or (row.is_demo and not settings.demo_mode):
                row.revoked_at = now
            elif row.revoked_at is None and row.expires_at > now:
                replacement = create_refresh_token()
                # The token being replaced is the session's current one (in the grace window not the one presented,
                # which is already in the ledger).
                session.add(UsedRefreshToken(token_hash=row.refresh_token_hash, session_id=row.id, used_at=now))
                row.refresh_token_hash = hash_refresh_token(replacement)
                row.last_used_at = now
                result = {"account": service._account_dict(account, session), "session_id": row.id, "refresh_token": replacement, "refresh_expires_in": max(0, int((row.expires_at - now).total_seconds()))}
    if result is None:
        raise AuthenticationError("登入已失效，請重新登入")
    return result
