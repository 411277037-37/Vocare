"""Eligibility and lifecycle shared by batch management and the reminder worker."""
from sqlalchemy import select, update

from app.models import (
    Prescription, PrescriptionPickupBatch as Batch, Reminder, ReminderNotification,
    SeniorFamilyLink, UserAccount,
)

ACTIVE = ("pending", "snoozed")
PICKUP_PENDING = ("not_collected", "partially_collected")


def creator_eligible():
    has_health_access = select(SeniorFamilyLink.senior_id).where(
        SeniorFamilyLink.senior_id == Prescription.senior_id,
        SeniorFamilyLink.family_member_id == UserAccount.family_member_id,
        SeniorFamilyLink.can_view_health.is_(True),
    ).correlate(Prescription, UserAccount).exists()
    return select(UserAccount.id).where(
        UserAccount.id == Prescription.created_by,
        UserAccount.is_active.is_(True),
        ((UserAccount.role == "senior") & (UserAccount.senior_id == Prescription.senior_id))
        | ((UserAccount.role == "family") & has_health_access),
    ).correlate(Prescription).exists()


def visible_to_family(account_id):
    return select(Batch.id).join(Prescription, Batch.prescription_id == Prescription.id).where(
        Batch.id == Reminder.pickup_batch_id, Prescription.senior_id == Reminder.senior_id,
        Prescription.created_by == account_id, creator_eligible(),
    ).correlate(Reminder).exists()


def eligible_batch(session, reminder):
    return session.scalar(select(Batch).join(Prescription, Batch.prescription_id == Prescription.id).where(
        Batch.id == reminder.pickup_batch_id, Prescription.senior_id == reminder.senior_id,
        Batch.status.in_(PICKUP_PENDING), Batch.confirmed_by.is_not(None), creator_eligible(),
    ))


def active_reminder(session, batch_id):
    return session.scalar(select(Reminder).where(
        Reminder.pickup_batch_id == batch_id, Reminder.status.in_(ACTIVE),
    ).with_for_update())


def cancel(session, reminder, now):
    reminder.status = "cancelled"
    reminder.snoozed_until = None
    session.execute(update(ReminderNotification).where(
        ReminderNotification.reminder_id == reminder.id,
        ReminderNotification.action == "notified",
    ).values(action="skipped", action_at=now, snoozed_until=None))


def in_window(batch, at, zone):
    return batch.window_start <= at.astimezone(zone).date() <= batch.window_end


def reminder_summary(reminder, zone):
    if reminder is None:
        return None
    original = reminder.scheduled_at.astimezone(zone)
    return {
        "id": reminder.id,
        "status": reminder.status,
        "reminder_date": original.date().isoformat(),
        "reminder_time": original.strftime("%H:%M"),
        "snoozed_until": reminder.snoozed_until,
        "timezone": zone.key,
    }
