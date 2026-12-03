"""Read-only data for the 今日總覽 page. Only what the system actually records."""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.health.storage import HealthObservationStore
from app.memory.storage import MemoryStore
from app.reminders.storage import ReminderStore

from .storage import PhotoStore
from .reminders import reminder_details


HEALTH_LABELS = {
    "sleep": "睡眠", "dizziness": "頭暈", "medication": "用藥", "mobility": "行動",
    "pain": "疼痛", "mood": "心情", "appetite": "食慾", "hydration": "喝水",
    "swallowing": "吞嚥", "respiratory": "呼吸", "cardiovascular": "心血管",
    "appointment": "回診", "general": "身體",
}
STATE_LABELS = {
    "present": "提到", "uncertain": "不確定", "absent": "沒有",
    "resolved": "已好轉", "scheduled": "已安排",
}
REMINDER_DAYS = 7
HEALTH_DAYS = 14
APP_TIMEZONE = ZoneInfo("Asia/Taipei")


def _day_label(moment: datetime, today: datetime) -> str:
    days = (moment.date() - today.date()).days
    if days == 0:
        return "今天"
    if days == 1:
        return "明天"
    if days == 2:
        return "後天"
    return f"{moment.month}月{moment.day}日"


def _plain(content: str) -> str:
    # Stored memory text is third person (「使用者膝蓋痠」); read it back plainly.
    text = content.strip()
    return text.removeprefix("使用者").lstrip("，, ") or text


def today_overview(store: PhotoStore, *, now: datetime | None = None) -> dict:
    now = now if now is not None else datetime.now(APP_TIMEZONE)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    # The browser clock and reminder parser both use Taipei, regardless of
    # the server's local timezone. Keep calendar boundaries consistent too.
    now = now.astimezone(APP_TIMEZONE)
    start_of_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    until = start_of_day + timedelta(days=REMINDER_DAYS + 1)

    reminders = []
    reminder_db = store.data_dir / "reminders.db"
    if reminder_db.exists():   # do not create a database just to read it
        for reminder in ReminderStore(reminder_db).list_window(start_of_day, until):
            moment = datetime.fromisoformat(reminder.remind_at).astimezone(now.tzinfo)
            if start_of_day <= moment < until:
                reminders.append({
                    **reminder_details(reminder),
                    # Keep the stored schedule for optimistic-concurrency checks.
                    # Only the display fields below use local time.
                    "id": reminder.id, "title": reminder.title, "remind_at": reminder.remind_at,
                    "time": moment.strftime("%H:%M"), "day": _day_label(moment, now),
                    "today": moment.date() == now.date(), "medication": "藥" in reminder.title,
                })

    health = [{
        "category": item.category, "label": HEALTH_LABELS.get(item.category, "身體"),
        "content": _plain(item.content), "state": STATE_LABELS.get(item.state, ""),
        "day": _day_label(datetime.fromisoformat(item.observed_at).astimezone(now.tzinfo), now),
    } for item in HealthObservationStore(store.db_path).list_recent(now=now, days=HEALTH_DAYS)]
    health_counts = {}
    for item in health:
        health_counts[item["category"]] = health_counts.get(item["category"], 0) + 1

    photos = store.list()
    # A long-running service may not have swept expired rows yet. Keep this
    # read-only and count unexpired records of every sensitivity, as before.
    memories = len(MemoryStore(store.db_path).retrieve_active(excluded_sensitive=(), now=now))
    return {
        "now": now.isoformat(),
        "reminders": reminders,
        "today_reminders": sum(item["today"] and item["can_complete"] for item in reminders),
        "today_medication": sum(item["today"] and item["medication"] and item["can_complete"] for item in reminders),
        "health": health[:6], "health_count": len(health), "health_days": HEALTH_DAYS,
        "health_topics": [{"category": category, "label": HEALTH_LABELS.get(category, "身體"), "count": count}
                          for category, count in health_counts.items()],
        "memory_count": memories,
        "photo_count": len(photos), "story_count": sum(photo["story_count"] for photo in photos),
        "recent_photos": [{"id": photo["id"], "title": photo["title"], "thumb_url": photo["thumb_url"]}
                          for photo in photos[:3]],
    }
