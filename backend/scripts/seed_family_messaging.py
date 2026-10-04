"""Explicit local Demo chat setup; never imported by application startup."""
from __future__ import annotations

import os
import secrets
import sys
from pathlib import Path

# This utility must not discover a developer's dotenv file.
os.environ["VOCARE_SKIP_DOTENV"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from app.config import settings
from app.database import transaction
from app.models import FamilyMember, Message, SeniorFamilyLink, UserAccount
from app.security import hash_password


def ensure_family_messaging(session_factory=None) -> int:
    if settings.app_env not in {"development", "test"} or not settings.demo_mode:
        raise RuntimeError("Only explicit development/test Demo setup is allowed")
    if make_url(settings.database_url).host not in {"localhost", "127.0.0.1", "::1", "postgres", "db"}:
        raise RuntimeError("Only loopback or local Compose database hosts are allowed")
    with transaction(session_factory) as session:
        session.execute(select(func.pg_advisory_xact_lock(9010, 1)))
        senior = session.scalar(select(UserAccount).where(UserAccount.email == "senior@vocare.demo"))
        if not senior or senior.role != "senior" or not senior.is_active:
            raise RuntimeError("Existing active synthetic Demo senior is required")
        # The existing reserved Demo daughter is reused without changing her profile.
        specs = [
            ("family@vocare.demo", "合成家人小晴", "女兒"),
            ("chat-son-one@vocare.demo", "合成家人明安", "兒子"),
            ("chat-son-two@vocare.demo", "合成家人明和", "兒子"),
        ]
        for email, name, relationship in specs:
            account = session.scalar(select(UserAccount).where(UserAccount.email == email))
            if account:
                member = session.get(FamilyMember, account.family_member_id) if account.role == "family" else None
                if not member or not account.is_active or member.relationship_label != relationship:
                    raise RuntimeError("Reserved Demo identity does not match; no data changed")
            else:
                member = FamilyMember(name=name, relationship_label=relationship, email=email)
                session.add(member); session.flush()
                # Random credentials are never printed or stored outside their hash.
                account = UserAccount(email=email, role="family", family_member_id=member.id,
                                      password_hash=hash_password(secrets.token_urlsafe(32)), is_active=True)
                session.add(account); session.flush()
            link = session.get(SeniorFamilyLink, (senior.senior_id, member.id))
            if link is None:
                link = SeniorFamilyLink(senior_id=senior.senior_id, family_member_id=member.id)
                link.can_use_messages = True
                session.add(link)
            # Existing user choices, including revoked messaging and ranks, remain untouched.
            content = f"合成展示留言：這是{name}的一對一聊天室。"
            exists = session.scalar(select(Message.id).where(
                Message.senior_id == senior.senior_id, Message.family_member_id == member.id,
                Message.sender_role == "family", Message.content == content,
            ).limit(1))
            if exists is None:
                session.add(Message(senior_id=senior.senior_id, family_member_id=member.id,
                                    sender_role="family", content=content))
        return len(specs)


if __name__ == "__main__":
    try:
        count = ensure_family_messaging()
    except Exception:
        print("Synthetic chat setup refused or failed; no credentials or database details shown", file=sys.stderr)
        raise SystemExit(1) from None
    print(f"Synthetic chat setup complete: {count} rooms; existing profiles preserved")
