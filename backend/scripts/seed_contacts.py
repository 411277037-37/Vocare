"""Explicit development setup only; no startup hook creates fictional contacts."""
from sqlalchemy import func, select
from app.config import settings
from app.database import transaction
from app.models import SeniorContact, UserAccount
from app.contact_schemas import normalize_phone


def ensure_demo_contacts(service):
    if settings.app_env != "development":
        raise RuntimeError("Demo 聯絡人只能在 development 明確建立")
    with transaction(service.session_factory) as session:
        senior = session.scalar(select(UserAccount).where(UserAccount.email == "senior@vocare.demo"))
        family = session.scalar(select(UserAccount).where(UserAccount.email == "family@vocare.demo"))
        if not senior or not family:
            return
        session.execute(select(func.pg_advisory_xact_lock(9009, senior.senior_id)))
        # Includes inactive rows: repeated setup never restores removed contacts.
        if session.scalar(select(SeniorContact.id).where(SeniorContact.senior_id == senior.senior_id).limit(1)):
            return
        for order, (name, relationship, phone, initials, account_id) in enumerate([
            ("小美", "女兒", "0912-345-678", "美", family.id),
            ("志明", "兒子", "0922-123-456", "志", None),
            ("林小姐", "照護聯絡人", "07-123-4567", "林", None),
        ]):
            session.add(SeniorContact(senior_id=senior.senior_id, family_account_id=account_id, name=name, relationship=relationship, phone=normalize_phone(phone), initials=initials, is_favorite=order == 0, display_order=order, created_by_account_id=senior.id))
