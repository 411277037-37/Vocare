"""Reminder presentation shared by the overview and the management list."""

from app.reminders.schemas import Reminder
from datetime import datetime, timezone


def reminder_details(reminder: Reminder) -> dict:
    if reminder.resolution == "snooze":
        label = "已延後，另有新提醒"
    elif reminder.resolution == "stop_series":
        label = "已停止重複"
    elif reminder.status == "cancelled":
        label = "已取消"
    elif reminder.resolved_at:
        label = "已完成"
    elif reminder.status == "completed":
        label = "已送出通知，待確認"
    elif reminder.status == "failed":
        label = "通知未送出"
    else:
        label = "等待提醒"
    return {
        **reminder.to_dict(), "state_label": label,
        "can_complete": reminder.status != "cancelled" and reminder.resolved_at is None,
        "can_cancel": reminder.status in {"active", "failed"} and reminder.resolved_at is None,
        "can_retry": reminder.status == "failed" and reminder.resolved_at is None,
        "can_edit": reminder.status in {"active", "failed"} and reminder.resolved_at is None,
        "can_snooze": reminder.status != "cancelled" and reminder.resolved_at is None and datetime.fromisoformat(reminder.remind_at) <= datetime.now(timezone.utc),
        "can_stop_series": reminder.recurrence_active and reminder.resolved_at is None,
        "recurrence_label": {"none":"單次", "daily":"每天", "weekly":"每週"}.get(reminder.recurrence, "單次") + ("（已停止）" if reminder.recurrence != "none" and not reminder.recurrence_active else ""),
    }
