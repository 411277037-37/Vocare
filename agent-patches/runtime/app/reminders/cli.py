"""Create and inspect local reminders without running the full Agent."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from .storage import DEFAULT_REMINDER_DB, ReminderStore
from .tools import ReminderTools


def _aware_datetime(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--now must be ISO 8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise argparse.ArgumentTypeError("--now must include a timezone")
    return parsed


async def _run(args: argparse.Namespace) -> int:
    now_provider = (lambda: args.now) if args.now is not None else None
    tools = ReminderTools(
        ReminderStore(args.db),
        timezone_name=args.timezone,
        now_provider=now_provider,
    )
    if args.command == "set":
        result = await tools.set_reminder(args.text)
    elif args.command == "update":
        result = await tools.update_reminder(args.text)
    else:
        result = await tools.list_reminders()
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
    return 0 if result.success else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DEFAULT_REMINDER_DB)
    parser.add_argument("--timezone", default="Asia/Taipei")
    parser.add_argument("--now", type=_aware_datetime, help="test-only current ISO time")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("set", help="create one reminder")
    create.add_argument("text")
    commands.add_parser("list", help="list unresolved reminders, including sent or failed notifications")
    # Each CLI run is a new session with no "just created" reminder, so the
    # text must name the reminder, e.g. "吃藥改成九點" or "把八點的改成九點".
    update = commands.add_parser("update", help="move one existing reminder")
    update.add_argument("text")
    return parser


def main() -> int:
    return asyncio.run(_run(build_parser().parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
