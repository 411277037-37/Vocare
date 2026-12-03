from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from secrets import token_urlsafe
from typing import Any, TypeVar
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import Date, cast, delete, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings
from app.conversation_analysis import analyze
from app import pickup_reminders
from app.database import SessionLocal, transaction
from app.models import (
    Alert,
    AuthSession,
    Base,
    CheckIn,
    ConversationProfile,
    DataAccessLog,
    FamilyInvitation,
    FamilyMember,
    LifeStatus,
    DailySelfReport,
    LocationRecord,
    DeviceStatusRecord,
    Medication,
    MedicationRecord,
    MemoryMoment,
    Message,
    MessageDataConsent,
    PasswordResetToken,
    PersonaAgentState,
    Reminder,
    ReminderNotification,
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
    FAMILY_PERMISSION_FIELDS = {
        "health": "can_view_health",
        "schedule": "can_view_schedule",
        "life_status": "can_view_life_status",
        "safety": "can_view_safety_status",
        "daily_summary": "can_view_daily_summary",
        "alerts": "can_receive_alerts",
        "messages": "can_use_messages",
        "device": "can_view_device",
        "location": "can_view_location",
        "device_health": "can_view_device_health",
    }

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
                MemoryMoment: "回憶",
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
    def _account_dict(account: UserAccount, session: Session) -> dict[str, Any]:
        profile_id = (
            account.senior_id if account.role == "senior" else account.family_member_id
        )
        profile = session.get(
            Senior if account.role == "senior" else FamilyMember,
            profile_id,
        )
        if profile is None:
            raise NotFoundError("找不到帳號對應的個人資料")
        return {
            "account_id": account.id,
            "email": account.email,
            "name": profile.name,
            "role": account.role,
            "profile_id": profile_id,
            "is_active": account.is_active,
            "email_verified": account.email_verified,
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
                raise ConflictError("這個 Email 已經註冊") from None
            return self._account_dict(account, session)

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
                raise ConflictError("這個 Email 已經註冊") from None
            return self._account_dict(account, session)

    def authenticate(self, email: str, password: str, source: str = "internal") -> dict[str, Any]:
        from app.auth_sessions import authenticate
        return authenticate(self, email, password, source)

    def create_auth_session(self, account_id: int, is_demo: bool = False) -> dict[str, Any]:
        raw_refresh_token = create_refresh_token()
        now = utc_now()
        expires_at = now + timedelta(days=settings.refresh_token_expire_days)
        auth_session = AuthSession(
            id=str(uuid4()),
            account_id=account_id,
            is_demo=is_demo,
            refresh_token_hash=hash_refresh_token(raw_refresh_token),
            expires_at=expires_at,
        )
        with transaction(self.session_factory) as session:
            account = self._require(session, UserAccount, account_id)
            if not account.is_active or (account.email_verification_required and not account.email_verified and not (is_demo or (settings.demo_mode and account.email.endswith("@vocare.demo")))):
                raise AuthenticationError("帳號尚未驗證或已停用")
            auth_session.is_demo = is_demo or account.email.endswith("@vocare.demo")
            session.add(auth_session)
            session.flush()
            return {
                "session_id": auth_session.id,
                "refresh_token": raw_refresh_token,
                "refresh_expires_in": settings.refresh_token_expire_days * 86400,
            }

    def refresh_auth_session(self, refresh_token: str) -> dict[str, Any]:
        from app.auth_sessions import refresh
        return refresh(self, refresh_token)

    def revoke_all_auth_sessions(self, account_id: int) -> None:
        with transaction(self.session_factory) as session:
            session.execute(AuthSession.__table__.update().where(AuthSession.account_id == account_id).values(revoked_at=utc_now()))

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
            account.password_changed_at = utc_now()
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
        from app.account_recovery import issue_token
        return issue_token(self, email, "reset_password", send=False)

    def reset_password(self, reset_token: str, new_password: str) -> None:
        from app.account_recovery import confirm_token
        confirm_token(self, reset_token, "reset_password", new_password)

    def authorize_senior_access(
        self,
        user: AuthUser,
        senior_id: int,
        permission: str | None = None,
        resource_type: str | None = None,
        resource_identifier: str | None = None,
    ) -> None:
        denial: str | None = None
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            if user.role == "senior":
                if user.profile_id != senior_id:
                    denial = "無權查看或操作其他長者資料"
            else:
                link = session.get(SeniorFamilyLink, (senior_id, user.profile_id))
                if link is None:
                    denial = "這個帳號未與該長者綁定"
                elif permission is not None:
                    field = self.FAMILY_PERMISSION_FIELDS.get(permission)
                    if field is None:
                        raise ValueError(f"未知的家屬授權分類：{permission}")
                    if not getattr(link, field):
                        denial = "長者尚未授權查看這項資料"
            if denial and resource_type:
                self._record_data_access_in_session(
                    session,
                    user,
                    senior_id,
                    resource_type,
                    result="denied",
                    resource_identifier=resource_identifier,
                )
        if denial:
            raise AuthorizationError(denial)

    def authorize_family_link(self, user: AuthUser, senior_id: int) -> None:
        if user.role != "senior" or user.profile_id != senior_id:
            raise AuthorizationError("只有長者本人可以新增家屬綁定")

    def create_telemetry(self, user: AuthUser, senior_id: int, payload: dict[str, Any], *, location: bool) -> dict[str, Any]:
        # Reuse the existing owner-only guard, independent of family read grants.
        self.authorize_family_link(user, senior_id)
        model = LocationRecord if location else DeviceStatusRecord
        values = {**payload, "senior_id": senior_id}
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            created_id = session.scalar(
                pg_insert(model).values(**values)
                .on_conflict_do_nothing(index_elements=["senior_id", "client_event_id"])
                .returning(model.id)
            )
            if created_id is not None:
                return model_dict(session.get(model, created_id))
            existing = session.scalar(select(model).where(
                model.senior_id == senior_id, model.client_event_id == values["client_event_id"]
            ))
            if any(getattr(existing, key) != value for key, value in values.items()):
                raise ConflictError("client_event_id 已用於不同內容")
            return model_dict(existing)

    def list_locations(self, user: AuthUser, senior_id: int, limit: int = 20) -> list[dict[str, Any]]:
        if not 1 <= limit <= 100:
            raise ValueError("limit 必須介於 1 與 100")
        self.authorize_senior_access(user, senior_id, "location", "location")
        with transaction(self.session_factory) as session:
            rows = session.scalars(select(LocationRecord).where(LocationRecord.senior_id == senior_id)
                .order_by(LocationRecord.captured_at.desc(), LocationRecord.id.desc()).limit(limit)).all()
            result = [model_dict(row) for row in rows]
        self.record_data_access(user, senior_id, "location")
        return result

    def latest_device_status(self, user: AuthUser, senior_id: int) -> dict[str, Any] | None:
        self.authorize_senior_access(user, senior_id, "device", "device")
        with transaction(self.session_factory) as session:
            row = session.scalar(select(DeviceStatusRecord).where(DeviceStatusRecord.senior_id == senior_id)
                .order_by(DeviceStatusRecord.captured_at.desc(), DeviceStatusRecord.id.desc()).limit(1))
            result = model_dict(row) if row is not None else None
        self.record_data_access(user, senior_id, "device")
        return result

    def authorize_medication(self, user: AuthUser, medication_id: int) -> None:
        with transaction(self.session_factory) as session:
            medication = self._require(session, Medication, medication_id)
            senior_id = medication.senior_id
        self.authorize_senior_access(
            user, senior_id, "health", "medications", str(medication_id)
        )

    def authorize_medication_record(self, user: AuthUser, record_id: int) -> None:
        with transaction(self.session_factory) as session:
            record = self._require(session, MedicationRecord, record_id)
            senior_id = record.senior_id
        self.authorize_senior_access(
            user, senior_id, "health", "medication_records", str(record_id)
        )

    def authorize_reminder(self, user: AuthUser, reminder_id: int) -> None:
        with transaction(self.session_factory) as session:
            reminder = self._require(session, Reminder, reminder_id)
            if reminder.pickup_batch_id is not None:
                raise NotFoundError("請在領藥管理中操作此提醒")
            senior_id = reminder.senior_id
        self.authorize_senior_access(user, senior_id, "schedule", "reminders", str(reminder_id))

    def authorize_reminder_notification(
        self, user: AuthUser, notification_id: int
    ) -> None:
        with transaction(self.session_factory) as session:
            notification = self._require(
                session, ReminderNotification, notification_id
            )
            senior_id = notification.senior_id
        if user.role != "senior" or user.profile_id != senior_id:
            raise AuthorizationError("提醒通知只能由長者本人操作")

    def authorize_alert_update(
        self, user: AuthUser, alert_id: int, family_member_id: int
    ) -> None:
        if user.role != "family" or user.profile_id != family_member_id:
            raise AuthorizationError("只能以自己的家屬身分處理警報")
        with transaction(self.session_factory) as session:
            alert = self._require(session, Alert, alert_id)
            senior_id = alert.senior_id
        self.authorize_senior_access(
            user, senior_id, "alerts", "alerts", str(alert_id)
        )

    def authorize_message_participant(
            self, user: AuthUser, senior_id: int, family_member_id: int
        ) -> None:
            if user.role == "senior":
                if user.profile_id != senior_id:
                    raise AuthorizationError("只能以自己的長者身分收發留言")

                with transaction(self.session_factory) as session:
                    link = self._require_link(
                        session,
                        senior_id,
                        family_member_id,
                    )
                    if not link.can_use_messages:
                        raise AuthorizationError(
                            "尚未開啟與這位家人的留言分享"
                        )
                return

            if user.role == "family":
                if user.profile_id != family_member_id:
                    raise AuthorizationError("只能以自己的家屬身分收發留言")

                self.authorize_senior_access(
                    user,
                    senior_id,
                    "messages",
                    "messages",
                )
                return

            raise AuthorizationError("目前登入身分無法使用留言功能")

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

    def link_family(
        self, payload: dict[str, Any], actor_account_id: int | None = None
    ) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, payload["senior_id"])
            self._require(session, FamilyMember, payload["family_member_id"])
            if session.get(
                SeniorFamilyLink,
                (payload["senior_id"], payload["family_member_id"]),
            ) is not None:
                raise ConflictError("這位家屬已經與此長者綁定")
            link = SeniorFamilyLink(
                **payload, updated_by_account_id=actor_account_id
            )
            session.add(link)
            try:
                session.flush()
            except IntegrityError as exc:
                raise ConflictError("這位家屬已經與此長者綁定") from exc
            return model_dict(link)

    def update_family_link(
        self,
        user: AuthUser,
        senior_id: int,
        family_member_id: int,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        self.authorize_family_link(user, senior_id)
        with transaction(self.session_factory) as session:
            # Serialize every rank change for one senior, including conflicting links.
            session.scalar(select(Senior).where(Senior.id == senior_id).with_for_update())
            links = list(session.scalars(select(SeniorFamilyLink).where(SeniorFamilyLink.senior_id == senior_id).with_for_update()))
            link = next((row for row in links if row.family_member_id == family_member_id), None)
            if link is None:
                raise NotFoundError("找不到已連結家人")
            fields = [*self.FAMILY_PERMISSION_FIELDS.values(), "emergency_priority"]
            before = {row.family_member_id: {field: getattr(row, field) for field in fields} for row in links}
            rank = payload.get("emergency_priority")
            if rank is not None:
                for row in links:
                    if row.family_member_id != family_member_id and row.emergency_priority == rank:
                        row.emergency_priority = None
                session.flush()  # Release the unique rank before assigning its new owner.
            for field, value in payload.items():
                setattr(link, field, value)
            if payload.get("can_use_messages") is False:
                self._delete_conversation_profile(session, senior_id, family_member_id)
            for row in links:
                after = {field: getattr(row, field) for field in fields}
                previous = before[row.family_member_id]
                if previous == after:
                    continue
                row.updated_by_account_id = user.account_id
                row.updated_at = utc_now()
                session.add(DataAccessLog(
                    senior_id=senior_id, actor_account_id=user.account_id, actor_role=user.role,
                    resource_type="permissions", action="update", result="allowed",
                    resource_identifier=f"family-link:{row.family_member_id}",
                    before_value=previous, after_value=after, accessed_at=utc_now(),
                ))
            session.flush()
            return model_dict(link)

    def get_family_link(
        self, user: AuthUser, senior_id: int, family_member_id: int
    ) -> dict[str, Any]:
        if user.role == "senior":
            if user.profile_id != senior_id:
                raise AuthorizationError("只能查看自己的家屬授權")
        elif user.profile_id != family_member_id:
            raise AuthorizationError("家屬只能查看自己獲得的授權")
        self.authorize_senior_access(
            user, senior_id, resource_type="permissions",
            resource_identifier=f"family-link:{family_member_id}",
        )
        with transaction(self.session_factory) as session:
            link = self._require_link(session, senior_id, family_member_id)
            result = model_dict(link)
        self.record_data_access(
            user, senior_id, "permissions",
            resource_identifier=f"family-link:{family_member_id}",
        )
        return result

    def delete_family_link(self, senior_id: int, family_member_id: int) -> None:
        with transaction(self.session_factory) as session:
            session.scalar(select(Senior).where(Senior.id == senior_id).with_for_update())
            link = self._require_link(session, senior_id, family_member_id)
            session.delete(link)
            session.flush()

    def create_family_invitation(
        self, senior_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        invitation_code = token_urlsafe(24)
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
            invitation.created_by_account_id = session.scalar(select(UserAccount.id).where(UserAccount.senior_id == senior_id))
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
                **{field: False for field in self.FAMILY_PERMISSION_FIELDS.values()},
            )
            invitation.use_count += 1
            invitation.used_at = now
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

    def _record_data_access_in_session(
        self,
        session: Session,
        user: AuthUser,
        senior_id: int,
        resource_type: str,
        *,
        action: str = "view",
        result: str = "allowed",
        resource_identifier: str | None = None,
    ) -> None:
        now = utc_now()
        dedupe_key = "|".join(
            (str(user.account_id), str(senior_id), resource_type, action, result)
        )
        advisory_key = int.from_bytes(
            sha256(dedupe_key.encode("utf-8")).digest()[:8],
            byteorder="big",
            signed=True,
        )
        session.execute(select(func.pg_advisory_xact_lock(advisory_key)))
        recent = session.scalar(
            select(DataAccessLog.id)
            .where(
                DataAccessLog.senior_id == senior_id,
                DataAccessLog.actor_account_id == user.account_id,
                DataAccessLog.resource_type == resource_type,
                DataAccessLog.action == action,
                DataAccessLog.result == result,
                DataAccessLog.accessed_at
                >= now - timedelta(seconds=settings.access_log_dedupe_seconds),
            )
            .limit(1)
        )
        if recent is None:
            session.add(
                DataAccessLog(
                    senior_id=senior_id,
                    actor_account_id=user.account_id,
                    actor_role=user.role,
                    resource_type=resource_type,
                    action=action,
                    result=result,
                    resource_identifier=resource_identifier,
                    accessed_at=now,
                )
            )
            session.flush()

    def record_data_access(
        self,
        user: AuthUser,
        senior_id: int,
        resource_type: str,
        *,
        action: str = "view",
        result: str = "allowed",
        resource_identifier: str | None = None,
    ) -> None:
        if user.role != "family":
            return
        with transaction(self.session_factory) as session:
            self._record_data_access_in_session(
                session,
                user,
                senior_id,
                resource_type,
                action=action,
                result=result,
                resource_identifier=resource_identifier,
            )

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
            if (medication.review_submission_id and payload.get("reminder_times")
                    and not (medication.course_start and medication.course_end)):
                raise ConflictError("用藥文件的提醒須有已確認的療程起日及迄日")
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
            self._check_medication_course(medication, payload["scheduled_at"])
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
                    *self._medication_course_bounds(target_date),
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

    @staticmethod
    def _medication_course_bounds(day):
        return (or_(Medication.course_start.is_(None), Medication.course_start <= day),
                or_(Medication.course_end.is_(None), Medication.course_end >= day))

    @staticmethod
    def _check_medication_course(medication, when):
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        day = when.astimezone(ZoneInfo(settings.app_timezone)).date()
        if (medication.course_start and day < medication.course_start
                or medication.course_end and day > medication.course_end):
            raise ConflictError("服藥時段超出已確認的療程日期")

    def update_medication_record(
        self, record_id: int, payload: dict[str, Any]
    ) -> dict[str, Any]:
        now = utc_now()
        with transaction(self.session_factory) as session:
            record = session.scalar(
                select(MedicationRecord)
                .where(MedicationRecord.id == record_id)
                .with_for_update()
            )
            if record is None:
                raise NotFoundError("服藥紀錄不存在")
            requested_status = payload["status"]
            if record.status in {"taken", "skipped"}:
                if record.status == requested_status:
                    return model_dict(record)
                raise ConflictError("已完成的服藥紀錄不能再次變更")
            if record.status == "missed" and requested_status != "taken":
                raise ConflictError("漏服紀錄只能改為補服")

            if requested_status == "snoozed":
                snoozed_until = now + timedelta(minutes=payload["snooze_minutes"])
                self._check_medication_course(self._require(session, Medication, record.medication_id), snoozed_until)
                record.status = "snoozed"
                record.snoozed_until = snoozed_until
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
            notification = session.scalar(
                select(ReminderNotification)
                .where(
                    ReminderNotification.medication_record_id == record.id,
                    ReminderNotification.action == "notified",
                )
                .order_by(ReminderNotification.notified_at.desc())
                .limit(1)
                .with_for_update()
            )
            if notification is not None:
                notification.action = requested_status
                notification.action_at = now
                notification.snoozed_until = record.snoozed_until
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
            statement = select(Reminder).where(Reminder.senior_id == senior_id, Reminder.pickup_batch_id.is_(None))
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
            reminder = session.scalar(
                select(Reminder)
                .where(Reminder.id == reminder_id)
                .with_for_update()
            )
            if reminder is None:
                raise NotFoundError("提醒不存在")
            if reminder.pickup_batch_id is not None:
                raise NotFoundError("請在領藥管理中操作此提醒")
            requested_status = payload["status"]
            if reminder.status in {"completed", "cancelled"}:
                if reminder.status == requested_status:
                    return model_dict(reminder)
                raise ConflictError("已完成或已取消的提醒不能再次變更")
            if reminder.status == "missed" and requested_status != "completed":
                raise ConflictError("已逾時的提醒只能補登為完成")
            if requested_status == "cancelled" and reminder.series_id is not None:
                from app.models import ReminderSeries
                series = session.scalar(select(ReminderSeries).where(ReminderSeries.id == reminder.series_id).with_for_update())
                if series is not None:
                    series.active = False
                    siblings = session.scalars(select(Reminder).where(
                        Reminder.series_id == reminder.series_id,
                        Reminder.senior_id == reminder.senior_id,
                        Reminder.id != reminder.id,
                        Reminder.status.in_(("pending", "snoozed")),
                    ).with_for_update()).all()
                    for sibling in siblings:
                        sibling.status = "cancelled"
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
            notification = session.scalar(
                select(ReminderNotification)
                .where(
                    ReminderNotification.reminder_id == reminder.id,
                    ReminderNotification.action == "notified",
                )
                .order_by(ReminderNotification.notified_at.desc())
                .limit(1)
                .with_for_update()
            )
            if notification is not None:
                notification.action = (
                    "skipped" if requested_status == "cancelled" else requested_status
                )
                notification.action_at = now
                notification.snoozed_until = reminder.snoozed_until
            session.flush()
            return model_dict(reminder)

    @staticmethod
    def _notification_dict(
        session: Session, notification: ReminderNotification
    ) -> dict[str, Any]:
        result = model_dict(notification)
        if notification.medication_record_id is not None:
            record = session.get(
                MedicationRecord, notification.medication_record_id
            )
            medication = (
                session.get(Medication, record.medication_id) if record else None
            )
            result.update(
                {
                    "source_type": "medication",
                    "source_id": notification.medication_record_id,
                    "title": "吃藥時間到了",
                    "description": medication.instruction if medication else None,
                    "location": None,
                    "medication_name": medication.name if medication else None,
                    "dosage": medication.dosage if medication else None,
                    "instruction": medication.instruction if medication else None,
                    "note": record.note if record else None,
                }
            )
        else:
            reminder = session.get(Reminder, notification.reminder_id)
            is_pickup = reminder is not None and reminder.pickup_batch_id is not None
            result.update(
                {
                    "source_type": "pickup" if is_pickup else "reminder",
                    "pickup_batch_id": reminder.pickup_batch_id if is_pickup else None,
                    "source_id": notification.reminder_id,
                    "title": reminder.title if reminder else "行程提醒",
                    "description": reminder.description if reminder else None,
                    "location": reminder.location if reminder else None,
                    "medication_name": None,
                    "dosage": None,
                    "instruction": None,
                    "note": reminder.description if reminder else None,
                }
            )
        return result

    def list_reminder_notifications(
        self,
        senior_id: int,
        pending_only: bool = False,
        target_date: date | None = None,
        limit: int = 100,
        *,
        viewer: AuthUser | None = None,
    ) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            statement = select(ReminderNotification).where(
                ReminderNotification.senior_id == senior_id
            )
            statement = statement.outerjoin(Reminder, ReminderNotification.reminder_id == Reminder.id)
            visible = Reminder.pickup_batch_id.is_(None)
            if settings.prescription_pickup_enabled and viewer is not None:
                if viewer.role == "senior" and viewer.profile_id == senior_id:
                    visible = None
                elif viewer.role == "family":
                    visible = or_(visible, pickup_reminders.visible_to_family(viewer.account_id))
            if visible is not None:
                statement = statement.where(visible)
            if pending_only:
                statement = statement.where(
                    ReminderNotification.action == "notified"
                )
            if target_date is not None:
                local_scheduled_date = cast(
                    func.timezone(
                        settings.app_timezone,
                        ReminderNotification.scheduled_at,
                    ),
                    Date,
                )
                statement = statement.where(local_scheduled_date == target_date)
            rows = session.scalars(
                statement.order_by(
                    func.coalesce(
                        ReminderNotification.action_at,
                        ReminderNotification.notified_at,
                        ReminderNotification.created_at,
                    ).desc()
                ).limit(limit)
            ).all()
            return [self._notification_dict(session, row) for row in rows]

    def update_reminder_notification(
        self, notification_id: int, status: str
    ) -> dict[str, Any]:
        now = utc_now()
        with transaction(self.session_factory) as session:
            source = session.get(ReminderNotification, notification_id)
            if source is None:
                raise NotFoundError("提醒通知不存在")
            # Lock the source before its notification, in the worker's order.
            record = session.get(MedicationRecord, source.medication_record_id, with_for_update=True) \
                if source.medication_record_id is not None else None
            reminder = session.get(Reminder, source.reminder_id, with_for_update=True) \
                if source.reminder_id is not None else None
            notification = session.scalar(
                select(ReminderNotification)
                .where(ReminderNotification.id == notification_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if notification is None:
                raise NotFoundError("提醒通知不存在")
            if notification.action != "notified":
                if notification.action == status:
                    return self._notification_dict(session, notification)
                raise ConflictError("這個提醒通知已經處理")

            snoozed_until = None
            if notification.medication_record_id is not None:
                if status not in {"snoozed", "taken", "skipped"}:
                    raise ConflictError("用藥提醒不支援這個操作")
                if record is None:
                    raise NotFoundError("服藥紀錄不存在")
                if status == "snoozed":
                    snoozed_until = now + timedelta(
                        minutes=settings.reminder_snooze_minutes
                    )
                    record.status = "snoozed"
                    record.snoozed_until = snoozed_until
                    record.taken_at = None
                elif status == "taken":
                    record.status = "taken"
                    record.taken_at = now
                    record.snoozed_until = None
                else:
                    record.status = "skipped"
                    record.taken_at = None
                    record.snoozed_until = None
            else:
                if status not in {"snoozed", "completed"}:
                    raise ConflictError("行程提醒不支援這個操作")
                if reminder is None:
                    raise NotFoundError("提醒不存在")
                if reminder.pickup_batch_id is not None:
                    zone = ZoneInfo(settings.app_timezone)
                    batch = pickup_reminders.eligible_batch(session, reminder) if settings.prescription_pickup_enabled else None
                    if (not batch or reminder.status not in pickup_reminders.ACTIVE
                            or not pickup_reminders.in_window(batch, now, zone)):
                        raise ConflictError("這張領藥提醒已失效")
                    if status == "snoozed" and not pickup_reminders.in_window(
                            batch, now + timedelta(minutes=settings.reminder_snooze_minutes), zone):
                        raise ConflictError("稍後提醒會超出本批可領期間")
                if status == "snoozed":
                    snoozed_until = now + timedelta(
                        minutes=settings.reminder_snooze_minutes
                    )
                    reminder.status = "snoozed"
                    reminder.snoozed_until = snoozed_until
                    reminder.completed_at = None
                else:
                    reminder.status = "completed"
                    reminder.completed_at = now
                    reminder.snoozed_until = None

            notification.action = status
            notification.action_at = now
            notification.snoozed_until = snoozed_until
            session.flush()
            return self._notification_dict(session, notification)

    def daily_self_report(self, user: AuthUser, senior_id: int, changes: dict[str, Any] | None = None) -> dict[str, Any]:
        self.authorize_family_link(user, senior_id)  # Existing owner-only guard.
        zone = ZoneInfo(settings.app_timezone)
        today = utc_now().astimezone(zone).date()
        ends = datetime.combine(today + timedelta(days=1), time.min, tzinfo=zone)
        with transaction(self.session_factory) as session:
            self._require(session, Senior, senior_id)
            if changes is not None:
                # Only supplied columns participate in the atomic update. Independent rows
                # may save concurrently without replacing one another's answers.
                stmt = pg_insert(DailySelfReport).values(senior_id=senior_id, report_date=today, **changes)
                session.execute(stmt.on_conflict_do_update(
                    index_elements=["senior_id", "report_date"],
                    set_={key: getattr(stmt.excluded, key) for key in changes},
                ))
            row = session.get(DailySelfReport, (senior_id, today))
            result = model_dict(row) if row else dict(senior_id=senior_id, report_date=today, sleep_status=None, physical_status=None, has_eaten=None)
            return {**result, "day_ends_at": ends}

    def create_life_status(self, payload: dict[str, Any]) -> dict[str, Any]:
        values = dict(payload)
        values["recorded_at"] = values.get("recorded_at") or utc_now()
        with transaction(self.session_factory) as session:
            # Serialize additions and undo for this owner, including legacy additions.
            senior = session.scalar(select(Senior).where(Senior.id == values["senior_id"]).with_for_update())
            if senior is None:
                raise NotFoundError("找不到長者")
            if values.get("quick_event_id") is not None:
                values["quick_event_id"] = str(values["quick_event_id"])
                existing = session.scalar(select(LifeStatus).where(LifeStatus.senior_id == senior.id, LifeStatus.quick_event_id == values["quick_event_id"]))
                if existing:
                    if existing.amount_ml != values["amount_ml"]:
                        raise ConflictError("重送內容不一致")
                    return model_dict(existing)
                values["recorded_at"] = utc_now()
            life_status = LifeStatus(**values)
            session.add(life_status)
            session.flush()
            result = model_dict(life_status)
            if result["sleep_hours"] is not None:
                result["sleep_hours"] = float(result["sleep_hours"])
            return result

    def water_intake(self, user: AuthUser, senior_id: int, undo_id: int | None = None) -> dict[str, Any]:
        self.authorize_family_link(user, senior_id)
        now = utc_now().astimezone(ZoneInfo(settings.app_timezone))
        start = datetime.combine(now.date(), time.min, tzinfo=now.tzinfo)
        ends = start + timedelta(days=1)
        with transaction(self.session_factory) as session:
            session.scalar(select(Senior).where(Senior.id == senior_id).with_for_update())
            query = select(LifeStatus).where(LifeStatus.senior_id == senior_id, LifeStatus.category == "hydration", LifeStatus.recorded_at >= start, LifeStatus.recorded_at < ends)
            rows = list(session.scalars(query.order_by(LifeStatus.recorded_at.desc(), LifeStatus.id.desc())))
            if undo_id is not None:
                if not rows or rows[0].id != undo_id or rows[0].quick_event_id is None:
                    raise ConflictError("這筆紀錄目前無法撤銷")
                session.delete(rows.pop(0))
                session.flush()
            return {"senior_id": senior_id, "report_date": now.date(), "day_ends_at": ends,
                    "total_ml": sum(row.amount_ml for row in rows),
                    "undo_id": rows[0].id if rows and rows[0].quick_event_id else None}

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
            from app.recurring_reminders import materialize_recurring_reminders
            materialize_recurring_reminders(session, current_time)
            senior_ids = session.scalars(select(Senior.id)).all()
            pickup_senior_ids = session.scalars(select(Reminder.senior_id).where(
                Reminder.pickup_batch_id.is_not(None), Reminder.status.in_(pickup_reminders.ACTIVE),
                func.coalesce(Reminder.snoozed_until, Reminder.scheduled_at) <= current_time,
            ).distinct()).all() if settings.prescription_pickup_enabled else []
        for senior_id in senior_ids:
            self.materialize_medication_schedule(senior_id, local_date)

        medication_notified = 0
        reminder_notified = 0
        medication_missed = 0
        reminder_missed = 0
        with transaction(self.session_factory) as session:
            medication_records = session.scalars(
                select(MedicationRecord).join(Medication, Medication.id == MedicationRecord.medication_id).where(
                    MedicationRecord.status.in_(("pending", "snoozed")),
                    *self._medication_course_bounds(local_date),
                    *self._medication_course_bounds(cast(
                        func.timezone(settings.app_timezone, MedicationRecord.scheduled_at), Date)),
                ).with_for_update(of=MedicationRecord, skip_locked=True)
            ).all()
            for record in medication_records:
                due_at = record.snoozed_until or record.scheduled_at
                if current_time < due_at:
                    continue
                deadline = due_at + timedelta(
                    minutes=settings.reminder_missed_after_minutes
                )
                notification = session.scalar(
                    select(ReminderNotification).where(
                        ReminderNotification.medication_record_id == record.id,
                        ReminderNotification.due_at == due_at,
                    )
                )
                if current_time >= deadline:
                    medication = self._require(
                        session, Medication, record.medication_id
                    )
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
                    if notification is None:
                        notification = ReminderNotification(
                            senior_id=record.senior_id,
                            medication_record_id=record.id,
                            scheduled_at=record.scheduled_at,
                            due_at=due_at,
                            notified_at=None,
                            action="missed",
                            action_at=current_time,
                        )
                        session.add(notification)
                    elif notification.action == "notified":
                        notification.action = "missed"
                        notification.action_at = current_time
                    medication_missed += 1
                elif notification is None:
                    inserted_id = session.scalar(
                        pg_insert(ReminderNotification)
                        .values(
                            senior_id=record.senior_id,
                            medication_record_id=record.id,
                            scheduled_at=record.scheduled_at,
                            due_at=due_at,
                            notified_at=current_time,
                            action="notified",
                        )
                        .on_conflict_do_nothing(
                            constraint="uq_reminder_notifications_medication_due"
                        )
                        .returning(ReminderNotification.id)
                    )
                    medication_notified += int(inserted_id is not None)

            reminders = session.scalars(select(Reminder).where(
                Reminder.status.in_(pickup_reminders.ACTIVE), Reminder.pickup_batch_id.is_(None),
            ).with_for_update(skip_locked=True)).all()
            for reminder in reminders:
                notified, missed = self._process_schedule_reminder(session, reminder, current_time)
                reminder_notified += notified
                reminder_missed += missed
        for senior_id in pickup_senior_ids:
            notified, missed = self._process_pickup_reminders(senior_id, current_time)
            reminder_notified += notified
            reminder_missed += missed
        return {
            "medication_notified": medication_notified,
            "reminder_notified": reminder_notified,
            "medication_missed": medication_missed,
            "reminder_missed": reminder_missed,
        }

    @staticmethod
    def _process_schedule_reminder(session, reminder, current_time) -> tuple[int, int]:
        due_at = reminder.snoozed_until or reminder.scheduled_at
        if current_time < due_at:
            return 0, 0
        deadline = due_at + timedelta(
            minutes=settings.reminder_missed_after_minutes
        )
        notification = session.scalar(
            select(ReminderNotification).where(
                ReminderNotification.reminder_id == reminder.id,
                ReminderNotification.due_at == due_at,
            )
        )
        if current_time >= deadline:
            reminder.status = "missed"
            if notification is None:
                notification = ReminderNotification(
                    senior_id=reminder.senior_id,
                    reminder_id=reminder.id,
                    scheduled_at=reminder.scheduled_at,
                    due_at=due_at,
                    notified_at=None,
                    action="missed",
                    action_at=current_time,
                )
                session.add(notification)
            elif notification.action == "notified":
                notification.action = "missed"
                notification.action_at = current_time
            return 0, 1
        elif notification is None:
            inserted_id = session.scalar(
                pg_insert(ReminderNotification)
                .values(
                    senior_id=reminder.senior_id,
                    reminder_id=reminder.id,
                    scheduled_at=reminder.scheduled_at,
                    due_at=due_at,
                    notified_at=current_time,
                    action="notified",
                )
                .on_conflict_do_nothing(
                    constraint="uq_reminder_notifications_reminder_due"
                )
                .returning(ReminderNotification.id)
            )
            return int(inserted_id is not None), 0
        return 0, 0

    def _process_pickup_reminders(self, senior_id, current_time):
        notified = missed = 0
        zone = ZoneInfo(settings.app_timezone)
        with transaction(self.session_factory) as session:
            # Match batch scheduling and permission revocation: Senior before
            # locking reminder rows or inserting notification FK references.
            senior_lock = session.scalar(select(Senior.id).where(Senior.id == senior_id)
                .with_for_update(read=True, key_share=True, skip_locked=True))
            if senior_lock is None:
                return 0, 0
            reminders = session.scalars(select(Reminder).where(
                Reminder.senior_id == senior_id, Reminder.pickup_batch_id.is_not(None),
                Reminder.status.in_(pickup_reminders.ACTIVE),
                func.coalesce(Reminder.snoozed_until, Reminder.scheduled_at) <= current_time,
            ).with_for_update(skip_locked=True)).all()
            for reminder in reminders:
                batch = pickup_reminders.eligible_batch(session, reminder)
                due_at = reminder.snoozed_until or reminder.scheduled_at
                if (not batch or not pickup_reminders.in_window(batch, due_at, zone)
                        or not pickup_reminders.in_window(batch, current_time, zone)):
                    pickup_reminders.cancel(session, reminder, current_time)
                    continue
                generated, expired = self._process_schedule_reminder(session, reminder, current_time)
                notified += generated
                missed += expired
        return notified, missed

    def create_check_in(self, payload: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            return model_dict(self._record_check_in(session, payload))

    @staticmethod
    def _record_check_in(session, payload, *, suppress_duplicate=False):
        values = dict(payload)
        values["checked_at"] = values.get("checked_at") or utc_now()
        senior = session.scalar(select(Senior).where(Senior.id == payload["senior_id"]).with_for_update(key_share=True))
        if senior is None:
            raise NotFoundError("長者不存在")

        help_type = payload.get("help_type")
        status = payload["status"]
        duplicate = status == "need_help" and help_type and session.scalar(
            select(CheckIn.id).where(
                CheckIn.senior_id == senior.id,
                CheckIn.status == "need_help",
                CheckIn.help_type == help_type,
                CheckIn.created_at >= utc_now() - timedelta(minutes=5),
            ).limit(1)
        ) is not None
        if duplicate and suppress_duplicate:
            return None

        check_in = CheckIn(**values)
        session.add(check_in)
        if status in {"need_help", "no_response"} and not duplicate:
            titles = {"discomfort": "長者跌倒或身體不舒服", "family_assistance": "長者請求家人協助",
                      "emergency": "長者需要緊急協助"}
            title = titles.get(help_type, "長者需要協助") if status == "need_help" else "平安確認未回應"
            session.add(Alert(
                senior_id=senior.id, alert_type="fall" if help_type == "discomfort" else "check_in",
                severity="critical" if status == "need_help" else "warning", title=title,
                message=payload.get("note") or title, status="open",
            ))
        session.flush()
        return check_in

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
            alert.handled_at = utc_now()
            session.flush()
            return model_dict(alert)

    @staticmethod
    def _memory_result(memory: MemoryMoment) -> dict[str, Any]:
        return {**model_dict(memory), "image_url": f"/api/v1/memory-moments/{memory.id}/image"}

    def _authorize_memory_album_in_session(self, session: Session, user: AuthUser, senior_id: int) -> None:
        self._require(session, Senior, senior_id)
        if user.role == "senior":
            if user.profile_id != senior_id:
                raise AuthorizationError("無權查看或操作其他長者的回憶")
            return
        if session.get(SeniorFamilyLink, (senior_id, user.profile_id)) is None:
            raise AuthorizationError("這個帳號未與該長者連結")

    def _authorize_memory_manage_in_session(self, session: Session, user: AuthUser, memory: MemoryMoment) -> None:
        self._authorize_memory_album_in_session(session, user, memory.senior_id)
        if user.role == "family" and memory.created_by_account_id != user.account_id:
            raise AuthorizationError("家人只能管理自己建立的回憶")

    def list_memories(self, user: AuthUser, senior_id: int, limit: int) -> list[dict[str, Any]]:
        with transaction(self.session_factory) as session:
            self._authorize_memory_album_in_session(session, user, senior_id)
            rows = session.scalars(
                select(MemoryMoment).where(
                    MemoryMoment.senior_id == senior_id,
                    MemoryMoment.image_status == "ready",
                ).order_by(MemoryMoment.memory_date.desc(), MemoryMoment.created_at.desc(), MemoryMoment.id.desc()).limit(limit)
            ).all()
            return [self._memory_result(row) for row in rows]

    def create_memory(self, user: AuthUser, senior_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            self._authorize_memory_album_in_session(session, user, senior_id)
            memory = MemoryMoment(
                **payload,
                senior_id=senior_id,
                created_by_account_id=user.account_id,
                created_by_role=user.role,
                created_by_name=user.name,
                image_status="pending",
            )
            session.add(memory); session.flush()
            return self._memory_result(memory)

    def get_memory(self, user: AuthUser, memory_id: int, *, manage: bool = False) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            memory = self._require(session, MemoryMoment, memory_id)
            if manage:
                self._authorize_memory_manage_in_session(session, user, memory)
            else:
                self._authorize_memory_album_in_session(session, user, memory.senior_id)
            return self._memory_result(memory)

    def update_memory(self, user: AuthUser, memory_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            memory = self._require(session, MemoryMoment, memory_id)
            self._authorize_memory_manage_in_session(session, user, memory)
            for field, value in payload.items(): setattr(memory, field, value)
            session.flush()
            return self._memory_result(memory)

    def mark_memory_image_ready(self, user: AuthUser, memory_id: int, metadata: dict[str, Any]) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            memory = session.scalar(select(MemoryMoment).where(MemoryMoment.id == memory_id).with_for_update())
            if memory is None: raise NotFoundError("找不到指定的回憶資料")
            self._authorize_memory_manage_in_session(session, user, memory)
            if memory.image_status != "pending": raise ConflictError("回憶圖片已完成上傳")
            for field, value in metadata.items(): setattr(memory, field, value)
            memory.image_status = "ready"
            session.flush()
            return self._memory_result(memory)

    def delete_memory(self, user: AuthUser, memory_id: int) -> dict[str, Any]:
        with transaction(self.session_factory) as session:
            memory = self._require(session, MemoryMoment, memory_id)
            self._authorize_memory_manage_in_session(session, user, memory)
            result = self._memory_result(memory)
            session.delete(memory)
            return result

    MESSAGE_CONSENT_PURPOSES = ("history_retrieval", "personalization_analysis", "input_timing", "unknown_supplement", "reply_preview")

    @staticmethod
    def _lock_message_link(session, senior_id, family_member_id):
        link = session.get(SeniorFamilyLink, (senior_id, family_member_id), with_for_update=True)
        if link is None:
            raise ConflictError("長者與家屬尚未建立連結")
        if not link.can_use_messages:
            raise AuthorizationError("尚未開啟留言分享")
        return link

    @staticmethod
    def _message_consents(session, senior_id, family_member_id):
        return {row.participant_role: row for row in session.scalars(
            select(MessageDataConsent).where(
                MessageDataConsent.senior_id == senior_id,
                MessageDataConsent.family_member_id == family_member_id,
            )
        )}

    def _message_consent_status(self, rows, role):
        return {
            "own": {key: bool(getattr(rows.get(role), key, False)) for key in self.MESSAGE_CONSENT_PURPOSES},
            "effective": {
                key: all(getattr(rows.get(side), key, False) for side in ("senior", "family"))
                for key in self.MESSAGE_CONSENT_PURPOSES
            },
        }

    def message_data_consent(self, user, senior_id, family_member_id, changes=None):
        profile_for_role = {"senior": senior_id, "family": family_member_id}
        if profile_for_role.get(user.role) != user.profile_id:
            raise AuthorizationError("只能管理自己參與的留言資料同意")
        with transaction(self.session_factory) as session:
            link = session.get(SeniorFamilyLink, (senior_id, family_member_id), with_for_update=True)
            if link is None:
                raise AuthorizationError("尚未建立留言對象連結")
            if not link.can_use_messages and changes and any(changes.values()):
                raise AuthorizationError("留言分享關閉時只能撤回同意")
            rows = self._message_consents(session, senior_id, family_member_id)
            if changes is not None:
                own = rows.get(user.role)
                if own is None:
                    own = MessageDataConsent(senior_id=senior_id, family_member_id=family_member_id,
                                             participant_role=user.role)
                    session.add(own)
                    rows[user.role] = own
                now = utc_now()
                if "input_timing" in changes:
                    if changes["input_timing"] and not own.input_timing:
                        own.timing_since = now
                    if not changes["input_timing"]:
                        own.timing_since = None
                        session.execute(update(Message).where(
                            Message.senior_id == senior_id, Message.family_member_id == family_member_id,
                            Message.input_started_at.is_not(None),
                        ).values(input_started_at=None, input_duration_ms=None, input_method="unknown"))
                for key in self.MESSAGE_CONSENT_PURPOSES:
                    if key in changes:
                        setattr(own, key, changes[key])
                own.updated_at = now
                if any(value is False for value in changes.values()):
                    self._delete_conversation_profile(session, senior_id, family_member_id)
                session.flush()
            status = self._message_consent_status(rows, user.role)
            if not link.can_use_messages:
                status["effective"] = dict.fromkeys(self.MESSAGE_CONSENT_PURPOSES, False)
            return status

    @staticmethod
    def _delete_conversation_profile(session, senior_id, family_member_id):
        profile = session.get(ConversationProfile, (senior_id, family_member_id))
        if profile is not None:
            session.delete(profile)

    def conversation_profile(self, user: AuthUser, senior_id: int, family_member_id: int, *,
                             recompute: bool = False) -> dict[str, Any]:
        self.authorize_message_participant(user, senior_id, family_member_id)
        with transaction(self.session_factory) as session:
            self._lock_message_link(session, senior_id, family_member_id)
            rows = self._message_consents(session, senior_id, family_member_id)
            effective = self._message_consent_status(rows, user.role)["effective"]
            if not (effective["history_retrieval"] and effective["personalization_analysis"]):
                raise AuthorizationError("雙方皆須同意歷史檢索與個人化分析")
            pair = (senior_id, family_member_id)
            profile = session.get(ConversationProfile, pair)
            if recompute:
                messages = list(session.scalars(select(Message).where(
                    Message.senior_id == senior_id, Message.family_member_id == family_member_id,
                ).order_by(Message.created_at, Message.id)))
                values = analyze(messages, timing_allowed=effective["input_timing"],
                                 include_unknown=effective["unknown_supplement"])
                if profile is None:
                    profile = ConversationProfile(senior_id=senior_id, family_member_id=family_member_id)
                    session.add(profile)
                for key, value in values.items():
                    setattr(profile, key, value)
                profile.analyzed_at = utc_now()
                session.flush()
            if profile is None:
                raise NotFoundError("尚無此段對話的分析結果")
            return model_dict(profile)

    def reply_preview_context(self, user: AuthUser, senior_id: int, family_member_id: int, message_id: int,
                              *, recent: int, examples: int, search: int,
                              expected_token=None) -> dict[str, Any]:
        if user.role != "family" or user.profile_id != family_member_id:
            raise AuthorizationError("只有這段對話中的家屬可以預覽回覆")
        with transaction(self.session_factory) as session:
            self._lock_message_link(session, senior_id, family_member_id)
            consents = self._message_consents(session, senior_id, family_member_id)
            effective = self._message_consent_status(consents, user.role)["effective"]
            if not all(effective[key] for key in ("history_retrieval", "personalization_analysis", "reply_preview")):
                raise AuthorizationError("雙方須同意歷史檢索、個人化及模型回覆預覽")
            profile = session.get(ConversationProfile, (senior_id, family_member_id))
            token = (
                consents["senior"].updated_at, consents["family"].updated_at,
                profile.analyzed_at if profile is not None else None,
            )
            if expected_token is not None:
                if expected_token != token:
                    raise ConflictError("回覆預覽期間授權或分析資料已變更，請重新預覽")
                return {}

            current = session.get(Message, message_id)
            if (current is None or current.sender_role != "senior"
                    or (current.senior_id, current.family_member_id) != (senior_id, family_member_id)
                    or current.source not in {"human", "template"}):
                raise NotFoundError("找不到可預覽的長者留言")
            if current.source == "template" and current.content != "我需要協助，請來幫我。":
                raise NotFoundError("找不到可預覽的長者留言")
            context = {"current": model_dict(current), "profile": model_dict(profile) if profile else None,
                       "token": token, "recent": [], "older": [], "examples_max": examples}
            if current.source == "template":
                return context
            query = select(Message).where(
                Message.senior_id == senior_id, Message.family_member_id == family_member_id,
                tuple_(Message.created_at, Message.id) < (current.created_at, current.id),
            ).order_by(Message.created_at.desc(), Message.id.desc())
            latest = list(session.scalars(query.where(Message.source == "human").limit(recent)))
            context["recent"] = [model_dict(row) for row in reversed(latest)]
            if examples:
                if latest:
                    earliest = latest[-1]
                    query = query.where(tuple_(Message.created_at, Message.id) < (earliest.created_at, earliest.id))
                context["older"] = [model_dict(row) for row in reversed(list(session.scalars(query.limit(search))))]
            return context

    def create_message(self, payload: dict[str, Any], *, submitted_by: AuthUser | None = None) -> dict[str, Any]:
        source = "unknown"
        if submitted_by is not None:
            self._verify_message_submitter(payload, submitted_by)
            source = "human"  # Authenticated submission, not attestation of authorship.
        return self._persist_message(payload, source=source)

    def create_generated_message(self, payload: dict[str, Any], *,
                                 approved_by: AuthUser | None = None) -> dict[str, Any]:
        """Internal persistence for future trusted generators. No public route invokes it."""
        if approved_by is not None:
            self._verify_message_submitter(payload, approved_by)
        if payload.get("template_key") is not None:
            raise ValueError("AI 來源不能使用固定範本入口")
        return self._persist_message(payload, source="ai_assisted" if approved_by else "ai_generated")

    def _verify_message_submitter(self, payload, user):
        if payload["sender_role"] != user.role:
            raise AuthorizationError("留言的 sender_role 必須符合目前登入身分")
        self.authorize_message_participant(user, payload["senior_id"], payload["family_member_id"])

    def _persist_message(self, payload: dict[str, Any], *, source: str) -> dict[str, Any]:
        values = payload.copy()
        senior_id, family_id = values["senior_id"], values["family_member_id"]
        template = values.pop("template_key", None)
        values["source"] = source
        if template == "family_help":
            if values["sender_role"] != "senior":
                raise AuthorizationError("只有長者可以使用求助留言範本")
            values.update(content="我需要協助，請來幫我。", source="template")
        started = values.pop("input_started_at", None)
        duration = values.pop("input_duration_ms", None)
        method = values.pop("input_method", "unknown")
        with transaction(self.session_factory) as session:
            self._lock_message_link(session, senior_id, family_id)
            reply_id = values.get("reply_to_message_id")
            if reply_id is not None:
                reply = session.get(Message, reply_id)
                if reply is None or (reply.senior_id, reply.family_member_id) != (senior_id, family_id):
                    raise ConflictError("引用的留言必須屬於同一段對話")
            if values["source"] in {"human", "unknown"} and started is not None and duration is not None:
                rows = self._message_consents(session, senior_id, family_id)
                effective = self._message_consent_status(rows, values["sender_role"])["effective"]
                if effective["input_timing"] and all(row.timing_since is not None for row in rows.values()):
                    now = utc_now()
                    earliest = max(row.timing_since.replace(tzinfo=timezone.utc)
                                   if row.timing_since.tzinfo is None else row.timing_since
                                   for row in rows.values() if row.timing_since is not None)
                    if earliest <= started <= now and duration <= (now - started).total_seconds() * 1000:
                        values.update(input_started_at=started, input_duration_ms=duration, input_method=method)
            message = Message(**values)
            session.add(message)
            session.flush()
            if settings.persona_agent_enabled and message.source == "human" and message.sender_role == "family":
                agent_state = session.get(PersonaAgentState, (senior_id, family_id))
                if agent_state and agent_state.status == "human_required":
                    agent_state.status = "human_active"
            if message.source == "human" and message.sender_role == "senior":
                from app.chat_safety import ChatTriage, triage_chat_emergency
                triage = triage_chat_emergency(message.content)
                if triage == ChatTriage.IMMEDIATE or (
                        triage == ChatTriage.NEEDS_HUMAN and settings.persona_agent_enabled):
                    from app.persona_agent_store import PersonaAgentStore
                    PersonaAgentStore.hold_for_human(
                        session, (senior_id, family_id), required=triage == ChatTriage.NEEDS_HUMAN)
                if triage == ChatTriage.IMMEDIATE:
                    self._record_check_in(session, {
                        "senior_id": senior_id, "status": "need_help", "help_type": "emergency",
                        "note": "長者留言出現緊急求助訊號，請立即確認長者狀況。",
                    }, suppress_duplicate=True)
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
            target = self._require(session, Message, message_id)
            senior_id = target.senior_id
            family_member_id = target.family_member_id
        self.authorize_message_participant(user, senior_id, family_member_id)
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

    def summary_visibility(self, user: AuthUser, senior_id: int) -> dict[str, bool]:
        if user.role == "senior":
            return {key: True for key in ("health", "schedule", "life_status", "safety", "alerts", "messages")}
        with transaction(self.session_factory) as session:
            link = self._require_link(session, senior_id, user.profile_id)
            return {
                "health": link.can_view_health,
                "schedule": link.can_view_schedule,
                "life_status": link.can_view_life_status,
                "safety": link.can_view_safety_status,
                "alerts": link.can_receive_alerts,
                "messages": link.can_use_messages,
            }

    @staticmethod
    def _availability(available: bool, has_data: bool = False) -> dict[str, Any]:
        return {
            "available": available,
            "has_data": has_data if available else None,
            "reason": None if available else "permission_required",
        }

    def _aggregate_summary_days(
        self,
        session: Session,
        senior_id: int,
        start_date: date,
        end_date: date,
        cutoff: datetime,
        visibility: dict[str, bool],
    ) -> dict[date, dict[str, Any]]:
        dates = [start_date + timedelta(days=index) for index in range((end_date - start_date).days + 1)]
        days: dict[date, dict[str, Any]] = {}
        for day_date in dates:
            days[day_date] = {
                "date": day_date,
                "availability": {
                    key: self._availability(visibility[key]) for key in visibility
                },
                "medication_total": 0 if visibility["health"] else None,
                "medication_taken": 0 if visibility["health"] else None,
                "medication_pending": 0 if visibility["health"] else None,
                "medication_snoozed": 0 if visibility["health"] else None,
                "medication_missed": 0 if visibility["health"] else None,
                "medication_skipped": 0 if visibility["health"] else None,
                "medication_adherence_rate": None,
                "reminder_total": 0 if visibility["schedule"] else None,
                "reminder_completed": 0 if visibility["schedule"] else None,
                "reminder_pending": 0 if visibility["schedule"] else None,
                "reminder_snoozed": 0 if visibility["schedule"] else None,
                "reminder_missed": 0 if visibility["schedule"] else None,
                "reminder_completion_rate": None,
                "hydration_total_ml": None,
                "meals_finished": None,
                "meals_partial": None,
                "meals_skipped": None,
                "sleep_hours": None,
                "discomfort_max_level": None,
                "latest_check_in_status": None,
                "latest_check_in": None,
                "check_in_count": 0 if visibility["safety"] else None,
                "need_help_count": 0 if visibility["safety"] else None,
                "alerts_created": 0 if visibility["alerts"] else None,
                "critical_alerts_created": 0 if visibility["alerts"] else None,
                "latest_activity_at": None,
            }

        if visibility["health"]:
            local_date = cast(func.timezone(settings.app_timezone, MedicationRecord.scheduled_at), Date).label("local_date")
            rows = session.execute(
                select(local_date, MedicationRecord.status, func.count(MedicationRecord.id), func.max(MedicationRecord.updated_at))
                .where(
                    MedicationRecord.senior_id == senior_id,
                    MedicationRecord.scheduled_at <= cutoff,
                    local_date.between(start_date, end_date),
                )
                .group_by(local_date, MedicationRecord.status)
            ).all()
            for local_day, status_value, count, activity_at in rows:
                item = days[local_day]
                item["availability"]["health"]["has_data"] = True
                item["medication_total"] += count
                item[f"medication_{status_value}"] += count
                item["latest_activity_at"] = max(filter(None, (item["latest_activity_at"], activity_at)), default=None)

        if visibility["schedule"]:
            local_date = cast(func.timezone(settings.app_timezone, Reminder.scheduled_at), Date).label("local_date")
            rows = session.execute(
                select(local_date, Reminder.status, func.count(Reminder.id), func.max(Reminder.updated_at))
                .where(
                    Reminder.senior_id == senior_id,
                    Reminder.pickup_batch_id.is_(None),
                    Reminder.scheduled_at <= cutoff,
                    Reminder.status != "cancelled",
                    local_date.between(start_date, end_date),
                )
                .group_by(local_date, Reminder.status)
            ).all()
            for local_day, status_value, count, activity_at in rows:
                item = days[local_day]
                item["availability"]["schedule"]["has_data"] = True
                item["reminder_total"] += count
                item[f"reminder_{status_value}"] += count
                item["latest_activity_at"] = max(filter(None, (item["latest_activity_at"], activity_at)), default=None)

        if visibility["life_status"]:
            local_date = cast(func.timezone(settings.app_timezone, LifeStatus.recorded_at), Date).label("local_date")
            rows = session.execute(
                select(local_date, LifeStatus.category, LifeStatus.amount_ml, LifeStatus.meal_status, LifeStatus.sleep_hours, LifeStatus.discomfort_level, LifeStatus.recorded_at)
                .where(LifeStatus.senior_id == senior_id, local_date.between(start_date, end_date))
                .order_by(local_date, LifeStatus.recorded_at)
            ).all()
            for row in rows:
                item = days[row.local_date]
                item["availability"]["life_status"]["has_data"] = True
                if row.category == "hydration":
                    item["hydration_total_ml"] = (item["hydration_total_ml"] or 0) + int(row.amount_ml)
                elif row.category == "meal":
                    for field in ("meals_finished", "meals_partial", "meals_skipped"):
                        if item[field] is None:
                            item[field] = 0
                    item[f"meals_{row.meal_status}"] += 1
                elif row.category == "sleep":
                    item["sleep_hours"] = float(row.sleep_hours)
                elif row.category == "discomfort":
                    current = item["discomfort_max_level"]
                    item["discomfort_max_level"] = max(current, row.discomfort_level) if current is not None else row.discomfort_level
                item["latest_activity_at"] = max(filter(None, (item["latest_activity_at"], row.recorded_at)), default=None)

        if visibility["safety"]:
            local_date = cast(func.timezone(settings.app_timezone, CheckIn.checked_at), Date).label("local_date")
            rows = session.scalars(
                select(CheckIn)
                .where(CheckIn.senior_id == senior_id, local_date.between(start_date, end_date))
                .order_by(CheckIn.checked_at)
            ).all()
            for check_in in rows:
                local_day = check_in.checked_at.astimezone(ZoneInfo(settings.app_timezone)).date()
                item = days[local_day]
                item["availability"]["safety"]["has_data"] = True
                item["check_in_count"] += 1
                if check_in.status == "need_help":
                    item["need_help_count"] += 1
                item["latest_check_in_status"] = check_in.status
                item["latest_check_in"] = model_dict(check_in)
                item["latest_activity_at"] = max(filter(None, (item["latest_activity_at"], check_in.checked_at)), default=None)

        if visibility["alerts"]:
            local_date = cast(func.timezone(settings.app_timezone, Alert.created_at), Date).label("local_date")
            rows = session.execute(
                select(local_date, func.count(Alert.id), func.count(Alert.id).filter(Alert.severity == "critical"), func.max(Alert.created_at))
                .where(Alert.senior_id == senior_id, local_date.between(start_date, end_date))
                .group_by(local_date)
            ).all()
            for local_day, count, critical_count, activity_at in rows:
                item = days[local_day]
                item["availability"]["alerts"]["has_data"] = True
                item["alerts_created"] = count
                item["critical_alerts_created"] = critical_count
                item["latest_activity_at"] = max(filter(None, (item["latest_activity_at"], activity_at)), default=None)

        for item in days.values():
            if visibility["health"] and item["medication_total"]:
                item["medication_adherence_rate"] = round(item["medication_taken"] / item["medication_total"] * 100, 1)
            if visibility["schedule"] and item["reminder_total"]:
                item["reminder_completion_rate"] = round(item["reminder_completed"] / item["reminder_total"] * 100, 1)
        return days

    def _summary_cutoff(self, end_date: date, now: datetime) -> datetime:
        local_today = now.astimezone(ZoneInfo(settings.app_timezone)).date()
        if end_date >= local_today:
            return now
        local_end = datetime.combine(end_date + timedelta(days=1), time.min, ZoneInfo(settings.app_timezone))
        return local_end.astimezone(timezone.utc) - timedelta(microseconds=1)

    def daily_summary(
        self, senior_id: int, target_date: date, visibility: dict[str, bool] | None = None
    ) -> dict[str, Any]:
        permissions = visibility or {key: True for key in ("health", "schedule", "life_status", "safety", "alerts", "messages")}
        now = utc_now()
        with transaction(self.session_factory) as session:
            senior = self._require(session, Senior, senior_id)
            item = self._aggregate_summary_days(session, senior_id, target_date, target_date, self._summary_cutoff(target_date, now), permissions)[target_date]
            if permissions["alerts"]:
                open_alerts, critical_alerts = session.execute(
                    select(func.count(Alert.id), func.count(Alert.id).filter(Alert.severity == "critical"))
                    .where(Alert.senior_id == senior_id, Alert.status != "resolved")
                ).one()
            else:
                open_alerts = critical_alerts = None
            if permissions["messages"]:
                unread_messages, latest_message_at = session.execute(
                    select(func.count(Message.id).filter(Message.sender_role == "family", Message.read_at.is_(None)), func.max(Message.created_at))
                    .where(Message.senior_id == senior_id)
                ).one()
                item["availability"]["messages"]["has_data"] = bool(latest_message_at)
                item["latest_activity_at"] = max(filter(None, (item["latest_activity_at"], latest_message_at)), default=None)
            else:
                unread_messages = None
            return {
                **item,
                "senior": model_dict(senior),
                "start_date": target_date,
                "end_date": target_date,
                "timezone": settings.app_timezone,
                "generated_at": now,
                "open_alerts": open_alerts,
                "critical_alerts": critical_alerts,
                "unread_family_messages": unread_messages,
            }

    def weekly_trend(
        self, senior_id: int, end_date: date | None = None, visibility: dict[str, bool] | None = None
    ) -> dict[str, Any]:
        now = utc_now()
        trend_end = end_date or now.astimezone(ZoneInfo(settings.app_timezone)).date()
        trend_start = trend_end - timedelta(days=6)
        permissions = visibility or {key: True for key in ("health", "schedule", "life_status", "safety", "alerts", "messages")}
        with transaction(self.session_factory) as session:
            senior = self._require(session, Senior, senior_id)
            days = self._aggregate_summary_days(session, senior_id, trend_start, trend_end, self._summary_cutoff(trend_end, now), permissions)
            senior_result = model_dict(senior)

        day_values = list(days.values())
        med_total = sum(item["medication_total"] or 0 for item in day_values)
        med_taken = sum(item["medication_taken"] or 0 for item in day_values)
        reminder_total = sum(item["reminder_total"] or 0 for item in day_values)
        reminder_completed = sum(item["reminder_completed"] or 0 for item in day_values)
        hydration_values = [item["hydration_total_ml"] for item in day_values if item["hydration_total_ml"] is not None]
        sleep_values = [item["sleep_hours"] for item in day_values if item["sleep_hours"] is not None]
        availability = {
            key: self._availability(permissions[key], any(item["availability"][key]["has_data"] is True for item in day_values))
            for key in permissions
        }
        return {
            "senior": senior_result,
            "start_date": trend_start,
            "end_date": trend_end,
            "timezone": settings.app_timezone,
            "generated_at": now,
            "availability": availability,
            "days": day_values,
            "medication_adherence_rate": round(med_taken / med_total * 100, 1) if permissions["health"] and med_total else None,
            "reminder_completion_rate": round(reminder_completed / reminder_total * 100, 1) if permissions["schedule"] and reminder_total else None,
            "average_daily_hydration_ml": round(sum(hydration_values) / len(hydration_values), 1) if hydration_values else None,
            "average_sleep_hours": round(sum(sleep_values) / len(sleep_values), 1) if sleep_values else None,
            "sleep_reported_days": len(sleep_values) if permissions["life_status"] else None,
            "check_in_days": sum(1 for item in day_values if item["check_in_count"]) if permissions["safety"] else None,
            "alerts_created": sum(item["alerts_created"] or 0 for item in day_values) if permissions["alerts"] else None,
            "critical_alerts_created": sum(item["critical_alerts_created"] or 0 for item in day_values) if permissions["alerts"] else None,
        }
