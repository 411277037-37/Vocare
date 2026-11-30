"""A change or cancellation that names a reminder acts on that reminder only.

Found on 2026-11-17 over the web path: with 去看牙醫 and a just-created daily 吃血壓藥,
「取消看牙醫的提醒」 asked about 吃血壓藥 (the title was not a substring of the sentence, so the
most recent reminder was taken) and 「確定」 then stopped the medicine reminder.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.reminders.parser import named_reminder, names_same_reminder
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools

NOW = datetime(2026, 11, 17, 13, 50, tzinfo=ZoneInfo("Asia/Taipei"))


@pytest.fixture
def tools(tmp_path):
    reminder_tools = ReminderTools(ReminderStore(tmp_path / "reminders.db"), now_provider=lambda: NOW)
    for sentence in ("明天下午三點提醒我去看牙醫", "每天早上八點提醒我吃血壓藥"):
        assert asyncio.run(reminder_tools.set_reminder(sentence)).success
    return reminder_tools


def titles(tools, status="active"):
    return sorted(item.title for item in tools.store.list(status=status))


def test_cancel_asks_about_the_named_reminder_not_the_most_recent(tools):
    asked = asyncio.run(tools.cancel_reminder("取消看牙醫的提醒"))
    assert asked.error == "confirmation_required"
    assert "去看牙醫" in asked.message and "吃血壓藥" not in asked.message
    assert asyncio.run(tools.cancel_reminder("確定")).success
    assert titles(tools) == ["吃血壓藥"]


def test_update_moves_the_named_reminder_not_the_most_recent(tools):
    moved = asyncio.run(tools.update_reminder("把看牙醫的提醒改到下午四點"))
    assert moved.success and moved.data["content"] == "去看牙醫"
    assert moved.message == "好的，已經把提醒改成：明天（11月18日）下午 4:00，去看牙醫。"
    medicine = next(item for item in tools.store.list(status="active") if item.title == "吃血壓藥")
    assert medicine.remind_at == "2026-11-18T08:00:00+08:00"


def test_a_shortened_name_still_finds_its_reminder(tools):
    asked = asyncio.run(tools.cancel_reminder("把吃藥那個提醒取消"))
    assert asked.error == "confirmation_required" and "吃血壓藥" in asked.message


@pytest.mark.parametrize("sentence, tool", [
    ("取消量血壓的提醒", "cancel_reminder"),
    ("把量血壓的提醒改到九點", "update_reminder"),
])
def test_a_name_that_fits_no_reminder_is_asked_about_not_guessed(tools, sentence, tool):
    result = asyncio.run(getattr(tools, tool)(sentence))
    assert not result.success and result.error == "reminder_not_found"
    assert result.message.startswith("我找不到符合的提醒。")
    assert "去看牙醫" in result.message and "吃血壓藥" in result.message
    assert titles(tools) == ["去看牙醫", "吃血壓藥"]
    assert tools._pending_cancel is None


def test_a_sentence_that_names_nothing_still_means_the_reminder_just_set(tools):
    moved = asyncio.run(tools.update_reminder("改成九點"))
    assert moved.success and moved.data["content"] == "吃血壓藥"
    asked = asyncio.run(tools.cancel_reminder("取消那個提醒"))
    assert asked.error == "confirmation_required" and "吃血壓藥" in asked.message


@pytest.mark.parametrize("sentence, name", [
    ("取消看牙醫的提醒", "看牙醫"),
    ("把看牙醫改到四點", "看牙醫"),
    ("把吃藥時間提前半小時", "吃藥"),
    ("不要再提醒我吃藥了", "吃藥"),
    ("取消明天看牙醫的提醒", "看牙醫"),
    ("改成九點", ""),
    ("我說錯了，改成九點", ""),
    ("把三點的改成四點", ""),
    ("取消明天下午三點的提醒", ""),
    ("取消那個提醒", ""),
    ("取消好了", ""),
    ("剛剛設定的提醒改成九點", ""),
])
def test_what_the_sentence_calls_the_reminder(sentence, name):
    assert named_reminder(sentence) == name


@pytest.mark.parametrize("name, title, same", [
    ("看牙醫", "去看牙醫", True),
    ("吃藥", "吃血壓藥", True),
    ("媽媽生日", "媽媽的生日", True),
    ("量血壓", "吃血壓藥", False),
    ("吃飯", "吃完藥去煮飯", False),
    ("牙", "去看牙醫", False),
])
def test_whether_a_name_fits_a_title(name, title, same):
    assert names_same_reminder(name, title) is same
