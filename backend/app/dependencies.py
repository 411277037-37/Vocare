from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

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

    with transaction() as session:
        account = session.get(UserAccount, claims["account_id"])
        auth_session = session.get(AuthSession, claims["session_id"])
        expected_profile_id = (
            account.senior_id if account and account.role == "senior"
            else account.family_member_id if account else None
        )
        profile = (
            session.get(Senior if account.role == "senior" else FamilyMember, expected_profile_id)
            if account is not None and expected_profile_id is not None
            else None
        )
        if (
            account is None
            or profile is None
            or not account.is_active
            or account.role != claims["role"]
            or expected_profile_id != claims["profile_id"]
            or auth_session is None
            or auth_session.account_id != account.id
            or auth_session.revoked_at is not None
            or (auth_session.is_demo and not settings.demo_mode)
            or auth_session.expires_at <= datetime.now(timezone.utc)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="帳號不存在、已停用或登入憑證無效",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return AuthUser(
            account_id=account.id,
            name=profile.name,
            email_verified=account.email_verified,
            is_demo=auth_session.is_demo,
            email=account.email,
            role=account.role,
            profile_id=expected_profile_id,
            is_active=account.is_active,
            created_at=account.created_at,
            session_id=auth_session.id,
        )
