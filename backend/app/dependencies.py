from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select

from app.database import transaction
from app.config import settings
from app.models import AuthSession, FamilyMember, Senior, UserAccount
from app.schemas import AuthUser
from app.security import InvalidTokenError, decode_access_token


bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(bearer_scheme)
    ],
) -> AuthUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="請先登入",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        claims = decode_access_token(credentials.credentials)
    except InvalidTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    # One round trip: the account, its session and its profile row together.
    with transaction() as session:
        row = session.execute(
            select(
                UserAccount.id,
                UserAccount.role,
                UserAccount.is_active,
                UserAccount.email,
                UserAccount.email_verified,
                UserAccount.created_at,
                UserAccount.senior_id,
                UserAccount.family_member_id,
                AuthSession.id.label("session_id"),
                AuthSession.account_id.label("session_account_id"),
                AuthSession.revoked_at,
                AuthSession.is_demo,
                AuthSession.expires_at,
                Senior.id.label("senior_row_id"),
                Senior.name.label("senior_name"),
                FamilyMember.id.label("family_row_id"),
                FamilyMember.name.label("family_name"),
            )
            .select_from(UserAccount)
            .outerjoin(AuthSession, AuthSession.id == claims["session_id"])
            .outerjoin(Senior, Senior.id == UserAccount.senior_id)
            .outerjoin(FamilyMember, FamilyMember.id == UserAccount.family_member_id)
            .where(UserAccount.id == claims["account_id"])
        ).one_or_none()
        auth_session_found = row is not None and row.session_id is not None
        is_senior = row is not None and row.role == "senior"
        expected_profile_id = (
            (row.senior_id if is_senior else row.family_member_id) if row else None
        )
        profile_found = expected_profile_id is not None and (
            row.senior_row_id if is_senior else row.family_row_id
        ) is not None
        if (
            row is None
            or not profile_found
            or not row.is_active
            or row.role != claims["role"]
            or expected_profile_id != claims["profile_id"]
            or not auth_session_found
            or row.session_account_id != row.id
            or row.revoked_at is not None
            or (row.is_demo and not settings.demo_mode)
            or row.expires_at <= datetime.now(timezone.utc)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="帳號不存在、已停用或登入憑證無效",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return AuthUser(
            account_id=row.id,
            name=row.senior_name if is_senior else row.family_name,
            email_verified=row.email_verified,
            is_demo=row.is_demo,
            email=row.email,
            role=row.role,
            profile_id=expected_profile_id,
            is_active=row.is_active,
            created_at=row.created_at,
            session_id=row.session_id,
        )
