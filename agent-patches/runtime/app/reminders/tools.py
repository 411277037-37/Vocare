"""Agent-callable reminder tools."""

from __future__ import annotations

import asyncio
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from app.tools.schemas import ToolResult

from .parser import (
    COMPLETABLE_CODES,
    DEFAULT_TIMEZONE,
    ReminderParseError,
    complete_reminder_request,
    is_contextual_reminder_update_request,
    named_reminder,
    names_same_reminder,
    parse_reminder_request,
    parse_reminder_update,
    update_reference_time,
    is_explicit_reminder_request,
)
from .schemas import Reminder
from .storage import ReminderStore


_WEEKDAYS = ("一", "二", "三", "四", "五", "六", "日")
_RELATIVE_DAYS = {0: "今天", 1: "明天", 2: "後天"}


# How many reminders a list reply reads out; the rest stay on the 我的提醒 page.
SPOKEN_REMINDER_LIMIT = 5


def _period(hour: int) -> str:
    if hour < 5:
        return "凌晨"
    if hour < 11:
        return "早上"
    if hour < 13:
        return "中午"
    if hour < 18:
        return "下午"
    return "晚上"


def _describe_day(local: datetime, now: datetime) -> str:
    days = (local.date() - now.date()).days
    date = f"{local.month}月{local.day}日"
    return (
        f"{_RELATIVE_DAYS[days]}（{date}）"
        if days in _RELATIVE_DAYS
        else f"{date}（星期{_WEEKDAYS[local.weekday()]}）"
    )


def _describe_clock(local: datetime) -> str:
    return f"{_period(local.hour)} {local.hour % 12 or 12}:{local.minute:02d}"


def describe_reminder_time(when: datetime, *, now: datetime) -> str:
    """'明天（9月27日）早上 8:00' — spoken wording taken only from the stored time."""
    local = when.astimezone(now.tzinfo) if now.tzinfo is not None else when
    return f"{_describe_day(local, now)}{_describe_clock(local)}"


def describe_repeat(when: datetime, recurrence: str, *, now: datetime) -> str:
    """'每天早上 8:00' or '每週三早上 9:00', from the stored first time."""
    local = when.astimezone(now.tzinfo) if now.tzinfo is not None else when
    every = "每天" if recurrence == "daily" else f"每週{_WEEKDAYS[local.weekday()]}"
    return f"{every}{_describe_clock(local)}"


# How long "改成九點" may still mean the reminder this session just committed.
# A barge-in correction arrives within seconds; after this, the user must name
# the reminder instead of relying on an old reference.
DEFAULT_REFERENCE_TTL = timedelta(minutes=10)
# How long "確定" may answer the cancellation question just asked.
CANCEL_CONFIRMATION_TTL = timedelta(minutes=5)
_CONFIRM = re.compile(r"^(?:是|是的|對|對啊|對的|好|好的|好啊|嗯|確定|確定取消|取消|取消吧|要|要取消|沒錯|可以|停止|停掉)[。！!～~，,\s]*$")
_DECLINE = re.compile(r"^(?:不要|不用|不必|算了|先不要|不取消|不要取消|不用取消|保留|先保留|不是|還是不要|先不用)[了啦喔。！!～~，,\s]*$")


# Words of a cancellation that name no reminder ("幫我把那個提醒取消").
_GENERIC_CANCEL_WORDS = re.compile(r"幫我|請|麻煩|把|我的|我|那個|這個|剛剛|剛才|的|提醒|取消|刪除|刪掉|移除|不要再|吧|了|[，,。！!？?\s]")


# Upper bound on reminders considered when resolving a reference.
_RESOLUTION_LIMIT = 500
_CLARIFICATION_LIST_LIMIT = 5


@dataclass(frozen=True, slots=True)
class ReminderReference:
    """The last reminder this session committed, for "改成九點" to point at."""

    reminder_id: int
    content: str
    remind_at: str
    operation: Literal["create", "update"]
    committed_at: datetime
    committed: bool = True


class _UnresolvedReference(Exception):
    def __init__(self, reason: str, message: str, candidates: list[Reminder]) -> None:
        super().__init__(message)
        self.reason = reason
        self.candidates = candidates


def format_reminder_confirmation(title: str, when: datetime, *, now: datetime) -> str:
    """The exact spoken confirmation for a reminder that was just committed.

    Built from the stored reminder, never from model output, so the time the
    user hears is always the time that will actually fire.
    """
    return f"好的，已經幫你設定提醒：{describe_reminder_time(when, now=now)}，{title}。"


def format_repeating_confirmation(title: str, when: datetime, recurrence: str, *, now: datetime, changed: bool = False) -> str:
    """Spoken confirmation of a daily or weekly reminder, built from the stored row."""
    local = when.astimezone(now.tzinfo) if now.tzinfo is not None else when
    verb = "已經把重複提醒改成" if changed else "已經幫你設定重複提醒"
    return (f"好的，{verb}：{describe_repeat(when, recurrence, now=now)}，{title}。"
            f"{'下一次' if changed else '第一次'}是{_describe_day(local, now)}。")


def format_reminder_update_confirmation(
    title: str,
    when: datetime,
    *,
    now: datetime,
) -> str:
    """Spoken confirmation of a moved reminder, built from the stored row."""
    return f"好的，已經把提醒改成：{describe_reminder_time(when, now=now)}，{title}。"


def _clarification(candidates: list[Reminder], *, now: datetime | None, verb: str = "修改") -> str:
    listed = "；".join(
        describe_reminder_time(
            datetime.fromisoformat(item.remind_at),
            now=now or datetime.now(datetime.fromisoformat(item.remind_at).tzinfo),
        )
        + f"，{item.title}"
        for item in candidates[:_CLARIFICATION_LIST_LIMIT]
    )
    more = "等" if len(candidates) > _CLARIFICATION_LIST_LIMIT else ""
    if verb == "取消":
        return f"您想取消哪一個提醒？目前有：{listed}{more}。請說「取消○○的提醒」，○○是提醒的內容。"
    return f"您想{verb}哪一個提醒？目前有：{listed}{more}。請告訴我提醒的內容或原本的時間。"


class ReminderTools:
    def __init__(
        self,
        store: ReminderStore | None = None,
        *,
        timezone_name: str = DEFAULT_TIMEZONE,
        now_provider: Callable[[], datetime] | None = None,
        reference_ttl: timedelta = DEFAULT_REFERENCE_TTL,
    ) -> None:
        if reference_ttl <= timedelta(0):
            raise ValueError("reference_ttl must be positive")
        self.store = store if store is not None else ReminderStore()
        self.timezone_name = timezone_name
        self.now_provider = now_provider
        self.reference_ttl = reference_ttl
        # Session state: one ReminderTools instance lives as long as one
        # conversation. Set only when a create/update is committed, so a
        # barge-in that cancels the spoken confirmation does not touch it.
        self._recent: ReminderReference | None = None
        self._recent_lock = threading.Lock()
        # The last request that failed for want of a time, a period or a task, so the next short answer can
        # complete it ("下午三點提醒我" → "吃藥"). Cleared once used or when a reminder is committed.
        self._incomplete: tuple[str, str, datetime] | None = None
        # A cancellation that was asked about and waits for "確定": (reminder, asked at).
        self._pending_cancel: tuple[Reminder, datetime] | None = None

    def handlers(self) -> dict[str, Callable[[str], Any]]:
        return {
            "set_reminder": self.set_reminder,
            "list_reminders": self.list_reminders,
            "update_reminder": self.update_reminder,
            "cancel_reminder": self.cancel_reminder,
        }

    @property
    def recent_reference(self) -> ReminderReference | None:
        with self._recent_lock:
            return self._recent

    def _now(self) -> datetime:
        if self.now_provider is not None:
            return self.now_provider()
        return datetime.now(ZoneInfo(self.timezone_name))

    def _remember(self, reminder: Reminder, operation: Literal["create", "update"]) -> None:
        with self._recent_lock:
            self._recent = ReminderReference(
                reminder_id=reminder.id,
                content=reminder.title,
                remind_at=reminder.remind_at,
                operation=operation,
                committed_at=self._now(),
            )

    def recent_editable_reminder(self) -> Reminder | None:
        """Return this session's recent committed reminder when still editable."""
        recent = self.recent_reference
        if recent is None or not recent.committed:
            return None
        age = self._now() - recent.committed_at
        if age < timedelta(0) or age > self.reference_ttl:
            return None
        try:
            current = self.store.get(recent.reminder_id)
        except (OSError, ValueError, sqlite3.Error):
            # A route guard must never turn a storage failure into an action.
            return None
        if (
            current is None
            or current.status != "active"
            or current.remind_at != recent.remind_at
        ):
            return None
        return current

    def _fresh_pending_cancel(self) -> Reminder | None:
        with self._recent_lock:
            pending = self._pending_cancel
        if pending is None:
            return None
        age = self._now() - pending[1]
        return pending[0] if timedelta(0) <= age <= CANCEL_CONFIRMATION_TTL else None

    def should_guard_cancel_answer(self, user_text: str) -> bool:
        """A short yes or no right after this session asked whether to cancel a reminder.

        The planner asks this for every turn. Any other sentence leaves the question unanswered, so it is dropped:
        otherwise a later 「嗯」 or 「好」 to a health answer's closing question cancelled the reminder (2026-11-13).
        """
        text = user_text.strip()
        if self._fresh_pending_cancel() is None:
            return False
        if _CONFIRM.match(text) or _DECLINE.match(text):
            return True
        self._forget_pending_cancel()
        return False

    def should_guard_update_route(self, user_text: str) -> bool:
        """Whether a chat route can safely be corrected to reminder action."""
        recent = self.recent_editable_reminder()
        return bool(
            recent is not None
            and is_contextual_reminder_update_request(
                user_text,
                reminder_title=recent.title,
            )
        )

    async def set_reminder(self, user_text: str) -> ToolResult:
        return await asyncio.to_thread(self._set_reminder_sync, user_text)

    def can_complete_incomplete_request(self, user_text: str) -> bool:
        """Read-only check: this short answer supplies a missing part of this session's reminder."""
        with self._recent_lock:
            pending = self._incomplete
        if pending is None or not timedelta(0) <= self._now() - pending[2] <= self.reference_ttl:
            return False
        return complete_reminder_request(pending[0], pending[1], user_text) is not None

    def _parse_with_previous(self, user_text: str, now: datetime | None):
        """Parse the request; if it fails, try it as the answer to the last incomplete one."""
        with self._recent_lock:
            incomplete, self._incomplete = self._incomplete, None
        try:
            return parse_reminder_request(user_text, now=now, timezone_name=self.timezone_name)
        except ReminderParseError as exc:
            fresh = incomplete is not None and timedelta(0) <= self._now() - incomplete[2] <= self.reference_ttl
            merged = complete_reminder_request(incomplete[0], incomplete[1], user_text) if fresh else None
            if merged is not None:
                try:
                    return parse_reminder_request(merged, now=now, timezone_name=self.timezone_name)
                except ReminderParseError:
                    pass
            if exc.code in COMPLETABLE_CODES:
                with self._recent_lock:
                    self._incomplete = (user_text, exc.code, self._now())
            raise

    def _set_reminder_sync(self, user_text: str) -> ToolResult:
        self._forget_pending_cancel()
        now = self.now_provider() if self.now_provider is not None else None
        with self._recent_lock:
            pending = self._incomplete
        answering = pending is not None and timedelta(0) <= self._now() - pending[2] <= self.reference_ttl
        if not answering and not is_explicit_reminder_request(user_text):
            # 2026-12-01: 「明天早上八點可以吃藥嗎？」 made a reminder titled 「可以吃藥嗎」. A question is not a request;
            # whether to take a medicine stays with the doctor or pharmacist.
            medicine = bool(re.search(r"藥|劑量|吃幾顆|停藥", user_text))
            return ToolResult(
                success=False,
                tool="set_reminder",
                error="not_a_reminder_request",
                message=("這句話聽起來是在問問題，所以我沒有建立提醒。"
                         + ("用藥能不能吃、怎麼吃，請以醫師或藥師的指示為準。" if medicine else "")
                         + "如果要我提醒你，可以說「明天早上八點提醒我吃藥」。"),
            )
        try:
            parsed = self._parse_with_previous(user_text, now)
            # Duplicate reminder guard: avoid creating a second active reminder with the same
            # recurrence, clock time (and date for one-off reminders), and matching core title.
            existing_active = self.store.list(status="active", limit=_RESOLUTION_LIMIT)
            parsed_local = parsed.remind_at.astimezone(ZoneInfo(self.timezone_name))
            for item in existing_active:
                if item.recurrence != parsed.recurrence:
                    continue
                item_local = datetime.fromisoformat(item.remind_at).astimezone(ZoneInfo(self.timezone_name))
                same_slot = (
                    (item_local.hour, item_local.minute) == (parsed_local.hour, parsed_local.minute)
                    and (parsed.recurrence != "none" or item_local.date() == parsed_local.date())
                )
                if same_slot and (
                    names_same_reminder(parsed.title, item.title)
                    or names_same_reminder(item.title, parsed.title)
                ):
                    current = now or datetime.now(item_local.tzinfo)
                    when_desc = (
                        describe_repeat(item_local, item.recurrence, now=current)
                        if item.recurrence in {"daily", "weekly"}
                        else describe_reminder_time(item_local, now=current)
                    )
                    self._remember(item, "create")
                    return ToolResult(
                        success=True,
                        tool="set_reminder",
                        message=f"你已經有相同的提醒了：{when_desc}，{item.title}，所以沒有重複建立。",
                        final=True,
                        data={
                            "reminder_id": item.id,
                            "title": item.title,
                            "remind_at": item.remind_at,
                            "duplicate": True,
                        },
                    )
            if parsed.recurrence == "none":
                reminder = self.store.create(
                    parsed.title,
                    parsed.remind_at,
                    now=now,
                )
            else:
                # The same daily/weekly series the 我的提醒 page creates: each fired occurrence schedules the next.
                request_id = uuid.uuid4().hex
                result = self.store.manage_schedule("create", {
                    "request_id": request_id, "confirm": True, "title": parsed.title,
                    "remind_at": parsed.remind_at.isoformat(), "recurrence": parsed.recurrence,
                }, now=now)
                reminder = Reminder.from_row(result["reminder"])
                if not result["affected_ids"]:
                    self.store.mark_schedule_synced(request_id)
        except ReminderParseError as exc:
            return ToolResult(
                success=False,
                tool="set_reminder",
                error=exc.code,
                message=f"我還沒成功建立提醒：{exc}",
            )
        except (OSError, ValueError, sqlite3.Error) as exc:
            return ToolResult(
                success=False,
                tool="set_reminder",
                error="storage_error",
                message=f"提醒沒有儲存成功：{exc}",
            )

        self._remember(reminder, "create")
        when = datetime.fromisoformat(reminder.remind_at)
        current = now or datetime.now(when.tzinfo)
        repeating = reminder.recurrence in {"daily", "weekly"}
        data = {"reminder_id": reminder.id, "title": reminder.title, "remind_at": reminder.remind_at}
        if repeating:
            data["recurrence"] = reminder.recurrence
        return ToolResult(
            success=True,
            tool="set_reminder",
            message=(format_repeating_confirmation(reminder.title, when, reminder.recurrence, now=current) if repeating
                     else format_reminder_confirmation(reminder.title, when, now=current)),
            final=True,
            data=data,
        )

    async def list_reminders(self, _user_text: str = "") -> ToolResult:
        return await asyncio.to_thread(self._list_reminders_sync)

    def _list_reminders_sync(self) -> ToolResult:
        self._forget_pending_cancel()
        try:
            # Use the same pending scope as the web list: notification delivery
            # is not task completion, and failed delivery still needs attention.
            page = self.store.management_cursor_page(scope="pending")
            reminders, total = page["rows"], page["total"]
        except (OSError, ValueError, sqlite3.Error) as exc:
            return ToolResult(
                success=False,
                tool="list_reminders",
                error="storage_error",
                message=f"目前無法讀取提醒：{exc}",
            )
        now = self.now_provider() if self.now_provider is not None else None
        state_labels = {"active": "等待提醒", "completed": "已送出通知，待確認", "failed": "通知未送出"}
        if reminders:
            # Spoken and shown as written. The Final LLM's restatement added
            # Markdown list marks and bold to the reply, and in a conversation
            # with reminder turns it often failed on a tool call of its own
            # (2026-11-10). A long list is cut to what is comfortable to hear.
            spoken = reminders[:SPOKEN_REMINDER_LIMIT]
            items = "；".join(
                describe_reminder_time(
                    datetime.fromisoformat(item.remind_at),
                    now=now or datetime.now(datetime.fromisoformat(item.remind_at).tzinfo),
                )
                + f"，{item.title}"
                + (f"（{'每天' if item.recurrence == 'daily' else '每週'}）"
                   if item.recurrence in {"daily", "weekly"} and item.recurrence_active else "")
                + (f"（{state_labels[item.status]}）" if item.status != "active" else "")
                for item in spoken
            )
            more = f"，先列出前 {len(spoken)} 個，其餘可到「我的提醒」查看" if total > len(spoken) else ""
            message = f"你目前有 {total} 個提醒{more}：{items}。"
        else:
            message = "目前沒有進行中的提醒。"
        return ToolResult(
            success=True,
            tool="list_reminders",
            message=message,
            data={
                "count": total,
                "reminders": [{**reminder.to_dict(), "state_label": state_labels[reminder.status]} for reminder in reminders],
                "has_more": page["next_cursor"] is not None,
            },
            final=True,
        )

    async def update_reminder(self, user_text: str) -> ToolResult:
        return await asyncio.to_thread(self._update_reminder_sync, user_text)

    def _update_reminder_sync(self, user_text: str) -> ToolResult:
        self._forget_pending_cancel()
        now = self.now_provider() if self.now_provider is not None else None
        try:
            active = self.store.list(status="active", limit=_RESOLUTION_LIMIT)
            target = self._resolve_target(user_text, active, now=now)
            parsed = parse_reminder_update(
                user_text,
                current_remind_at=datetime.fromisoformat(target.remind_at),
                now=now,
                timezone_name=self.timezone_name,
            )
            repeating = target.recurrence in {"daily", "weekly"} and target.recurrence_active and target.series_id
            if repeating:
                # Moving one occurrence would leave the series at the old time: change the series, as the web page does.
                result = self.store.manage_schedule("edit", {
                    "request_id": uuid.uuid4().hex, "confirm": True, "id": target.id,
                    "expected_revision": target.revision, "title": target.title,
                    "remind_at": parsed.remind_at.isoformat(), "recurrence": target.recurrence,
                }, now=now)
                updated = Reminder.from_row(result["reminder"])
            else:
                updated = self.store.reschedule(
                    target.id,
                    parsed.remind_at,
                    expected_remind_at=target.remind_at,
                    now=now,
                )
        except _UnresolvedReference as exc:
            return self._update_failure(
                exc.reason,
                str(exc),
                candidate_ids=[item.id for item in exc.candidates],
            )
        except ReminderParseError as exc:
            return self._update_failure(exc.code, f"我還沒有修改提醒：{exc}")
        except (OSError, ValueError, sqlite3.Error) as exc:
            return self._update_failure("storage_error", f"提醒沒有修改成功：{exc}")

        if updated is None:
            # Fired, cancelled or moved between the read and the write.
            return self._update_failure(
                "reminder_not_active",
                "我還沒有修改提醒：這個提醒剛剛已經觸發或被變更，請再確認一次。",
            )
        self._remember(updated, "update")
        new_time = datetime.fromisoformat(updated.remind_at)
        current = now or datetime.now(new_time.tzinfo)
        return ToolResult(
            success=True,
            tool="update_reminder",
            message=(format_repeating_confirmation(updated.title, new_time, updated.recurrence, now=current, changed=True)
                     if updated.recurrence in {"daily", "weekly"} and updated.recurrence_active
                     else format_reminder_update_confirmation(updated.title, new_time, now=current)),
            final=True,
            data={
                "operation": "update",
                "reminder_id": updated.id,
                "content": updated.title,
                "old_datetime": target.remind_at,
                "new_datetime": updated.remind_at,
                "committed": True,
            },
        )

    def _resolve_target(
        self,
        user_text: str,
        active: list[Reminder],
        *,
        now: datetime | None,
        verb: str = "修改",
    ) -> Reminder:
        """Return the one reminder the user means, or raise instead of guessing.

        Anything the user names (a reminder's content, or its old time before
        the change verb) wins over conversational recency. Without such a hint,
        only this session's last committed reminder qualifies, and only while
        it is recent and still active.
        """
        if not active:
            raise _UnresolvedReference(
                "reminder_not_found",
                f"目前沒有可以{verb}的提醒。" + ("如果要新增，請告訴我日期、時間和要提醒的事。" if verb == "修改" else ""),
                [],
            )

        named = [item for item in active if item.title in user_text]
        if not named:
            # "看牙醫" for the stored 去看牙醫. A name that fits no reminder is never answered with the
            # most recent one: on 2026-11-17 「取消看牙醫的提醒」 asked about, and then stopped, 吃血壓藥.
            name = named_reminder(user_text)
            if name:
                named = [item for item in active if names_same_reminder(name, item.title)]
                if not named:
                    raise _UnresolvedReference(
                        "reminder_not_found",
                        "我找不到符合的提醒。" + _clarification(active, now=now, verb=verb),
                        active,
                    )
        old_time = update_reference_time(user_text)
        old_hint = (old_time.hour, old_time.minute) if old_time is not None else None
        if named or old_hint is not None:
            matches = [
                item
                for item in (named or active)
                if old_hint is None or self._local_hhmm(item) == old_hint
            ]
            if len(matches) == 1:
                return matches[0]
            if not matches:
                raise _UnresolvedReference(
                    "reminder_not_found",
                    "我找不到符合的提醒。" + _clarification(active, now=now, verb=verb),
                    active,
                )
            raise _UnresolvedReference(
                "ambiguous_reference",
                _clarification(matches, now=now, verb=verb),
                matches,
            )

        recent = self.recent_editable_reminder()
        if recent is not None:
            for item in active:
                if item.id == recent.id:
                    return item
        raise _UnresolvedReference(
            "ambiguous_reference",
            _clarification(active, now=now, verb=verb),
            active,
        )

    def _forget_pending_cancel(self) -> None:
        with self._recent_lock:
            self._pending_cancel = None

    async def cancel_reminder(self, user_text: str) -> ToolResult:
        return await asyncio.to_thread(self._cancel_reminder_sync, user_text)

    def _cancel_reminder_sync(self, user_text: str) -> ToolResult:
        """Name the reminder and ask; only a "確定" to that question cancels it (SRS UC004 step 2)."""
        now = self.now_provider() if self.now_provider is not None else None
        current_now = now or self._now()
        text = user_text.strip()
        pending = self._fresh_pending_cancel()
        if pending is not None and _DECLINE.match(text):
            self._forget_pending_cancel()
            return ToolResult(success=True, tool="cancel_reminder", message="好的，沒有取消，這個提醒還在。", final=True,
                              data={"operation": "cancel", "committed": False, "declined": True})
        if pending is not None and (
            _CONFIRM.match(text)
            or (
                re.match(r"^(?:對|好|是的|嗯)[，,\s]*確定|^確定(?:要?(?:取消|刪除|刪掉|停止))", text)
                and (not named_reminder(text) or names_same_reminder(named_reminder(text), pending.title))
            )
        ):
            self._forget_pending_cancel()
            return self._commit_cancel(pending, now=now, current_now=current_now)
        self._forget_pending_cancel()
        try:
            active = self.store.list(status="active", limit=_RESOLUTION_LIMIT)
            if len(active) == 1 and not _GENERIC_CANCEL_WORDS.sub("", text):
                target = active[0]  # "取消提醒" names nothing; the only reminder is still asked about first
            else:
                target = self._resolve_target(text, active, now=now, verb="取消")
        except _UnresolvedReference as exc:
            return ToolResult(success=False, tool="cancel_reminder", error=exc.reason, message=str(exc),
                              data={"operation": "cancel", "reason": exc.reason,
                                    "candidate_reminder_ids": [item.id for item in exc.candidates]})
        except (OSError, ValueError, sqlite3.Error) as exc:
            return ToolResult(success=False, tool="cancel_reminder", error="storage_error", message=f"目前無法讀取提醒：{exc}",
                              data={"operation": "cancel", "reason": "storage_error"})
        with self._recent_lock:
            self._pending_cancel = (target, self._now())
        when = datetime.fromisoformat(target.remind_at)
        if target.recurrence in {"daily", "weekly"} and target.recurrence_active and target.series_id:
            question = (f"要停止這個重複提醒嗎？{describe_repeat(when, target.recurrence, now=current_now)}，{target.title}，"
                        "以後就不會再提醒。要停止請說「確定」，要保留請說「不要」。")
        else:
            question = (f"要取消這個提醒嗎？{describe_reminder_time(when, now=current_now)}，{target.title}。"
                        "要取消請說「確定」，要保留請說「不要」。")
        return ToolResult(success=False, tool="cancel_reminder", error="confirmation_required", message=question, final=True,
                          data={"operation": "cancel", "reason": "confirmation_required", "candidate_reminder_ids": [target.id]})

    def _commit_cancel(self, target: Reminder, *, now: datetime | None, current_now: datetime) -> ToolResult:
        when = datetime.fromisoformat(target.remind_at)
        repeating = target.recurrence in {"daily", "weekly"} and target.recurrence_active and target.series_id
        try:
            current = self.store.get(target.id)
            if current is None or current.remind_at != target.remind_at or current.revision != target.revision \
                    or current.status not in {"active", "failed"} or current.resolved_at is not None:
                raise ValueError("changed")
            if repeating:
                request_id = uuid.uuid4().hex
                result = self.store.manage_schedule("stop_series", {
                    "request_id": request_id, "confirm": True, "id": current.id, "expected_revision": current.revision,
                }, now=now)
                if not result["affected_ids"]:
                    self.store.mark_schedule_synced(request_id)
            else:
                self.store.resolve(current.id, "cancel", expected_remind_at=current.remind_at, expected_status=current.status,
                                   expected_title=current.title, expected_revision=current.revision, now=now)
        except (OSError, ValueError, sqlite3.Error):
            return ToolResult(success=False, tool="cancel_reminder", error="reminder_not_active",
                              message="這個提醒剛剛已經送出或被變更，這次沒有取消；請再說一次要取消哪一個提醒。",
                              data={"operation": "cancel", "reason": "reminder_not_active"})
        message = (f"好的，已經停止重複提醒：{describe_repeat(when, target.recurrence, now=current_now)}，{target.title}。以後不會再提醒。"
                   if repeating else f"好的，已經取消提醒：{describe_reminder_time(when, now=current_now)}，{target.title}。")
        return ToolResult(success=True, tool="cancel_reminder", message=message, final=True,
                          data={"operation": "cancel", "reminder_id": target.id, "committed": True,
                                "stopped_series": bool(repeating)})

    def _local_hhmm(self, reminder: Reminder) -> tuple[int, int]:
        local = datetime.fromisoformat(reminder.remind_at).astimezone(
            ZoneInfo(self.timezone_name)
        )
        return local.hour, local.minute

    @staticmethod
    def _update_failure(
        reason: str,
        message: str,
        *,
        candidate_ids: list[int] | None = None,
    ) -> ToolResult:
        data: dict[str, Any] = {"operation": "update", "reason": reason}
        if candidate_ids:
            data["candidate_reminder_ids"] = candidate_ids
        return ToolResult(
            success=False,
            tool="update_reminder",
            error=reason,
            message=message,
            data=data,
        )
