"""Show or clear one person's short-term safety state (app/agent/safety_state.py).

Clearing is the caregiver's or the person responsible's way out (exit reason caregiver_cleared): use it only after
confirming with the family or care staff that the person is safe. Only the category, phase and times are shown;
the state holds no words.

    # PostgreSQL (the web integration): the same DATABASE_URL the Agent uses
    DATABASE_URL=postgresql://... <voice venv>/bin/python scripts/safety_state_admin.py --senior-id 3 --show
    DATABASE_URL=postgresql://... <voice venv>/bin/python scripts/safety_state_admin.py --senior-id 3 --clear
    # SQLite (the command-line Agent)
    <voice venv>/bin/python scripts/safety_state_admin.py --memory-db data/memory.db --show
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.agent.safety_state import SafetyStateStore  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--senior-id", type=int, help="PostgreSQL senior id (DATABASE_URL from the environment)")
    where.add_argument("--memory-db", type=Path, help="SQLite memory database of the command-line Agent")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--show", action="store_true")
    action.add_argument("--clear", action="store_true", help="end an active state as caregiver_cleared")
    args = parser.parse_args(argv)

    if args.senior_id is not None:
        from app.integration.postgres import Database, PostgresMemoryStore
        url = os.environ.get("DATABASE_URL")
        if not url:
            parser.error("DATABASE_URL is not set")
        memory = PostgresMemoryStore(Database(url), args.senior_id)
    else:
        from app.memory.storage import MemoryStore
        memory = MemoryStore(args.memory_db)
    store = SafetyStateStore(memory)
    state = store.load()
    if args.clear:
        if state is None or not state.active:
            print(json.dumps({"changed": False, "state": state.trace() if state else None}, ensure_ascii=False))
            return 0
        state = store.resolve("caregiver_cleared", now=datetime.now().astimezone())
        print(json.dumps({"changed": True, "state": state.trace() if state else None}, ensure_ascii=False))
        return 0
    print(json.dumps({"state": state.trace() if state else None}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
