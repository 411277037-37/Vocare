from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe
from typing import Any, TypeVar
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import Date, cast, delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.database import SessionLocal, transaction
from app.models import (
    Alert,
    AuthSession,
    Base,
    CheckIn,
    DataAccessLog,
    FamilyInvitation,
    FamilyMember,
    LifeStatus,
    Medication,
    MedicationRecord,
    Message,
    PasswordResetToken,
    Reminder,
    Senior,
    SeniorFamilyLink,
    SeniorSettings,
    UserAccount,
    model_dict,
)
from app.schemas import AuthUser
from app.security import (
    create_password_reset_token,
    create_refresh_token,
    hash_password,
    hash_password_reset_token,
    hash_refresh_token,
    verify_password,
)


class NotFoundError(Exception):
    pass


class ConflictError(Exception):
    pass


class AuthenticationError(Exception):
    pass


class AuthorizationError(Exception):
    pass


ModelT = TypeVar("ModelT", bound=Base)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class VoCareService:
    def __init__(
        self, session_factory: sessionmaker[Session] | None = None
    ) -> None:
        self.session_factory = session_factory or SessionLocal

    @staticmethod
    def _require(
        session: Session, model: type[ModelT], item_id: int
    ) -> ModelT:
        item = session.get(model, item_id)
        if item is None:
            labels = {
                Senior: "長者",
                FamilyMember: "家屬",
                Medication: "藥物",
                MedicationRecord: "服藥紀錄",
                Reminder: "提醒",
                LifeStatus: "生活回報",
                CheckIn: "平安回報",
                Alert: "警報",
                Message: "留言",
                FamilyInvitation: "家屬邀請",
                PasswordResetToken: "密碼重設",
                UserAccount: "帳號",
            }
            raise NotFoundError(f"找不到指定的{labels[model]}資料")
        return item

    @staticmethod
    def _require_link(
        session: Session, senior_id: int, family_member_id: int
    ) -> SeniorFamilyLink:
        link = session.get(SeniorFamilyLink, (senior_id, family_member_id))
        if link is None:
            raise ConflictError("這位家屬尚未與此長者綁定")
        return link

    @staticmethod
    def _account_dict(account: UserAccount) -> dict[str, Any]:
        profile_id = (
            account.senior_id if account.role == "senior" else account.family_member_id
        )
        return {
            "account_id": account.id,
            "email": account.email,
            "role": account.role,
            "profile_id": profile_id,
            "is_active": account.is_active,
            "created_at": account.created_at,
        }

    @staticmethod
    def _normalize_email(email: str) -> str:
        return email.strip().lower()

    def register_senior(self, payload: dict[str, Any]) -> dict[str, Any]:
        values = dict(payload)
        email = self._normalize_email(str(values.pop("email")))
        password = values.pop("password")
        with transaction(self.session_factory) as session:
            if session.scalar(select(UserAccount.id).where(UserAccount.email == email)):
                raise ConflictError("這個 Email 已經註冊")
            senior = Senior(**values)
            session.add(senior)
            session.flush()
            account = UserAccount(
                email=email,
                password_hash=hash_password(password),
                role="senior",
                senior_id=senior.id,
                is_active=True,
            )
            session.add(account)
            session.add(
                SeniorSettings(
                    senior_id=senior.id,
                    interface_language=senior.preferred_language,
                    timezone=settings.app_timezone,
                )
            )
            try:
                session.flush()
            except IntegrityError as exc:
                raise ConflictError("這個 Email 已經註冊") from exc
            return self._account_dict(account)

    def register_family(self, payload: dict[str, Any]) -> dict[str, Any]:
        values = dict(payload)
        email = self._normalize_email(str(values.pop("email")))
        password = values.pop("password")
        values["email"] = email
        with transaction(self.session_factory) as session:
            if session.scalar(select(UserAccount.id).where(UserAccount.email == email)):
                raise ConflictError("這個 Email 已經註冊")
            family = FamilyMember(**values)
            session.add(family)
            session.flush()
            account = UserAccount(
                email=email,
                password_hash=hash_password(password),
                role="family",
                family_member_id=family.id,
                is_active=True,
            )
            session.add(account)
            try:
                session.flush()
            except IntegrityError as exc:
                raise ConflictError("這個 Email 已經註冊") from exc
            return self._account_dict(account)

    def authenticate(self, email: str, password: str) -> dict[str, Any]:
        normalized_email = self._normalize_email(email)
        with transaction(self.session_factory) as session:
            account = session.scalar(
                select(UserAccount).where(UserAccount.email == normalized_email)
            )
            if (
                account is None
                or not account.is_active
                or not verify_password(password, account.password_hash)
            ):
                raise AuthenticationError("Email 或密碼錯誤")
            account.last_login_at = utc_now()
            session.flush()
            return self._account_dict(account)

    def create_auth_session(self, account_id: int) -> dict[str, Any]:
        raw_refresh_token = create_refresh_token()
        now = utc_now()
        expires_at = now + timedelta(days=settings.refresh_token_expire_days)
        auth_session = AuthSession(
            id=str(uuid4()),
            account_id=account_id,
            refresh_token_hash=hash_refresh_token(raw_refresh_token),
            expires_at=expires_at,
        )
        with transaction(self.session_factory) as session:
            account = self._require(session, UserAccount, account_id)
            if not account.is_active:
                raise AuthenticationError("帳號已停用")
            session.add(auth_session)
            session.flush()
            return {
                "session_id": auth_session.id,
                "refresh_token": raw_refresh_token,
                "refresh_expires_in": settings.refresh_token_expire_days * 86400,
            }

    def refresh_auth_session(self, refresh_token: str) -> dict[str, Any]:
        token_hash = hash_refresh_token(refresh_token)
        new_refresh_token = create_refresh_token()
        now = utc_now()
        with transaction(self.session_factory) as session:
            auth_session = session.scalar(
                select(AuthSession)
                .where(AuthSession.refresh_token_hash == token_hash)
                .with_for_update()
            )
            if (
                auth_session is None
                or auth_session.revoked_at is not None
                or auth_session.expires_at <= now
            ):
                raise AuthenticationError("Refresh Token 無效、已過期或已登出")
            account = self._require(session, UserAccount, auth_session.account_id)
            if not account.is_active:
                raise AuthenticationError("帳號已停用")
            auth_session.refresh_token_hash = hash_refresh_token(new_refresh_token)
            auth_session.last_used_at = now
            session.flush()
            return {
                "account": self._account_dict(account),
                "session_id": auth_session.id,
                "refresh_token": new_refresh_token,
                "refresh_expires_in": max(
                    0, int((auth_session.expires_at - now).total_seconds())
                ),
            }

    def revoke_auth_session(self, account_id: int, session_id: str) -> None:
        with transaction(self.session_factory) as session:
            auth_session = session.get(AuthSession, session_id)
            if auth_session is None or auth_session.account_id != account_id:
                raise AuthenticationError("登入工作階段不存在")
            if auth_session.revoked_at is None:
                auth_session.revoked_at = utc_now()
                session.flush()

    def change_password(
        self,
        user: AuthUser,
        current_password: str,
        new_password: str,
    ) -> None:
        with transaction(self.session_factory) as session:
            account = self._require(session, UserAccount, user.account_id)
            if not verify_password(current_password, account.password_hash):
                raise AuthenticationError("目前密碼錯誤")
            if verify_password(new_password, account.password_hash):
                raise ConflictError("新密碼不可與目前密碼相同")
            account.password_hash = hash_password(new_password)
            session.execute(
                AuthSession.__table__.update()
                .where(
                    AuthSession.account_id == account.id,
                    AuthSession.revoked_at.is_(None),
                )
                .values(revoked_at=utc_now())
            )
            session.flush()

    def request_password_reset(self, email: str) -> str | None:
        normalized_email = self._normalize_email(email)
        raw_token = create_password_reset_token()
        now = utc_now()
        with transaction(self.session_factory) as session:
            account = session.scalar(
                select(UserAccount).where(UserAccount.email == normalized_email)
            )
            if account is None or not account.is_active:
                return None
            session.execute(
                PasswordResetToken.__table__.update()
                .where(
                    PasswordResetToken.account_id == account.id,
                    PasswordResetToken.used_at.is_(None),
                )
                .values(used_at=now)
            )
            session.add(
                PasswordResetToken(
                    id=str(uuid4()),
                    account_id=account.id,
                    token_hash=hash_password_reset_token(raw_token),
                    expires_at=now
                    + timedelta(minutes=settings.password_reset_token_expire_minutes),
                )
            )
            session.flush()
        return raw_token

    def reset_password(self, reset_token: str, new_password: str) -> None:
        token_hash = hash_password_reset_token(reset_token.strip())
        now = utc_now()
        with transaction(self.session_factory) as session:
            token_record = session.scalar(
                select(PasswordResetToken)
                .where(PasswordResetToken.token_hash == token_hash)
                .with_for_update()
            )
            if (
                token_record is None
                or token_record.used_at is not None
                or token_record.expires_at <= now
            ):
                raise AuthenticationError("密碼重設連結無效、已過期或已使用")
            account = self._require(session, UserAccount, token_record.account_id)
            if not account.is_active:
                raise AuthenticationError("帳號已停用")
            if verify_password(new_password, account.password_hash):
                raise ConflictError("新密碼不可與目前密碼相同")
            account.password_hash = hash_password(new_password)
            token_record.used_at = now
            session.execute(
                PasswordResetToken.__table__.update()
                .where(
                    PasswordResetToken.account_id == account.id,
                    PasswordResetToken.used_at.is_(None),
                )
                .values(used_at=now)
            )
            session.execute(
                AuthSession.__table__.update()
                .where(
                    AuthSession.account_id == account.id,
                    AuthSession.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            session.flush()

    def authorize_senior_access(
        self,
        user: AuthUser,
        senior_id: int,
        permission: str | None = None,
    ) -> None:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            if user.role == "senior":
                if user.profile_id != senior_id:
                    raise AuthorizationError("無權查看或操作其他長者資料")
                return
            link = session.get(SeniorFamilyLink, (senior_id, user.profile_id))
            if link is None:
                raise AuthorizationError("這個帳號未與該長者綁定")
            if permission == "health" and not link.can_view_health:
                raise AuthorizationError("這個帳號沒有查看健康資料的權限")
            if permission == "alerts" and not link.can_receive_alerts:
                raise AuthorizationError("這個帳號沒有接收警報的權限")

    def authorize_family_link(self, user: AuthUser, senior_id: int) -> None:
        if user.role != "senior" or user.profile_id != senior_id:
            raise AuthorizationError("只有長者本人可以新增家屬綁定")

    def authorize_medication(self, user: AuthUser, medication_id: int) -> None:
        with transaction(self.session_factory) as session:
            medication = self._require(session, Medication, medication_id)
            senior_id = medication.senior_id
        self.authorize_senior_access(user, senior_id, "health")

    def authorize_medication_record(self, user: AuthUser, record_id: int) -> None:
        with transaction(self.session_factory) as session:
            record = self._require(session, MedicationRecord, record_id)
            senior_id = record.senior_id
        self.authorize_senior_access(user, senior_id, "health")

    def authorize_reminder(self, user: AuthUser, reminder_id: int) -> None:
        with transaction(self.session_factory) as session:
            reminder = self._require(session, Reminder, reminder_id)
            senior_id = reminder.senior_id
        self.authorize_senior_access(user, senior_id, "health")

    def authorize_alert_update(
        self, user: AuthUser, alert_id: int, family_member_id: int
    ) -> None:
        if user.role != "family" or user.profile_id != family_member_id:
            raise AuthorizationError("只能以自己的家屬身分處理警報")
        with transaction(self.session_factory) as session:
            alert = self._require(session, Alert, alert_id)
            senior_id = alert.senior_id
        self.authorize_senior_access(user, senior_id, "alerts")

    def authorize_message_participant(
        self, user: AuthUser, senior_id: int, family_member_id: int
    ) -> None:
        if user.role == "senior" and user.profile_id != senior_id:
            raise AuthorizationError("只能以自己的長者身分收發留言")
        if user.role == "family" and user.profile_id != family_member_id:
            raise AuthorizationError("只能以自己的家屬身分收發留言")
        self.authorize_senior_access(user, senior_id)

    def list_accessible_seniors(self, user: AuthUser) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            if user.role == "senior":
                senior = self._require(session, Senior, user.profile_id)
                return [model_dict(senior)]
            rows = session.scalars(
                select(Senior)
                .join(SeniorFamilyLink, SeniorFamilyLink.senior_id == Senior.id)
                .where(SeniorFamilyLink.family_member_id == user.profile_id)
                .order_by(Senior.id)
            ).all()
            return [model_dict(row) for row in rows]

    def create_senior(self, payload: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            senior = Senior(**payload)
            session.add(senior)
            session.flush()
            return model_dict(senior)

    def list_seniors(self) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            rows = session.scalars(select(Senior).order_by(Senior.id)).all()
            return [model_dict(row) for row in rows]

    def get_senior(self, senior_id: int) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            return model_dict(self._require(session, Senior, senior_id))

    def update_senior_profile(
        self, user: AuthUser, senior_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if user.role != "senior" or user.profile_id != senior_id:
            raise AuthorizationError("只有長者本人可以修改自己的個人資料")
        with transaction(self.session_factory) as session:
            senior = self._require(session, Senior, senior_id)
            for field, value in payload.items():
                setattr(senior, field, value)
            if "preferred_language" in payload:
                senior_settings = session.get(SeniorSettings, senior_id)
                if senior_settings is not None:
                    senior_settings.interface_language = payload[
                        "preferred_language"
                    ]
                    senior_settings.updated_at = utc_now()
            session.flush()
            return model_dict(senior)

    def create_family_member(self, payload: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            family = FamilyMember(**payload)
            session.add(family)
            session.flush()
            return model_dict(family)

    def update_family_profile(
        self, user: AuthUser, family_member_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if user.role != "family" or user.profile_id != family_member_id:
            raise AuthorizationError("只有家屬本人可以修改自己的個人資料")
        with transaction(self.session_factory) as session:
            family = self._require(session, FamilyMember, family_member_id)
            for field, value in payload.items():
                setattr(family, field, value)
            session.flush()
            return model_dict(family)

    def list_family_members(
        self, senior_id: int | None = None
    ) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            statement = select(FamilyMember)
            if senior_id is not None:
                self._require(session, Senior, senior_id)
                statement = statement.join(
                    SeniorFamilyLink,
                    SeniorFamilyLink.family_member_id == FamilyMember.id,
                ).where(SeniorFamilyLink.senior_id == senior_id)
            rows = session.scalars(statement.order_by(FamilyMember.id)).all()
            return [model_dict(row) for row in rows]

    def link_family(self, payload: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, payload["senior_id"])
            self._require(session, FamilyMember, payload["family_member_id"])
            if session.get(
                SeniorFamilyLink,
                (payload["senior_id"], payload["family_member_id"]),
            ) is not None:
                raise ConflictError("這位家屬已經與此長者綁定")
            link = SeniorFamilyLink(**payload)
            session.add(link)
            try:
                session.flush()
            except IntegrityError as exc:
                raise ConflictError("這位家屬已經與此長者綁定") from exc
            return model_dict(link)

    def update_family_link(
        self,
        senior_id: int,
        family_member_id: int,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            link = self._require_link(session, senior_id, family_member_id)
            for field, value in payload.items():
                setattr(link, field, value)
            session.flush()
            return model_dict(link)

    def delete_family_link(self, senior_id: int, family_member_id: int) -> None:
        with transaction(self.session_factory) as session:
            link = self._require_link(session, senior_id, family_member_id)
            session.delete(link)
            session.flush()

    def create_family_invitation(
        self, senior_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        invitation_code = token_urlsafe(9)
        now = utc_now()
        invitation = FamilyInvitation(
            senior_id=senior_id,
            code_hash=sha256(invitation_code.encode("utf-8")).hexdigest(),
            can_view_health=payload["can_view_health"],
            can_receive_alerts=payload["can_receive_alerts"],
            expires_at=now + timedelta(hours=payload["expires_in_hours"]),
        )
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            session.add(invitation)
            session.flush()
            result = model_dict(invitation)
            result.pop("code_hash")
            result["invitation_code"] = invitation_code
            return result

    def list_family_invitations(self, senior_id: int) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            rows = session.scalars(
                select(FamilyInvitation)
                .where(FamilyInvitation.senior_id == senior_id)
                .order_by(FamilyInvitation.created_at.desc())
            ).all()
            results = []
            for row in rows:
                item = model_dict(row)
                item.pop("code_hash")
                results.append(item)
            return results

    def revoke_family_invitation(self, senior_id: int, invitation_id: int) -> None:
        with transaction(self.session_factory) as session:
            invitation = self._require(session, FamilyInvitation, invitation_id)
            if invitation.senior_id != senior_id:
                raise AuthorizationError("無權撤銷其他長者的邀請")
            if invitation.revoked_at is None:
                invitation.revoked_at = utc_now()
                session.flush()

    def redeem_family_invitation(
        self, user: AuthUser, invitation_code: str
    ) -> dict[str, Any]:
        if user.role != "family":
            raise AuthorizationError("只有家屬帳號可以使用邀請碼")
        code_hash = sha256(invitation_code.strip().encode("utf-8")).hexdigest()
        now = utc_now()
        with transaction(self.session_factory) as session:
            invitation = session.scalar(
                select(FamilyInvitation)
                .where(FamilyInvitation.code_hash == code_hash)
                .with_for_update()
            )
            if invitation is None:
                raise NotFoundError("找不到此家屬邀請碼")
            if invitation.revoked_at is not None:
                raise ConflictError("此家屬邀請碼已撤銷")
            if invitation.expires_at <= now:
                raise ConflictError("此家屬邀請碼已過期")
            if invitation.use_count >= 1:
                raise ConflictError("此家屬邀請碼已使用")
            if session.get(
                SeniorFamilyLink, (invitation.senior_id, user.profile_id)
            ) is not None:
                raise ConflictError("這位家屬已經與此長者綁定")
            link = SeniorFamilyLink(
                senior_id=invitation.senior_id,
                family_member_id=user.profile_id,
                can_view_health=invitation.can_view_health,
                can_receive_alerts=invitation.can_receive_alerts,
            )
            invitation.use_count += 1
            session.add(link)
            session.flush()
            return model_dict(link)

    def get_senior_settings(self, senior_id: int) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            senior = self._require(session, Senior, senior_id)
            senior_settings = session.get(SeniorSettings, senior_id)
            if senior_settings is None:
                senior_settings = SeniorSettings(
                    senior_id=senior_id,
                    interface_language=senior.preferred_language,
                    timezone=settings.app_timezone,
                )
                session.add(senior_settings)
                session.flush()
            return model_dict(senior_settings)

    def update_senior_settings(
        self, senior_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            senior = self._require(session, Senior, senior_id)
            senior_settings = session.get(SeniorSettings, senior_id)
            if senior_settings is None:
                senior_settings = SeniorSettings(
                    senior_id=senior_id,
                    interface_language=senior.preferred_language,
                    timezone=settings.app_timezone,
                )
                session.add(senior_settings)
            for field, value in payload.items():
                setattr(senior_settings, field, value)
            if "interface_language" in payload:
                senior.preferred_language = payload["interface_language"]
            senior_settings.updated_at = utc_now()
            session.flush()
            return model_dict(senior_settings)

    def record_data_access(
        self, user: AuthUser, senior_id: int, resource_type: str
    ) -> None:
        if user.role != "family":
            return
        with transaction(self.session_factory) as session:
            session.add(
                DataAccessLog(
                    senior_id=senior_id,
                    actor_account_id=user.account_id,
                    actor_role=user.role,
                    resource_type=resource_type,
                    accessed_at=utc_now(),
                )
            )
            session.flush()

    def list_data_access_logs(
        self, senior_id: int, limit: int = 100
    ) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            rows = session.execute(
                select(DataAccessLog, FamilyMember.name)
                .join(UserAccount, UserAccount.id == DataAccessLog.actor_account_id)
                .outerjoin(
                    FamilyMember,
                    FamilyMember.id == UserAccount.family_member_id,
                )
                .where(DataAccessLog.senior_id == senior_id)
                .order_by(DataAccessLog.accessed_at.desc())
                .limit(limit)
            ).all()
            results = []
            for access_log, family_name in rows:
                item = model_dict(access_log)
                item["actor_name"] = family_name or "長者本人"
                results.append(item)
            return results

    def create_medication(self, payload: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, payload["senior_id"])
            medication = Medication(**payload, active=True)
            session.add(medication)
            session.flush()
            return model_dict(medication)

    def list_medications(
        self, senior_id: int, active_only: bool = True
    ) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            statement = select(Medication).where(Medication.senior_id == senior_id)
            if active_only:
                statement = statement.where(Medication.active.is_(True))
            rows = session.scalars(statement.order_by(Medication.id)).all()
            return [model_dict(row) for row in rows]

    def update_medication(
        self, medication_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            medication = self._require(session, Medication, medication_id)
            schedule_changed = "reminder_times" in payload or payload.get("active") is False
            if schedule_changed:
                session.execute(
                    delete(MedicationRecord).where(
                        MedicationRecord.medication_id == medication_id,
                        MedicationRecord.status.in_(("pending", "snoozed")),
                    )
                )
            for field, value in payload.items():
                setattr(medication, field, value)
            session.flush()
            return model_dict(medication)

    def record_medication(self, payload: dict[str, Any]) -> dict[str, Any]:
        values = dict(payload)
        with transaction(self.session_factory) as session:
            medication = self._require(
                session, Medication, payload["medication_id"]
            )
            existing = session.scalar(
                select(MedicationRecord).where(
                    MedicationRecord.medication_id == payload["medication_id"],
                    MedicationRecord.scheduled_at == payload["scheduled_at"],
                )
            )
            if values["status"] == "taken" and not values.get("taken_at"):
                values["taken_at"] = utc_now()
            if values["status"] != "taken":
                values["taken_at"] = None
            if existing is not None:
                if existing.status not in {"pending", "snoozed"}:
                    raise ConflictError("這個服藥時段已經回報過了")
                existing.status = values["status"]
                existing.taken_at = values.get("taken_at")
                existing.snoozed_until = None
                existing.note = values.get("note")
                session.flush()
                return model_dict(existing)
            record = MedicationRecord(
                **values,
                senior_id=medication.senior_id,
                snoozed_until=None,
            )
            session.add(record)
            try:
                session.flush()
            except IntegrityError as exc:
                raise ConflictError("這個服藥時段已經回報過了") from exc
            return model_dict(record)

    def materialize_medication_schedule(
        self, senior_id: int, target_date: date
    ) -> list[dict[str, Any]]:
        local_timezone = ZoneInfo(settings.app_timezone)
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            medications = session.scalars(
                select(Medication).where(
                    Medication.senior_id == senior_id,
                    Medication.active.is_(True),
                )
            ).all()
            for medication in medications:
                for reminder_time in medication.reminder_times:
                    local_time = time.fromisoformat(reminder_time)
                    scheduled_at = datetime.combine(
                        target_date, local_time, tzinfo=local_timezone
                    ).astimezone(timezone.utc)
                    session.execute(
                        pg_insert(MedicationRecord)
                        .values(
                            medication_id=medication.id,
                            senior_id=senior_id,
                            scheduled_at=scheduled_at,
                            status="pending",
                        )
                        .on_conflict_do_nothing(
                            index_elements=["medication_id", "scheduled_at"]
                        )
                    )
            local_scheduled_date = cast(
                func.timezone(settings.app_timezone, MedicationRecord.scheduled_at),
                Date,
            )
            rows = session.scalars(
                select(MedicationRecord)
                .where(
                    MedicationRecord.senior_id == senior_id,
                    local_scheduled_date == target_date,
                )
                .order_by(MedicationRecord.scheduled_at)
            ).all()
            return [model_dict(row) for row in rows]

    def update_medication_record(
        self, record_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        now = utc_now()
        with transaction(self.session_factory) as session:
            record = self._require(session, MedicationRecord, record_id)
            requested_status = payload["status"]
            if record.status in {"taken", "skipped"}:
                raise ConflictError("已完成的服藥紀錄不能再次變更")
            if record.status == "missed" and requested_status != "taken":
                raise ConflictError("漏服紀錄只能改為補服")

            if requested_status == "snoozed":
                record.status = "snoozed"
                record.snoozed_until = now + timedelta(
                    minutes=payload["snooze_minutes"]
                )
                record.taken_at = None
            elif requested_status == "taken":
                record.status = "taken"
                record.taken_at = now
                record.snoozed_until = None
                if record.missed_alert_id is not None:
                    alert = session.get(Alert, record.missed_alert_id)
                    if alert is not None and alert.status != "resolved":
                        alert.status = "resolved"
                        alert.handled_at = now
            else:
                record.status = "skipped"
                record.taken_at = None
                record.snoozed_until = None
            if payload.get("note") is not None:
                record.note = payload["note"]
            session.flush()
            return model_dict(record)

    def list_medication_records(
        self,
        senior_id: int,
        target_date: date | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            statement = select(MedicationRecord).where(
                MedicationRecord.senior_id == senior_id
            )
            if target_date is not None:
                local_scheduled_date = cast(
                    func.timezone(
                        settings.app_timezone, MedicationRecord.scheduled_at
                    ),
                    Date,
                )
                statement = statement.where(local_scheduled_date == target_date)
            rows = session.scalars(
                statement.order_by(MedicationRecord.scheduled_at.desc()).limit(limit)
            ).all()
            return [model_dict(row) for row in rows]

    def create_reminder(self, payload: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, payload["senior_id"])
            reminder = Reminder(**payload, status="pending")
            session.add(reminder)
            session.flush()
            return model_dict(reminder)

    def list_reminders(
        self,
        senior_id: int,
        target_date: date | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            statement = select(Reminder).where(Reminder.senior_id == senior_id)
            if target_date is not None:
                local_reminder_date = cast(
                    func.timezone(settings.app_timezone, Reminder.scheduled_at), Date
                )
                statement = statement.where(local_reminder_date == target_date)
            if status is not None:
                statement = statement.where(Reminder.status == status)
            rows = session.scalars(
                statement.order_by(Reminder.scheduled_at).limit(limit)
            ).all()
            return [model_dict(row) for row in rows]

    def update_reminder(
        self, reminder_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        now = utc_now()
        with transaction(self.session_factory) as session:
            reminder = self._require(session, Reminder, reminder_id)
            requested_status = payload["status"]
            if reminder.status in {"completed", "cancelled"}:
                raise ConflictError("已完成或已取消的提醒不能再次變更")
            if reminder.status == "missed" and requested_status != "completed":
                raise ConflictError("已逾時的提醒只能補登為完成")
            if requested_status == "snoozed":
                reminder.status = "snoozed"
                reminder.snoozed_until = now + timedelta(
                    minutes=payload["snooze_minutes"]
                )
                reminder.completed_at = None
            elif requested_status == "completed":
                reminder.status = "completed"
                reminder.completed_at = now
                reminder.snoozed_until = None
            else:
                reminder.status = "cancelled"
                reminder.completed_at = None
                reminder.snoozed_until = None
            session.flush()
            return model_dict(reminder)

    def create_life_status(self, payload: dict[str, Any]) -> dict[str, Any]:
        values = dict(payload)
        values["recorded_at"] = values.get("recorded_at") or utc_now()
        with transaction(self.session_factory) as session:
            self._require(session, Senior, values["senior_id"])
            life_status = LifeStatus(**values)
            session.add(life_status)
            session.flush()
            result = model_dict(life_status)
            if result["sleep_hours"] is not None:
                result["sleep_hours"] = float(result["sleep_hours"])
            return result

    def list_life_statuses(
        self,
        senior_id: int,
        target_date: date | None = None,
        category: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            statement = select(LifeStatus).where(LifeStatus.senior_id == senior_id)
            if target_date is not None:
                local_recorded_date = cast(
                    func.timezone(settings.app_timezone, LifeStatus.recorded_at), Date
                )
                statement = statement.where(local_recorded_date == target_date)
            if category is not None:
                statement = statement.where(LifeStatus.category == category)
            rows = session.scalars(
                statement.order_by(LifeStatus.recorded_at.desc()).limit(limit)
            ).all()
            results = [model_dict(row) for row in rows]
            for result in results:
                if result["sleep_hours"] is not None:
                    result["sleep_hours"] = float(result["sleep_hours"])
            return results

    def process_due_reminders(self, now: datetime | None = None) -> dict[str, int]:
        current_time = now or utc_now()
        local_date = current_time.astimezone(ZoneInfo(settings.app_timezone)).date()
        with transaction(self.session_factory) as session:
            senior_ids = session.scalars(select(Senior.id)).all()
        for senior_id in senior_ids:
            self.materialize_medication_schedule(senior_id, local_date)

        medication_missed = 0
        reminder_missed = 0
        with transaction(self.session_factory) as session:
            medication_records = session.scalars(
                select(MedicationRecord).where(
                    MedicationRecord.status.in_(("pending", "snoozed"))
                ).with_for_update(skip_locked=True)
            ).all()
            for record in medication_records:
                due_at = record.snoozed_until or record.scheduled_at
                deadline = due_at + timedelta(
                    minutes=settings.medication_missed_after_minutes
                )
                if current_time < deadline:
                    continue
                medication = self._require(session, Medication, record.medication_id)
                alert = Alert(
                    senior_id=record.senior_id,
                    alert_type="medication",
                    severity="warning",
                    title="未按時服藥",
                    message=f"{medication.name}（{medication.dosage}）已超過服藥時間。",
                    status="open",
                )
                session.add(alert)
                session.flush()
                record.status = "missed"
                record.missed_alert_id = alert.id
                medication_missed += 1

            reminders = session.scalars(
                select(Reminder)
                .where(Reminder.status.in_(("pending", "snoozed")))
                .with_for_update(skip_locked=True)
            ).all()
            for reminder in reminders:
                due_at = reminder.snoozed_until or reminder.scheduled_at
                if current_time < due_at + timedelta(
                    minutes=reminder.missed_after_minutes
                ):
                    continue
                reminder.status = "missed"
                reminder_missed += 1
            session.flush()
        return {
            "medication_missed": medication_missed,
            "reminder_missed": reminder_missed,
        }

    def create_check_in(self, payload: dict[str, Any]) -> dict[str, Any]:
        values = dict(payload)
        values["checked_at"] = values.get("checked_at") or utc_now()
        with transaction(self.session_factory) as session:
            self._require(session, Senior, payload["senior_id"])
            check_in = CheckIn(**values)
            session.add(check_in)

            if payload["status"] in {"need_help", "no_response"}:
                severity = (
                    "critical" if payload["status"] == "need_help" else "warning"
                )
                title = (
                    "長者需要協助"
                    if payload["status"] == "need_help"
                    else "平安確認未回應"
                )
                session.add(
                    Alert(
                        senior_id=payload["senior_id"],
                        alert_type="check_in",
                        severity=severity,
                        title=title,
                        message=payload.get("note") or title,
                        status="open",
                    )
                )
            session.flush()
            return model_dict(check_in)

    def list_check_ins(
        self,
        senior_id: int,
        target_date: date | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            statement = select(CheckIn).where(CheckIn.senior_id == senior_id)
            if target_date is not None:
                local_check_in_date = cast(
                    func.timezone(settings.app_timezone, CheckIn.checked_at), Date
                )
                statement = statement.where(local_check_in_date == target_date)
            rows = session.scalars(
                statement.order_by(CheckIn.checked_at.desc()).limit(limit)
            ).all()
            return [model_dict(row) for row in rows]

    def create_alert(self, payload: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, payload["senior_id"])
            alert = Alert(**payload, status="open")
            session.add(alert)
            session.flush()
            return model_dict(alert)

    def list_alerts(
        self, senior_id: int, status: str | None = None
    ) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            statement = select(Alert).where(Alert.senior_id == senior_id)
            if status:
                statement = statement.where(Alert.status == status)
            rows = session.scalars(statement.order_by(Alert.created_at.desc())).all()
            return [model_dict(row) for row in rows]

    def update_alert(
        self, alert_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            alert = self._require(session, Alert, alert_id)
            self._require(session, FamilyMember, payload["family_member_id"])
            self._require_link(
                session, alert.senior_id, payload["family_member_id"]
            )
            if alert.status == "resolved" and payload["status"] != "resolved":
                raise ConflictError("已結案的警報不能改回未結案狀態")
            alert.status = payload["status"]
            alert.handled_by_family_member_id = payload["family_member_id"]
            if alert.handled_at is None:
                alert.handled_at = utc_now()
            session.flush()
            return model_dict(alert)

    def create_message(self, payload: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, payload["senior_id"])
            self._require(
                session, FamilyMember, payload["family_member_id"]
            )
            self._require_link(
                session, payload["senior_id"], payload["family_member_id"]
            )
            message = Message(**payload)
            session.add(message)
            session.flush()
            return model_dict(message)

    def list_messages(
        self, senior_id: int, family_member_id: int
    ) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._require_link(session, senior_id, family_member_id)
            rows = session.scalars(
                select(Message)
                .where(
                    Message.senior_id == senior_id,
                    Message.family_member_id == family_member_id,
                )
                .order_by(Message.created_at)
            ).all()
            return [model_dict(row) for row in rows]

    def mark_message_read(
        self, user: AuthUser, message_id: int
    ) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            message = self._require(session, Message, message_id)
            self._require_link(
                session, message.senior_id, message.family_member_id
            )
            if user.role == "senior":
                is_recipient = (
                    user.profile_id == message.senior_id
                    and message.sender_role == "family"
                )
            else:
                is_recipient = (
                    user.profile_id == message.family_member_id
                    and message.sender_role == "senior"
                )
            if not is_recipient:
                raise AuthorizationError("只有這則留言的收件者可以標為已讀")
            if message.read_at is None:
                message.read_at = utc_now()
                session.flush()
            return model_dict(message)

    def daily_summary(
        self, senior_id: int, target_date: date
    ) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            senior = self._require(session, Senior, senior_id)
            local_scheduled_date = cast(
                func.timezone(
                    settings.app_timezone, MedicationRecord.scheduled_at
                ),
                Date,
            )
            medication_rows = session.execute(
                select(MedicationRecord.status, func.count(MedicationRecord.id))
                .where(
                    MedicationRecord.senior_id == senior_id,
                    local_scheduled_date == target_date,
                )
                .group_by(MedicationRecord.status)
            ).all()
            medication_counts = dict(medication_rows)

            local_reminder_date = cast(
                func.timezone(settings.app_timezone, Reminder.scheduled_at), Date
            )
            reminder_rows = session.execute(
                select(Reminder.status, func.count(Reminder.id))
                .where(
                    Reminder.senior_id == senior_id,
                    local_reminder_date == target_date,
                    Reminder.status != "cancelled",
                )
                .group_by(Reminder.status)
            ).all()
            reminder_counts = dict(reminder_rows)

            local_life_date = cast(
                func.timezone(settings.app_timezone, LifeStatus.recorded_at), Date
            )
            hydration_total_ml = session.scalar(
                select(func.coalesce(func.sum(LifeStatus.amount_ml), 0)).where(
                    LifeStatus.senior_id == senior_id,
                    local_life_date == target_date,
                    LifeStatus.category == "hydration",
                )
            )
            meal_rows = session.execute(
                select(LifeStatus.meal_status, func.count(LifeStatus.id))
                .where(
                    LifeStatus.senior_id == senior_id,
                    local_life_date == target_date,
                    LifeStatus.category == "meal",
                )
                .group_by(LifeStatus.meal_status)
            ).all()
            meal_counts = dict(meal_rows)
            latest_sleep = session.scalar(
                select(LifeStatus.sleep_hours)
                .where(
                    LifeStatus.senior_id == senior_id,
                    local_life_date == target_date,
                    LifeStatus.category == "sleep",
                )
                .order_by(LifeStatus.recorded_at.desc())
                .limit(1)
            )
            discomfort_max = session.scalar(
                select(func.max(LifeStatus.discomfort_level)).where(
                    LifeStatus.senior_id == senior_id,
                    local_life_date == target_date,
                    LifeStatus.category == "discomfort",
                )
            )

            local_check_in_date = cast(
                func.timezone(settings.app_timezone, CheckIn.checked_at), Date
            )
            latest_check_in = session.scalar(
                select(CheckIn)
                .where(
                    CheckIn.senior_id == senior_id,
                    local_check_in_date == target_date,
                )
                .order_by(CheckIn.checked_at.desc())
                .limit(1)
            )

            alert_counts = session.execute(
                select(
                    func.count(Alert.id),
                    func.count(Alert.id).filter(Alert.severity == "critical"),
                ).where(Alert.senior_id == senior_id, Alert.status == "open")
            ).one()
            unread_messages = session.scalar(
                select(func.count(Message.id)).where(
                    Message.senior_id == senior_id,
                    Message.sender_role == "family",
                    Message.read_at.is_(None),
                )
            )
            return {
                "senior": model_dict(senior),
                "date": target_date,
                "medication_total": sum(medication_counts.values()),
                "medication_taken": medication_counts.get("taken", 0),
                "medication_missed": medication_counts.get("missed", 0),
                "medication_pending": medication_counts.get("pending", 0),
                "medication_snoozed": medication_counts.get("snoozed", 0),
                "medication_skipped": medication_counts.get("skipped", 0),
                "reminder_total": sum(reminder_counts.values()),
                "reminder_completed": reminder_counts.get("completed", 0),
                "reminder_missed": reminder_counts.get("missed", 0),
                "reminder_pending": reminder_counts.get("pending", 0),
                "reminder_snoozed": reminder_counts.get("snoozed", 0),
                "hydration_total_ml": int(hydration_total_ml or 0),
                "meals_finished": meal_counts.get("finished", 0),
                "meals_partial": meal_counts.get("partial", 0),
                "meals_skipped": meal_counts.get("skipped", 0),
                "sleep_hours": float(latest_sleep) if latest_sleep is not None else None,
                "discomfort_max_level": discomfort_max,
                "latest_check_in": (
                    model_dict(latest_check_in) if latest_check_in else None
                ),
                "open_alerts": alert_counts[0],
                "critical_alerts": alert_counts[1],
                "unread_family_messages": unread_messages or 0,
            }

    def weekly_trend(
        self, senior_id: int, end_date: date | None = None
    ) -> dict[str, Any]:
        trend_end = end_date or utc_now().astimezone(
            ZoneInfo(settings.app_timezone)
        ).date()
        trend_start = trend_end - timedelta(days=6)
        trend_dates = [trend_start + timedelta(days=index) for index in range(7)]

        days: dict[date, dict[str, Any]] = {
            day: {
                "date": day,
                "medication_total": 0,
                "medication_taken": 0,
                "medication_missed": 0,
                "medication_skipped": 0,
                "medication_adherence_rate": None,
                "reminder_total": 0,
                "reminder_completed": 0,
                "reminder_missed": 0,
                "reminder_completion_rate": None,
                "hydration_total_ml": 0,
                "meals_finished": 0,
                "meals_partial": 0,
                "meals_skipped": 0,
                "sleep_hours": None,
                "discomfort_max_level": None,
                "latest_check_in_status": None,
                "alerts_created": 0,
                "critical_alerts_created": 0,
            }
            for day in trend_dates
        }

        with transaction(self.session_factory) as session:
            senior = self._require(session, Senior, senior_id)

            medication_date = cast(
                func.timezone(settings.app_timezone, MedicationRecord.scheduled_at),
                Date,
            ).label("local_date")
            medication_rows = session.execute(
                select(
                    medication_date,
                    MedicationRecord.status,
                    func.count(MedicationRecord.id),
                )
                .where(
                    MedicationRecord.senior_id == senior_id,
                    medication_date.between(trend_start, trend_end),
                )
                .group_by(medication_date, MedicationRecord.status)
            ).all()
            for local_date, medication_status, count in medication_rows:
                day = days[local_date]
                day["medication_total"] += count
                field = {
                    "taken": "medication_taken",
                    "missed": "medication_missed",
                    "skipped": "medication_skipped",
                }.get(medication_status)
                if field is not None:
                    day[field] += count

            reminder_date = cast(
                func.timezone(settings.app_timezone, Reminder.scheduled_at), Date
            ).label("local_date")
            reminder_rows = session.execute(
                select(reminder_date, Reminder.status, func.count(Reminder.id))
                .where(
                    Reminder.senior_id == senior_id,
                    Reminder.status != "cancelled",
                    reminder_date.between(trend_start, trend_end),
                )
                .group_by(reminder_date, Reminder.status)
            ).all()
            for local_date, reminder_status, count in reminder_rows:
                day = days[local_date]
                day["reminder_total"] += count
                if reminder_status == "completed":
                    day["reminder_completed"] += count
                elif reminder_status == "missed":
                    day["reminder_missed"] += count

            life_date = cast(
                func.timezone(settings.app_timezone, LifeStatus.recorded_at), Date
            ).label("local_date")
            life_rows = session.execute(
                select(
                    life_date,
                    LifeStatus.category,
                    LifeStatus.amount_ml,
                    LifeStatus.meal_status,
                    LifeStatus.sleep_hours,
                    LifeStatus.discomfort_level,
                )
                .where(
                    LifeStatus.senior_id == senior_id,
                    life_date.between(trend_start, trend_end),
                )
                .order_by(life_date, LifeStatus.recorded_at)
            ).all()
            for row in life_rows:
                day = days[row.local_date]
                if row.category == "hydration":
                    day["hydration_total_ml"] += int(row.amount_ml or 0)
                elif row.category == "meal" and row.meal_status is not None:
                    day[f"meals_{row.meal_status}"] += 1
                elif row.category == "sleep" and row.sleep_hours is not None:
                    day["sleep_hours"] = float(row.sleep_hours)
                elif (
                    row.category == "discomfort"
                    and row.discomfort_level is not None
                ):
                    current_level = day["discomfort_max_level"]
                    day["discomfort_max_level"] = max(
                        current_level or 0, row.discomfort_level
                    )

            check_in_date = cast(
                func.timezone(settings.app_timezone, CheckIn.checked_at), Date
            ).label("local_date")
            check_in_rows = session.execute(
                select(check_in_date, CheckIn.status)
                .where(
                    CheckIn.senior_id == senior_id,
                    check_in_date.between(trend_start, trend_end),
                )
                .order_by(check_in_date, CheckIn.checked_at)
            ).all()
            for local_date, check_in_status in check_in_rows:
                days[local_date]["latest_check_in_status"] = check_in_status

            alert_date = cast(
                func.timezone(settings.app_timezone, Alert.created_at), Date
            ).label("local_date")
            alert_rows = session.execute(
                select(
                    alert_date,
                    func.count(Alert.id),
                    func.count(Alert.id).filter(Alert.severity == "critical"),
                )
                .where(
                    Alert.senior_id == senior_id,
                    alert_date.between(trend_start, trend_end),
                )
                .group_by(alert_date)
            ).all()
            for local_date, alert_count, critical_count in alert_rows:
                days[local_date]["alerts_created"] = alert_count
                days[local_date]["critical_alerts_created"] = critical_count

            senior_result = model_dict(senior)

        medication_taken = 0
        medication_actionable = 0
        reminder_completed = 0
        reminder_actionable = 0
        hydration_total = 0
        sleep_values: list[float] = []
        check_in_days = 0
        alerts_created = 0
        critical_alerts_created = 0
        for day in days.values():
            medication_denominator = (
                day["medication_taken"]
                + day["medication_missed"]
                + day["medication_skipped"]
            )
            if medication_denominator:
                day["medication_adherence_rate"] = round(
                    day["medication_taken"] / medication_denominator * 100, 1
                )
            reminder_denominator = (
                day["reminder_completed"] + day["reminder_missed"]
            )
            if reminder_denominator:
                day["reminder_completion_rate"] = round(
                    day["reminder_completed"] / reminder_denominator * 100, 1
                )
            medication_taken += day["medication_taken"]
            medication_actionable += medication_denominator
            reminder_completed += day["reminder_completed"]
            reminder_actionable += reminder_denominator
            hydration_total += day["hydration_total_ml"]
            if day["sleep_hours"] is not None:
                sleep_values.append(day["sleep_hours"])
            if day["latest_check_in_status"] is not None:
                check_in_days += 1
            alerts_created += day["alerts_created"]
            critical_alerts_created += day["critical_alerts_created"]

        return {
            "senior": senior_result,
            "start_date": trend_start,
            "end_date": trend_end,
            "days": list(days.values()),
            "medication_adherence_rate": (
                round(medication_taken / medication_actionable * 100, 1)
                if medication_actionable
                else None
            ),
            "reminder_completion_rate": (
                round(reminder_completed / reminder_actionable * 100, 1)
                if reminder_actionable
                else None
            ),
            "average_daily_hydration_ml": round(hydration_total / 7, 1),
            "average_sleep_hours": (
                round(sum(sleep_values) / len(sleep_values), 1)
                if sleep_values
                else None
            ),
            "sleep_reported_days": len(sleep_values),
            "check_in_days": check_in_days,
            "alerts_created": alerts_created,
            "critical_alerts_created": critical_alerts_created,
        }
