"""PostgreSQL contact management and a deliberately provider-free Demo state machine."""
from sqlalchemy import select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.database import transaction
from app.models import CallRecord, FamilyMember, SeniorContact, SeniorFamilyLink, UserAccount, model_dict
from app.services import AuthorizationError, ConflictError, NotFoundError, utc_now
from app.contact_schemas import normalize_phone


class ContactCalls:
    def __init__(self, service):
        self.service = service
        self.session_factory = service.session_factory

    def authorize(self, user, senior_id, resource):
        self.service.authorize_senior_access(user, senior_id, "messages", "messages", resource)

    def audit(self, user, senior_id, resource, action="view"):
        # Reuse the messages permission/audit category and its five-minute dedupe.
        # Only resource IDs are recorded; never names, phone numbers or payloads.
        self.service.record_data_access(user, senior_id, "messages", action=action, resource_identifier=resource)

    @staticmethod
    def require(session, model, item_id):
        item = session.get(model, item_id)
        if item is None:
            raise NotFoundError("找不到指定的聯絡人或通話紀錄")
        return item

    @staticmethod
    def validate_family(session, senior_id, account_id):
        if account_id is None:
            return
        account = session.get(UserAccount, account_id)
        if not account or account.role != "family" or not account.is_active or not session.get(SeniorFamilyLink, (senior_id, account.family_member_id)):
            raise AuthorizationError("只能連結此長者已綁定的有效家屬帳號")

    @staticmethod
    def match_family(session, senior_id, values):
        accounts = session.execute(select(UserAccount, FamilyMember).join(FamilyMember, UserAccount.family_member_id == FamilyMember.id).join(SeniorFamilyLink, SeniorFamilyLink.family_member_id == FamilyMember.id).where(SeniorFamilyLink.senior_id == senior_id, UserAccount.is_active.is_(True))).all()
        matches = []
        for account, family in accounts:
            try:
                same_phone = family.phone and normalize_phone(family.phone) == values["phone"]
            except ValueError:
                same_phone = False
            if same_phone or (family.name == values["name"] and family.relationship_label == values["relationship"]):
                matches.append(account.id)
        return matches[0] if len(matches) == 1 else None

    def contacts(self, user, senior_id, include_inactive=False):
        self.authorize(user, senior_id, "contacts")
        with transaction(self.session_factory) as session:
            query = select(SeniorContact).where(SeniorContact.senior_id == senior_id)
            if not include_inactive:
                query = query.where(SeniorContact.is_active.is_(True))
            rows = session.scalars(query.order_by(SeniorContact.is_favorite.desc(), SeniorContact.display_order, SeniorContact.id)).all()
            result = [model_dict(row) for row in rows]
        self.audit(user, senior_id, "contacts")
        return result

    def create_contact(self, user, senior_id, values):
        self.authorize(user, senior_id, "contacts")
        values = dict(values)
        try:
            with transaction(self.session_factory) as session:
                if values.get("family_account_id") is None:
                    values["family_account_id"] = self.match_family(session, senior_id, values)
                self.validate_family(session, senior_id, values["family_account_id"])
                values["initials"] = values.get("initials") or values["name"][:1]
                row = SeniorContact(**values, senior_id=senior_id, created_by_account_id=user.account_id)
                session.add(row)
                session.flush()
                result = model_dict(row)
        except IntegrityError:
            raise ConflictError("這位有效聯絡人已存在") from None
        except SQLAlchemyError:
            # DB driver exceptions may embed bound phone values. Suppress their
            # context before the shared HTTP error logger receives the failure.
            raise RuntimeError("聯絡資料儲存失敗，請稍後重試") from None
        self.audit(user, senior_id, f"contacts/{result['id']}", "update")
        return result

    def update_contact(self, user, contact_id, values):
        with transaction(self.session_factory) as session:
            senior_id = self.require(session, SeniorContact, contact_id).senior_id
        self.authorize(user, senior_id, f"contacts/{contact_id}")
        try:
            with transaction(self.session_factory) as session:
                row = session.scalar(select(SeniorContact).where(SeniorContact.id == contact_id).with_for_update())
                if "family_account_id" in values:
                    self.validate_family(session, senior_id, values["family_account_id"])
                for key, value in values.items():
                    setattr(row, key, value)
                if not row.initials:
                    row.initials = row.name[:1]
                session.flush()
                result = model_dict(row)
        except IntegrityError:
            raise ConflictError("這位有效聯絡人已存在") from None
        except SQLAlchemyError:
            # DB driver exceptions may embed bound phone values. Suppress their
            # context before the shared HTTP error logger receives the failure.
            raise RuntimeError("聯絡資料儲存失敗，請稍後重試") from None
        self.audit(user, senior_id, f"contacts/{contact_id}", "update")
        return result

    def create_call(self, user, senior_id, payload):
        self.authorize(user, senior_id, "call-records")
        values = dict(payload)
        values.pop("emergency_confirmed")
        values["idempotency_key"] = str(values["idempotency_key"])
        with transaction(self.session_factory) as session:
            existing = session.scalar(select(CallRecord).where(CallRecord.initiated_by_account_id == user.account_id, CallRecord.idempotency_key == values["idempotency_key"]))
            if existing is None:
                if values["contact_id"] is not None:
                    contact = self.require(session, SeniorContact, values["contact_id"])
                    if contact.senior_id != senior_id:
                        raise AuthorizationError("不能撥打其他長者的聯絡人")
                    if not contact.is_active:
                        raise ConflictError("這位聯絡人已停用")
                    name, relationship = contact.name, contact.relationship
                else:
                    name, relationship = "119", "系統緊急選項"
                session.execute(insert(CallRecord).values(**values, senior_id=senior_id, initiated_by_account_id=user.account_id, name_snapshot=name, relationship_snapshot=relationship, is_demo=True).on_conflict_do_nothing(constraint="uq_call_idempotency"))
                existing = session.scalar(select(CallRecord).where(CallRecord.initiated_by_account_id == user.account_id, CallRecord.idempotency_key == values["idempotency_key"]))
            if existing.senior_id != senior_id or any(getattr(existing, key) != values[key] for key in ("contact_id", "system_target", "source")):
                raise ConflictError("冪等識別碼已用於不同通話")
            result = model_dict(existing)
        self.audit(user, senior_id, f"call-records/{result['id']}", "update")
        return result

    def update_call(self, user, call_id, payload):
        with transaction(self.session_factory) as session:
            senior_id = self.require(session, CallRecord, call_id).senior_id
        self.authorize(user, senior_id, f"call-records/{call_id}")
        transitions = {
            "initiated": {"ringing", "cancelled", "failed"},
            "ringing": {"connected", "cancelled", "failed"},
            "connected": {"ended", "failed"},
            "ended": set(), "cancelled": set(), "failed": set(),
        }
        with transaction(self.session_factory) as session:
            row = session.scalar(select(CallRecord).where(CallRecord.id == call_id).with_for_update())
            if row.initiated_by_account_id != user.account_id:
                raise AuthorizationError("只能更新自己發起的 Demo 通話")
            status = payload["status"]
            if status != row.status:
                if status not in transitions[row.status]:
                    raise ConflictError("不允許此通話狀態轉換")
                now = utc_now()
                row.status = status
                if status == "ringing": row.ringing_at = now
                if status == "connected": row.connected_at = now
                if status in {"ended", "cancelled", "failed"}:
                    row.ended_at = now
                    row.duration_seconds = max(0, int((now - row.connected_at).total_seconds())) if row.connected_at else 0
                row.failure_code = payload.get("failure_code")
                session.flush()
            result = model_dict(row)
        self.audit(user, senior_id, f"call-records/{call_id}", "update")
        return result

    def calls(self, user, senior_id, limit=20, before_id=None):
        self.authorize(user, senior_id, "call-records")
        with transaction(self.session_factory) as session:
            query = select(CallRecord).where(CallRecord.senior_id == senior_id)
            if before_id is not None:
                cursor = session.scalar(select(CallRecord).where(CallRecord.id == before_id, CallRecord.senior_id == senior_id))
                if cursor is None:
                    raise NotFoundError("找不到通話分頁游標")
                query = query.where(tuple_(CallRecord.created_at, CallRecord.id) < tuple_(cursor.created_at, cursor.id))
            result = [model_dict(row) for row in session.scalars(query.order_by(CallRecord.created_at.desc(), CallRecord.id.desc()).limit(limit))]
        self.audit(user, senior_id, "call-records")
        return result
