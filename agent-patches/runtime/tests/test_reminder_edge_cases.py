"""Reminder intent, time and scheduler regressions with isolated databases."""

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.agent.decision import enforce_reminder_tool
from app.reminders.parser import (
    ReminderParseError, is_reminder_cancel_request, parse_reminder_request, parse_reminder_update,
    is_reminder_update_request, latest_named_day,
)
from app.reminders.scheduler import ReminderScheduler
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools

TZ = ZoneInfo("Asia/Taipei")
NOW = datetime(2026, 10, 3, 12, tzinfo=TZ)


@pytest.mark.parametrize("text,title", [
    ("明天早上九點提醒我取消訂房", "取消訂房"),
    ("明天09:00提醒我刪除舊檔案", "刪除舊檔案"),
    ("提醒我明天早上九點移除枯葉", "移除枯葉"),
])
def test_cancel_words_inside_a_new_reminder_task_do_not_cancel_reminders(tmp_path, text, title):
    assert not is_reminder_cancel_request(text)
    decision = {"use_memory": False, "use_health_state": False, "use_rag": False,
                "tool": "set_reminder", "reason": "dev"}
    assert enforce_reminder_tool(text, "action", decision)["tool"] == "set_reminder"
    store = ReminderStore(tmp_path / "reminders.db")
    result = asyncio.run(ReminderTools(store, now_provider=lambda: NOW).set_reminder(text))
    assert result.success and store.list()[0].title == title


@pytest.mark.parametrize("text", [
    "取消我明天九點的提醒", "把明天吃藥的提醒刪除", "不要再提醒我吃藥",
    "明天九點提醒我取消訂房，順便取消吃藥提醒", "取消明天九點提醒我吃藥",
])
def test_actual_reminder_cancellation_remains_blocked(text):
    assert is_reminder_cancel_request(text)
    assert is_reminder_update_request(text) is False


def test_direct_tools_cannot_create_or_reschedule_from_a_cancel_command(tmp_path):
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: NOW)
    original = asyncio.run(tools.set_reminder("明天早上九點提醒我澆花"))
    before = store.list()
    created = asyncio.run(tools.set_reminder("取消明天九點提醒我澆花"))
    updated = asyncio.run(tools.update_reminder("取消澆花提醒，改成十點"))
    assert original.success
    assert created.error == updated.error == "unsupported_cancel"
    assert store.list() == before


@pytest.mark.parametrize("clock", ["09:00", "00:15", "9：30"])
def test_explicit_clock_notation_does_not_inherit_old_evening_period(clock):
    current = datetime(2026, 10, 4, 20, tzinfo=TZ)
    parsed = parse_reminder_update(f"改成{clock}", current_remind_at=current, now=NOW)
    expected_hour, expected_minute = [int(part) for part in clock.replace("：", ":").split(":")]
    assert (parsed.remind_at.hour, parsed.remind_at.minute) == (expected_hour, expected_minute)


@pytest.mark.parametrize("clock", ["123:45", "09:001", "0123點"])
def test_invalid_time_cannot_be_parsed_as_a_valid_suffix(clock):
    with pytest.raises(ReminderParseError):
        parse_reminder_request(f"明天{clock}提醒我澆花", now=NOW)


@pytest.mark.parametrize("when", [
    "昨天早上九點", "前天下午三點", "大前天早上九點", "昨晚九點",
    "上週三早上九點", "上個禮拜一上午十點", "昨天", "上週三",
])
def test_past_date_update_leaves_the_original_reminder_unchanged(tmp_path, when):
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: NOW)
    assert asyncio.run(tools.set_reminder("明天早上八點提醒我澆花")).success
    before, reference = store.list(), tools.recent_reference

    result = asyncio.run(tools.update_reminder(f"把澆花提醒改成{when}"))

    assert not result.success and result.error == "invalid_datetime"
    assert store.list() == before
    assert tools.recent_reference == reference


@pytest.mark.parametrize("day", [
    "大後天", "大大後天", "下下週三", "下下星期三", "下下個禮拜三", "下個下週三",
])
@pytest.mark.parametrize("operation", ["create", "update"])
def test_unsupported_longer_dates_are_not_shortened_or_committed(tmp_path, day, operation):
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: NOW)
    if operation == "update":
        assert asyncio.run(tools.set_reminder("明天早上八點提醒我澆花")).success
    before = store.list()

    result = asyncio.run(
        tools.set_reminder(f"{day}早上九點提醒我澆花") if operation == "create"
        else tools.update_reminder(f"把澆花提醒改成{day}早上九點")
    )

    assert not result.success and result.error == "invalid_datetime"
    assert store.list() == before


@pytest.mark.parametrize("day", ["大後天", "下下週三", "下下個禮拜三"])
def test_memory_named_day_does_not_reuse_a_shortened_unsupported_date(day):
    assert latest_named_day(f"{day}要回診", NOW) is None


def test_past_context_before_an_update_does_not_block_its_valid_new_time(tmp_path):
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: NOW)
    assert asyncio.run(tools.set_reminder("明天早上八點提醒我澆花")).success

    result = asyncio.run(tools.update_reminder("昨天忘了跟你說，把澆花提醒改成九點"))

    assert result.success
    assert store.list()[0].remind_at == "2026-10-04T09:00:00+08:00"


@pytest.mark.parametrize("delivery", ["sent", "failed"])
def test_chat_lists_unresolved_notifications_like_the_web_then_removes_resolved_ones(tmp_path, delivery):
    store = ReminderStore(tmp_path / "reminders.db")
    due = NOW + timedelta(minutes=1)
    reminder = store.create("澆花", due, now=NOW)
    if delivery == "sent":
        reminder = store.mark_completed(reminder.id, now=due)
        label = "已送出通知，待確認"
    else:
        reminder = store.record_failure(reminder.id, "synthetic delivery failure", now=due, max_attempts=1)
        label = "通知未送出"
    tools = ReminderTools(store, now_provider=lambda: due)

    listed = asyncio.run(tools.list_reminders())

    assert listed.success and listed.data["count"] == 1
    assert [row["id"] for row in listed.data["reminders"]] == [
        row.id for row in store.management_cursor_page(scope="pending")["rows"]
    ]
    assert listed.data["reminders"][0]["state_label"] == label
    assert label in listed.message
    store.resolve(reminder.id, "complete", expected_remind_at=reminder.remind_at,
                  expected_status=reminder.status, expected_title=reminder.title, now=due)

    resolved = asyncio.run(tools.list_reminders())
    assert resolved.data["count"] == 0 and resolved.data["reminders"] == []


def test_chat_reminder_count_is_the_total_even_when_only_one_page_is_listed(tmp_path):
    store = ReminderStore(tmp_path / "reminders.db")
    for index in range(51):
        store.create(f"測試提醒 {index}", NOW + timedelta(minutes=index + 1), now=NOW)

    listed = asyncio.run(ReminderTools(store, now_provider=lambda: NOW).list_reminders())

    assert listed.data["count"] == 51
    assert len(listed.data["reminders"]) == 50 and listed.data["has_more"] is True
    # The reply reads out only the soonest few; the count is still the total.
    assert "51 個提醒" in listed.message and "前 5 個" in listed.message
    assert listed.message.count("測試提醒") == 5 and "測試提醒 0" in listed.message and listed.final is True


@pytest.mark.parametrize("notification_fails", [False, True])
def test_broken_scheduler_log_does_not_abort_remaining_due_reminders(tmp_path, notification_fails):
    store = ReminderStore(tmp_path / "reminders.db")
    reminders = [store.create(title, NOW + timedelta(minutes=1), now=NOW) for title in ("澆花", "收衣服")]
    notified = []

    class Notifier:
        def notify(self, reminder):
            notified.append(reminder.id)
            if notification_fails:
                raise RuntimeError("notification failed")

    def broken_log(_message):
        raise BrokenPipeError("terminal closed")

    scheduler = ReminderScheduler(store, Notifier(), on_event=broken_log)
    result = asyncio.run(scheduler.run_once(now=NOW + timedelta(minutes=2)))
    assert notified == [r.id for r in reminders]
    assert (result.failed_ids if notification_fails else result.delivered_ids) == tuple(notified)
    assert all(store.get(r.id).attempt_count == 1 for r in reminders)
