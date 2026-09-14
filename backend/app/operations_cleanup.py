"""Explicit maintenance command: never delete care, messages, or audit rows."""
from datetime import datetime, timedelta, timezone
import logging
from sqlalchemy import delete, select, func, or_, text
from app.database import transaction
from app.models import PasswordResetToken, AuthSession, AuthAttemptBucket, UsedRefreshToken
from app.operations_backup import OperationsError
from app.observability import instrument

CLEANUP_LOCK = 80401002


@instrument("cleanup")
def cleanup_security_data(session_factory, *, retention_days=30, dry_run=True, now=None):
    if retention_days < 1: raise OperationsError("Retention days must be positive")
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(days=retention_days)
    counts = {}
    with transaction(session_factory) as db:
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": CLEANUP_LOCK}):
            raise OperationsError("Another cleanup is running")
        sessions = select(AuthSession.id).where(AuthSession.revoked_at < cutoff, AuthSession.expires_at < cutoff)
        targets = [
            ("account_action_tokens", PasswordResetToken, (PasswordResetToken.expires_at < cutoff, PasswordResetToken.used_at < cutoff)),
            ("used_refresh_hashes", UsedRefreshToken, (UsedRefreshToken.session_id.in_(sessions),)),
            ("revoked_sessions", AuthSession, (AuthSession.id.in_(sessions),)),
            ("rate_limit_buckets", AuthAttemptBucket, (AuthAttemptBucket.window_started_at < cutoff, or_(AuthAttemptBucket.locked_until.is_(None), AuthAttemptBucket.locked_until < cutoff))),
        ]
        for name, model, conditions in targets:
            counts[name] = db.scalar(select(func.count()).select_from(model).where(*conditions))
            if not dry_run: db.execute(delete(model).where(*conditions))
    logging.getLogger("vocare.operations").info("cleanup_counts", extra={"counts": counts})
    return counts
