"""Run the local macOS reminder scheduler."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path

from .notifier import MacOSNotificationNotifier, ReminderNotificationError
from .scheduler import ReminderScheduler
from .schemas import Reminder
from .storage import DEFAULT_REMINDER_DB, ReminderStore


def _aware_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--now must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("--now must include a timezone")
    return parsed


async def _run(args: argparse.Namespace) -> int:
    notifier = MacOSNotificationNotifier()
    if args.test_notification is not None:
        now = datetime.now().astimezone()
        test_reminder = Reminder(
            id=1,
            title=args.test_notification,
            remind_at=(now + timedelta(seconds=1)).isoformat(),
            status="active",
            created_at=now.isoformat(),
        )
        try:
            await asyncio.to_thread(notifier.notify, test_reminder)
        except ReminderNotificationError as exc:
            print(f"Notification failed: {exc}")
            return 1
        print("Test notification delivered to macOS.")
        return 0

    scheduler = ReminderScheduler(
        ReminderStore(args.db),
        notifier,
        poll_interval_seconds=args.poll_seconds,
        retry_interval_seconds=args.retry_seconds,
        max_attempts=args.max_attempts,
        on_event=print,
    )
    if args.once:
        result = await scheduler.run_once(now=args.now)
        print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        return 0 if not result.failed_ids else 1

    print(f"Reminder Scheduler running. Database: {args.db}")
    print("Press Ctrl+C to stop.")
    await scheduler.run_forever()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_REMINDER_DB)
    parser.add_argument("--poll-seconds", type=float, default=1.0)
    parser.add_argument("--retry-seconds", type=float, default=60.0)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--once", action="store_true", help="check once and exit")
    parser.add_argument("--now", type=_aware_datetime, help="test-only current ISO time")
    parser.add_argument(
        "--test-notification",
        metavar="TEXT",
        help="show one immediate notification without reading the database",
    )
    return parser


def main() -> int:
    try:
        return asyncio.run(_run(build_parser().parse_args()))
    except KeyboardInterrupt:
        print("\nReminder Scheduler stopped.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
