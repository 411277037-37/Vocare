"""A2 companion check: would production's chat->action Reminder Route Guard fire?

Production wires `reminder_update_route_guard=ReminderTools.should_guard_update_route`
(app/conversation/agent_voice_cli.py). The guard needs a recently committed
reminder in the session. A2 runs planning only, one sentence at a time, and
never executes a tool, so the session never holds a reminder. This evaluates
the real guard on all 96 sentences with a fresh session (no API calls).

Run from the project root:
    .venv-companion/bin/python -m eval.a2_route_guard_check
"""

from __future__ import annotations

import csv
import json
import tempfile
from pathlib import Path

from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools

CASES = Path("evaluation/data/router_cases.csv")


def main() -> int:
    rows = list(csv.DictReader(CASES.open(encoding="utf-8")))
    with tempfile.TemporaryDirectory() as tmp:
        tools = ReminderTools(ReminderStore(Path(tmp) / "reminders.db"))
        fired = [r["case_id"] for r in rows if tools.should_guard_update_route(r["text"])]
    out = {"cases": len(rows), "guard_fired": fired}
    Path("eval/results/a2_route_guard_check.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
