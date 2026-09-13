"""One-use account actions reuse the existing hashed reset-token table."""
from datetime import timedelta
from secrets import token_urlsafe
from uuid import uuid4
from sqlalchemy import select, update
from app.config import settings
from app.database import transaction
from app.models import UserAccount, PasswordResetToken, AuthSession
from app.security import hash_password_reset_token, hash_password
from app import mailer

MESSAGE = "若此 Email 符合條件，驗證或重設信已寄出，請查看信箱。"


def issue_token(service, email, purpose, *, send=True):
    from app.services import utc_now
    if send:
        mailer.validate_mail_settings()
    now = utc_now()
    raw = token_urlsafe(48)
    minutes = settings.email_verification_expire_minutes if purpose == "verify_email" else settings.password_reset_token_expire_minutes
    with transaction(service.session_factory) as db:
        account = db.scalar(select(UserAccount).where(UserAccount.email == service._normalize_email(email)).with_for_update())
        if not account or not account.is_active or (purpose == "verify_email" and account.email_verified):
            return None
        db.execute(update(PasswordResetToken).where(PasswordResetToken.account_id == account.id, PasswordResetToken.purpose == purpose, PasswordResetToken.used_at.is_(None)).values(used_at=now))
        db.add(PasswordResetToken(id=str(uuid4()), account_id=account.id, purpose=purpose, token_hash=hash_password_reset_token(raw), expires_at=now + timedelta(minutes=minutes)))
        db.flush()
        if send:
            # Failure rolls back the new token and keeps the previous link valid.
            mailer.send_account_email(account.email, raw, purpose, minutes)
    return raw


def confirm_token(service, raw, purpose, new_password=None):
    from app.services import AuthenticationError, utc_now
    now = utc_now()
    digest = hash_password_reset_token(raw)
    with transaction(service.session_factory) as db:
        aid = db.scalar(select(PasswordResetToken.account_id).where(PasswordResetToken.token_hash == digest, PasswordResetToken.purpose == purpose))
        # Same account-first lock order as issuance; re-read token after the lock.
        account = db.scalar(select(UserAccount).where(UserAccount.id == aid).with_for_update()) if aid else None
        token = db.scalar(select(PasswordResetToken).where(PasswordResetToken.token_hash == digest, PasswordResetToken.purpose == purpose).with_for_update())
        if not account or not account.is_active or not token or token.used_at or token.expires_at <= now:
            raise AuthenticationError("連結無效、已過期或已使用，請重新申請")
        if purpose == "verify_email":
            account.email_verified = True
        else:
            if not isinstance(new_password, str) or not 10 <= len(new_password) <= 128:
                raise AuthenticationError("密碼需 10 至 128 字元")
            account.password_hash = hash_password(new_password)
            account.password_changed_at = now
            account.failed_login_count = 0
            account.locked_until = None
            account.login_failure_window_started_at = None
            db.execute(update(AuthSession).where(AuthSession.account_id == account.id).values(revoked_at=now))
        db.execute(update(PasswordResetToken).where(PasswordResetToken.account_id == account.id, PasswordResetToken.purpose == purpose, PasswordResetToken.used_at.is_(None)).values(used_at=now))
