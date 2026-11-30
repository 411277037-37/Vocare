"""Reminder delivery backends."""

from __future__ import annotations

import platform
import subprocess
from pathlib import Path
from typing import Protocol

from .schemas import Reminder, parse_aware_datetime


class ReminderNotificationError(RuntimeError):
    """Raised when a reminder could not be shown to the user."""


class ReminderNotifier(Protocol):
    def notify(self, reminder: Reminder) -> None:
        """Deliver one reminder or raise ReminderNotificationError."""


class MacOSNotificationNotifier:
    """Display a native macOS notification through the system osascript binary."""

    _SCRIPT = """
on run argv
    set notificationBody to item 1 of argv
    set notificationTitle to item 2 of argv
    set notificationSound to item 3 of argv
    display notification notificationBody with title notificationTitle sound name notificationSound
end run
""".strip()

    def __init__(
        self,
        *,
        title: str = "AI Companion 提醒",
        sound_name: str = "Glass",
        osascript_path: str | Path = "/usr/bin/osascript",
        timeout_seconds: float = 10.0,
    ) -> None:
        self.title = title
        self.sound_name = sound_name
        self.osascript_path = Path(osascript_path)
        self.timeout_seconds = timeout_seconds

    def notify(self, reminder: Reminder) -> None:
        if platform.system() != "Darwin":
            raise ReminderNotificationError("macOS notifications require macOS")
        if not self.osascript_path.is_file():
            raise ReminderNotificationError(
                f"osascript was not found: {self.osascript_path}"
            )
        try:
            completed = subprocess.run(
                [
                    str(self.osascript_path),
                    "-e",
                    self._SCRIPT,
                    f"提醒：{reminder.title}\n原定時間：{parse_aware_datetime(reminder.remind_at, field_name='remind_at'):%Y/%m/%d %H:%M %z}",
                    self.title,
                    self.sound_name,
                ],
                capture_output=True,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ReminderNotificationError(f"Could not run osascript: {exc}") from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "unknown error").strip()
            raise ReminderNotificationError(f"macOS notification failed: {detail}")
