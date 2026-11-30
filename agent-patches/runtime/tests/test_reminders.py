"""Tests for local reminder parsing, storage and Agent tools."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.tools.schemas import ToolResult
from app.reminders.cli import build_parser
from app.reminders.parser import ReminderParseError, parse_reminder_request
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools


TAIPEI = ZoneInfo("Asia/Taipei")
NOW = datetime(2026, 9, 8, 15, 0, tzinfo=TAIPEI)


@pytest.mark.parametrize(
    ("text", "title", "expected"),
    [
        ("明天早上八點提醒我吃藥", "吃藥", "2026-09-09T08:00:00+08:00"),
        ("後天下午三點半提醒我回診", "回診", "2026-09-10T15:30:00+08:00"),
        ("下週三晚上 8:15 提醒我打電話給女兒", "打電話給女兒", "2026-09-16T20:15:00+08:00"),
        ("9月20日上午十點提醒我量血壓", "量血壓", "2026-09-20T10:00:00+08:00"),
        # Weekday digit followed by a period word: 下午 must not be dropped.
        ("提醒我下週三下午兩點回診", "回診", "2026-09-16T14:00:00+08:00"),
        ("提醒我週五晚上八點吃藥", "吃藥", "2026-09-11T20:00:00+08:00"),
        ("提醒我週六傍晚五點散步", "散步", "2026-09-12T17:00:00+08:00"),
        # A weekday digit is never part of the hour.
        ("提醒我下週三20點吃藥", "吃藥", "2026-09-16T20:00:00+08:00"),
        ("提醒我下週一十三點開會", "開會", "2026-09-14T13:00:00+08:00"),
        # 禮拜 and the optional 個 are common spoken forms.
        ("提醒我下禮拜三下午兩點回診", "回診", "2026-09-16T14:00:00+08:00"),
        ("提醒我禮拜天早上九點去教會", "去教會", "2026-09-13T09:00:00+08:00"),
        ("提醒我下個禮拜一上午十點回診", "回診", "2026-09-14T10:00:00+08:00"),
        ("提醒我下個星期一上午十點回診", "回診", "2026-09-14T10:00:00+08:00"),
        ("提醒我這禮拜五中午十二點吃飯", "吃飯", "2026-09-11T12:00:00+08:00"),
        ("提醒我明天下午兩點去做禮拜", "去做禮拜", "2026-09-09T14:00:00+08:00"),
        # No day named: the next time that hour comes round (NOW is 15:00).
        ("提醒我晚上八點吃藥", "吃藥", "2026-09-08T20:00:00+08:00"),
        ("提醒我早上八點量血壓", "量血壓", "2026-09-09T08:00:00+08:00"),
        ("提醒我下午三點喝水", "喝水", "2026-09-09T15:00:00+08:00"),
        ("提醒我 15:30 打電話給女兒", "打電話給女兒", "2026-09-08T15:30:00+08:00"),
        ("提醒我凌晨零點關瓦斯", "關瓦斯", "2026-09-09T00:00:00+08:00"),
    ],
)
def test_parse_supported_chinese_reminders(
    text: str,
    title: str,
    expected: str,
) -> None:
    parsed = parse_reminder_request(text, now=NOW)

    assert parsed.title == title
    assert parsed.remind_at.isoformat() == expected


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("提醒我吃藥", "invalid_datetime"),
        ("明天提醒我吃藥", "invalid_datetime"),
        ("今天早上八點提醒我吃藥", "invalid_datetime"),
        ("明天早上八點提醒我", "missing_title"),
        # A bare hour could be morning or evening, with or without a day: ask, never guess.
        ("提醒我八點吃藥", "ambiguous_time"),
        ("提醒我十二點吃飯", "ambiguous_time"),
        ("明天八點提醒我澆花", "ambiguous_time"),
        ("提醒我下週三八點吃藥", "ambiguous_time"),
        ("提醒我下週三8點吃藥", "ambiguous_time"),
        # A day already gone is not moved to the next time that hour comes round.
        ("提醒我昨天早上八點吃藥", "invalid_datetime"),
        ("提醒我昨晚八點吃藥", "invalid_datetime"),
        ("前天下午三點提醒我回診", "invalid_datetime"),
        ("提醒我上週三早上八點開會", "invalid_datetime"),
        ("提醒我上個禮拜一上午十點回診", "invalid_datetime"),
        ("晚上八點提醒我", "missing_title"),
    ],
)
def test_invalid_reminder_never_produces_a_parsed_action(text: str, code: str) -> None:
    with pytest.raises(ReminderParseError) as error:
        parse_reminder_request(text, now=NOW)

    assert error.value.code == code


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A gone day elsewhere in the sentence belongs to the task, not the time.
        ("昨天忘了吃藥，提醒我晚上八點吃藥", "2026-09-08T20:00:00+08:00"),
        ("明天早上八點提醒我把昨天的帳單繳掉", "2026-09-09T08:00:00+08:00"),
        # Last week's weekday is skipped for the one the reminder names.
        ("上週三忘了，下週三早上八點提醒我回診", "2026-09-16T08:00:00+08:00"),
    ],
)
def test_a_past_day_outside_the_time_neither_blocks_nor_moves_the_reminder(text: str, expected: str) -> None:
    assert parse_reminder_request(text, now=NOW).remind_at.isoformat() == expected


def test_store_creates_table_and_round_trips_structured_reminder(tmp_path) -> None:
    store = ReminderStore(tmp_path / "nested" / "reminders.db")
    remind_at = datetime(2026, 9, 9, 8, 0, tzinfo=TAIPEI)

    reminder = store.create("吃藥", remind_at, now=NOW)
    rows = store.list()

    assert reminder.id == 1
    assert reminder.title == "吃藥"
    assert reminder.remind_at == "2026-09-09T08:00:00+08:00"
    assert reminder.status == "active"
    assert rows == [reminder]

    with sqlite3.connect(store.db_path) as connection:
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(reminders)")
        }
    assert columns == {
        "id",
        "title",
        "remind_at",
        "status",
        "created_at",
        "attempt_count",
        "last_attempt_at",
        "triggered_at",
        "last_error",
        "resolved_at",
        "revision", "recurrence", "series_id", "occurrence_at", "recurrence_active", "resolution",
    }


def test_store_rejects_past_or_timezone_naive_datetime(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")

    with pytest.raises(ValueError, match="future"):
        store.create("吃藥", NOW, now=NOW)
    with pytest.raises(ValueError, match="timezone-aware"):
        store.create("吃藥", datetime(2026, 9, 9, 8), now=NOW)

    assert store.list() == []


def test_set_then_list_tools_return_structured_committed_data(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: NOW)

    created = asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    listed = asyncio.run(tools.list_reminders())

    # The confirmation now states the stored time itself: it is spoken verbatim
    # instead of being paraphrased by the Final LLM (see executor `final`).
    assert created.final is True
    assert created.to_dict() == {
        "success": True,
        "tool": "set_reminder",
        "message": "好的，已經幫你設定提醒：明天（9月9日）早上 8:00，吃藥。",
        "reminder_id": 1,
        "title": "吃藥",
        "remind_at": "2026-09-09T08:00:00+08:00",
    }
    assert listed.success is True
    assert listed.data["count"] == 1
    assert listed.data["reminders"][0]["id"] == 1


def test_invalid_datetime_returns_failure_and_does_not_write(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: NOW)

    result = asyncio.run(tools.set_reminder("提醒我吃藥"))

    assert result.success is False
    assert result.status == "failed"
    assert result.error == "invalid_datetime"
    assert store.list() == []


def test_tool_result_requires_error_for_failure_and_forbids_it_on_success() -> None:
    with pytest.raises(ValueError, match="must contain an error"):
        ToolResult(tool="set_reminder", success=False, message="失敗")
    with pytest.raises(ValueError, match="cannot contain an error"):
        ToolResult(
            tool="set_reminder",
            success=True,
            error="invalid_datetime",
            message="成功",
        )


def test_cli_has_set_and_list_commands(tmp_path) -> None:
    parser = build_parser()
    set_args = parser.parse_args(
        ["--db", str(tmp_path / "r.db"), "set", "明天八點提醒我吃藥"]
    )
    list_args = parser.parse_args(["--db", str(tmp_path / "r.db"), "list"])

    assert set_args.command == "set"
    assert list_args.command == "list"


@pytest.mark.parametrize(
    "when, expected",
    [
        (datetime(2026, 9, 8, 20, 30, tzinfo=TAIPEI), "今天（9月8日）晚上 8:30"),
        (datetime(2026, 9, 9, 8, 0, tzinfo=TAIPEI), "明天（9月9日）早上 8:00"),
        (datetime(2026, 9, 10, 14, 5, tzinfo=TAIPEI), "後天（9月10日）下午 2:05"),
        (datetime(2026, 9, 12, 12, 0, tzinfo=TAIPEI), "9月12日（星期六）中午 12:00"),
        (datetime(2026, 9, 9, 3, 0, tzinfo=TAIPEI), "明天（9月9日）凌晨 3:00"),
    ],
)
def test_spoken_reminder_time_comes_from_the_stored_datetime(when, expected) -> None:
    from app.reminders.tools import describe_reminder_time

    assert describe_reminder_time(when, now=NOW) == expected


def test_list_message_is_spoken_as_written_without_the_final_llm(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: NOW)

    assert asyncio.run(tools.list_reminders()).message == "目前沒有進行中的提醒。"
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    listed = asyncio.run(tools.list_reminders())

    # Stored times are read out as stored: the Final LLM's restatement added
    # Markdown marks and sometimes failed on a tool call of its own (2026-11-10).
    assert listed.final is True
    assert listed.message == "你目前有 1 個提醒：明天（9月9日）早上 8:00，吃藥。"


THURSDAY_EVENING = datetime(2026, 11, 12, 18, 0, tzinfo=TAIPEI)


@pytest.mark.parametrize("text,recurrence,first,title", [
    ("每天早上八點提醒我吃血壓藥", "daily", "2026-11-13 08:00", "吃血壓藥"),
    ("每晚九點提醒我吃藥", "daily", "2026-11-12 21:00", "吃藥"),
    ("每早七點半叫我量血壓", "daily", "2026-11-13 07:30", "量血壓"),
    ("從明天開始每天晚上八點提醒我吃藥", "daily", "2026-11-13 20:00", "吃藥"),
    ("每週三早上九點提醒我去洗腎", "weekly", "2026-11-18 09:00", "去洗腎"),
    ("每週四晚上七點提醒我倒垃圾", "weekly", "2026-11-12 19:00", "倒垃圾"),
    ("每週四下午三點提醒我散步", "weekly", "2026-11-19 15:00", "散步"),
])
def test_daily_and_weekly_requests_parse_to_their_first_time(text, recurrence, first, title):
    parsed = parse_reminder_request(text, now=THURSDAY_EVENING)
    assert parsed.recurrence == recurrence and parsed.title == title
    assert parsed.remind_at.strftime("%Y-%m-%d %H:%M") == first


@pytest.mark.parametrize("text,code", [
    ("每天八點提醒我吃藥", "ambiguous_time"),
    ("每週提醒我量血壓", "unsupported_recurrence"),
    ("下週三開始每週三早上九點提醒我回診", "invalid_datetime"),
])
def test_unclear_repeating_requests_ask_instead_of_guessing(text, code):
    with pytest.raises(ReminderParseError) as exc:
        parse_reminder_request(text, now=THURSDAY_EVENING)
    assert exc.value.code == code


def test_a_daily_reminder_from_chat_is_a_series_that_lists_and_moves_as_one(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: THURSDAY_EVENING)

    created = asyncio.run(tools.set_reminder("每天早上八點提醒我吃血壓藥"))
    assert created.success and created.final and created.data["recurrence"] == "daily"
    assert created.message == "好的，已經幫你設定重複提醒：每天早上 8:00，吃血壓藥。第一次是明天（11月13日）。"
    [row] = store.list()
    assert row.recurrence == "daily" and row.series_id and row.recurrence_active
    assert not store.pending_schedule_sync()

    listed = asyncio.run(tools.list_reminders())
    assert listed.message == "你目前有 1 個提醒：明天（11月13日）早上 8:00，吃血壓藥（每天）。"

    moved = asyncio.run(tools.update_reminder("把吃藥的提醒改成九點"))
    assert moved.success, moved.message
    assert moved.message == "好的，已經把重複提醒改成：每天早上 9:00，吃血壓藥。下一次是明天（11月13日）。"
    [row] = [item for item in store.list() if item.status == "active"]
    assert row.recurrence == "daily" and row.recurrence_active
    assert datetime.fromisoformat(row.remind_at).astimezone(TAIPEI).strftime("%H:%M") == "09:00"
    # The old series is stopped, so it cannot schedule another 8:00.
    with sqlite3.connect(tmp_path / "reminders.db") as connection:
        series = connection.execute("SELECT anchor_at, active FROM reminder_series ORDER BY id").fetchall()
    assert [active for _, active in series] == [0, 1] and series[1][0].endswith("09:00:00+08:00")


def test_a_weekly_reminder_names_its_weekday(tmp_path) -> None:
    tools = ReminderTools(ReminderStore(tmp_path / "reminders.db"), now_provider=lambda: THURSDAY_EVENING)
    created = asyncio.run(tools.set_reminder("每週三早上九點提醒我去洗腎"))
    assert created.message == "好的，已經幫你設定重複提醒：每週三早上 9:00，去洗腎。第一次是11月18日（星期三）。"


@pytest.mark.parametrize("first,answer,title,when,recurrence", [
    ("下午三點提醒我", "吃藥", "吃藥", "2026-11-13 15:00", "none"),
    ("提醒我明天去看醫生", "早上九點", "去看醫生", "2026-11-13 09:00", "none"),
    ("每天八點提醒我吃藥", "早上", "吃藥", "2026-11-13 08:00", "daily"),
    ("每天八點提醒我吃藥", "晚上八點", "吃藥", "2026-11-12 20:00", "daily"),
])
def test_a_short_answer_completes_the_request_that_asked_for_it(tmp_path, first, answer, title, when, recurrence) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: THURSDAY_EVENING)
    asked = asyncio.run(tools.set_reminder(first))
    assert not asked.success and not store.list()
    done = asyncio.run(tools.set_reminder(answer))
    assert done.success, done.message
    [row] = store.list()
    assert row.title == title and row.recurrence == recurrence
    assert datetime.fromisoformat(row.remind_at).astimezone(TAIPEI).strftime("%Y-%m-%d %H:%M") == when


def test_an_incomplete_request_is_used_once_and_only_while_fresh(tmp_path) -> None:
    clock = {"now": THURSDAY_EVENING}
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: clock["now"])
    asyncio.run(tools.set_reminder("下午三點提醒我"))
    clock["now"] = THURSDAY_EVENING + tools.reference_ttl + timedelta(seconds=1)
    assert not asyncio.run(tools.set_reminder("吃藥")).success and not store.list()  # too late to complete
    # A committed reminder clears what was waiting ("吃藥" is no longer completed by a time).
    assert asyncio.run(tools.set_reminder("明天早上八點提醒我澆花")).success
    assert not asyncio.run(tools.set_reminder("下午三點提醒我")).success
    assert [row.title for row in store.list()] == ["澆花"]
    # The task was missing: a time is not taken as the task ("晚上九點" must not become a title).
    asyncio.run(tools.set_reminder("下午三點提醒我"))
    assert asyncio.run(tools.set_reminder("晚上九點")).success is False
    assert [row.title for row in store.list()] == ["澆花"]
    # Either order completes: the task first, then the time.
    asyncio.run(tools.set_reminder("提醒我明天去看醫生"))
    assert asyncio.run(tools.set_reminder("早上九點")).success


def test_a_long_or_unrelated_answer_does_not_complete_anything():
    from app.reminders.parser import complete_reminder_request

    assert complete_reminder_request("下午三點提醒我", "missing_title", "我今天在公園遇到老朋友聊了很久的天") is None
    assert complete_reminder_request("下午三點提醒我", "missing_title", "取消提醒") is None
    assert complete_reminder_request("每天八點提醒我吃藥", "ambiguous_time", "好") is None
    assert complete_reminder_request("下午三點提醒我", "storage_error", "吃藥") is None


@pytest.mark.parametrize("text,when,title", [
    ("十分鐘後提醒我關火", "2026-11-12 18:10", "關火"),
    ("一個半小時後提醒我量血壓", "2026-11-12 19:30", "量血壓"),
    ("半小時後叫我收衣服", "2026-11-12 18:30", "收衣服"),
    ("一小時三十分鐘後提醒我出門", "2026-11-12 19:30", "出門"),
    ("提醒我30分鐘以後關瓦斯", "2026-11-12 18:30", "關瓦斯"),
])
def test_a_reminder_some_minutes_or_hours_from_now(text, when, title):
    parsed = parse_reminder_request(text, now=THURSDAY_EVENING)
    assert parsed.remind_at.strftime("%Y-%m-%d %H:%M") == when and parsed.title == title and parsed.recurrence == "none"


@pytest.mark.parametrize("text", ["二十五個小時後提醒我回診", "明天十分鐘後提醒我", "每天十分鐘後提醒我喝水"])
def test_unclear_or_too_long_delays_are_asked_about(text):
    with pytest.raises(ReminderParseError) as exc:
        parse_reminder_request(text, now=THURSDAY_EVENING)
    assert exc.value.code == "invalid_datetime"


def test_a_delay_completes_a_request_that_asked_for_a_time(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: THURSDAY_EVENING)
    assert not asyncio.run(tools.set_reminder("提醒我關火")).success
    assert asyncio.run(tools.set_reminder("十分鐘後")).success
    [row] = store.list()
    assert row.title == "關火" and datetime.fromisoformat(row.remind_at).astimezone(TAIPEI).strftime("%H:%M") == "18:10"


def _cancel_tools(tmp_path, clock=None):
    clock = clock or {"now": THURSDAY_EVENING}
    store = ReminderStore(tmp_path / "reminders.db")
    return ReminderTools(store, now_provider=lambda: clock["now"]), store, clock


def test_a_reminder_is_cancelled_only_after_yes(tmp_path) -> None:
    tools, store, _ = _cancel_tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我澆花"))
    asked = asyncio.run(tools.cancel_reminder("幫我把澆花的提醒取消"))
    assert not asked.success and asked.error == "confirmation_required"
    assert asked.message == "要取消這個提醒嗎？明天（11月13日）早上 8:00，澆花。要取消請說「確定」，要保留請說「不要」。"
    assert [row.status for row in store.list()] == ["active"]
    assert tools.should_guard_cancel_answer("確定") and tools.should_guard_cancel_answer("不要")
    [row] = store.list()
    done = asyncio.run(tools.cancel_reminder("確定"))
    assert done.success and done.message == "好的，已經取消提醒：明天（11月13日）早上 8:00，澆花。"
    assert store.get(row.id).status == "cancelled" and not store.list()
    assert not tools.should_guard_cancel_answer("確定")  # used once


def test_no_keeps_the_reminder(tmp_path) -> None:
    tools, store, _ = _cancel_tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我澆花"))
    asyncio.run(tools.cancel_reminder("取消澆花的提醒"))
    kept = asyncio.run(tools.cancel_reminder("不要"))
    assert kept.success and kept.message == "好的，沒有取消，這個提醒還在。" and not kept.data["committed"]
    assert [row.status for row in store.list()] == ["active"]


def test_a_yes_after_another_sentence_does_not_cancel(tmp_path) -> None:
    # 「高血壓要注意什麼？」 then 「嗯」 to the answer's closing question used to cancel the reminder (2026-11-13).
    tools, store, _ = _cancel_tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我澆花"))
    asyncio.run(tools.cancel_reminder("取消澆花的提醒"))
    assert not tools.should_guard_cancel_answer("高血壓要注意什麼？")
    assert not tools.should_guard_cancel_answer("嗯")
    done = asyncio.run(tools.cancel_reminder("嗯"))
    assert not done.success and [row.status for row in store.list()] == ["active"]


def test_a_late_yes_or_another_reminder_action_does_not_cancel(tmp_path) -> None:
    tools, store, clock = _cancel_tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我澆花"))
    asyncio.run(tools.cancel_reminder("取消澆花的提醒"))
    clock["now"] = THURSDAY_EVENING + timedelta(minutes=6)
    assert not tools.should_guard_cancel_answer("確定")
    asyncio.run(tools.cancel_reminder("取消澆花的提醒"))
    asyncio.run(tools.list_reminders())  # anything else in between drops the question
    assert not tools.should_guard_cancel_answer("確定")
    assert [row.status for row in store.list()] == ["active"]


def test_a_daily_reminder_is_stopped_as_a_series(tmp_path) -> None:
    tools, store, _ = _cancel_tools(tmp_path)
    asyncio.run(tools.set_reminder("每天早上八點提醒我吃血壓藥"))
    asked = asyncio.run(tools.cancel_reminder("取消吃血壓藥的提醒"))
    assert asked.message.startswith("要停止這個重複提醒嗎？每天早上 8:00，吃血壓藥，以後就不會再提醒。")
    done = asyncio.run(tools.cancel_reminder("好"))
    assert done.success and done.data["stopped_series"] and done.message.startswith("好的，已經停止重複提醒：每天早上 8:00")
    with sqlite3.connect(tmp_path / "reminders.db") as connection:
        assert connection.execute("SELECT active FROM reminder_series").fetchall() == [(0,)]


def test_which_reminder_is_asked_when_it_is_not_clear(tmp_path) -> None:
    tools, store, _ = _cancel_tools(tmp_path)
    store.create("澆花", datetime(2026, 11, 13, 8, 0, tzinfo=TAIPEI), now=THURSDAY_EVENING)
    only = asyncio.run(tools.cancel_reminder("幫我把提醒取消"))
    assert only.error == "confirmation_required" and "澆花" in only.message  # the only one, still asked first
    asyncio.run(tools.cancel_reminder("不要"))
    store.create("吃藥", datetime(2026, 11, 13, 9, 0, tzinfo=TAIPEI), now=THURSDAY_EVENING)
    which = asyncio.run(tools.cancel_reminder("幫我把提醒取消"))
    assert which.error == "ambiguous_reference" and which.message.startswith("您想取消哪一個提醒？")
    assert not tools.should_guard_cancel_answer("確定")
    none_named = asyncio.run(tools.cancel_reminder("取消量血壓的提醒"))
    assert none_named.error in {"reminder_not_found", "ambiguous_reference"}
    assert [row.status for row in store.list()] == ["active", "active"]
