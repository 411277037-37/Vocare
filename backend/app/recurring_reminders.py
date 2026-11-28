"""Materialize the next daily/weekly occurrence into the existing web reminders."""
from datetime import timedelta
from zoneinfo import ZoneInfo
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from app.models import Reminder, ReminderSeries


def materialize_recurring_reminders(session, now):
    series = session.scalars(select(ReminderSeries).where(
        ReminderSeries.active.is_(True), ReminderSeries.next_at <= now,
    ).with_for_update(skip_locked=True)).all()
    for item in series:
        occurrence = item.next_at
        # If the server was off for several days, retain the most recent due
        # occurrence without flooding the family view with old notifications.
        step = timedelta(days=1 if item.recurrence == 'daily' else 7)
        next_at = occurrence.astimezone(ZoneInfo('Asia/Taipei')) + step
        while next_at <= now:
            occurrence, next_at = next_at, next_at + step
        session.execute(insert(Reminder).values(
            senior_id=item.senior_id, reminder_type='other', title=item.title,
            scheduled_at=occurrence, status='pending', series_id=item.id,
        ).on_conflict_do_nothing(constraint='uq_reminders_series_occurrence'))
        item.next_at = next_at
