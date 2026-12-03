"""Preview (and, only when asked for named rows, apply) the 2026-11-30 layered lifetimes to memories saved earlier.

Memories saved before 2026-11-30 kept the old lifetimes: persistence 0 expired the moment it was saved, a recent
symptom lasted 30 days, a timed event expired a day after its time. This tool shows what the new rules
(app/memory/temporal.py) would give each row. It never changes anything unless --apply is given together with an
explicit list of memory ids, and then it first writes the old values to a backup file.

    # dry run (default): a JSON and CSV report, nothing written to the database
    .venv-companion/bin/python scripts/memory_lifetime_migration.py --senior 1 --out <dir>
    # apply to named rows only (e.g. confirmed demo rows), keeping a backup of every old value
    .venv-companion/bin/python scripts/memory_lifetime_migration.py --senior 1 --out <dir> --apply --ids ids.json

Never revives a superseded row. An expired row that the new rules would keep current is only reported
("would_reactivate"); it is changed only with --allow-reactivate. Life stories and core memories keep no expiry.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.memory.temporal import TAIPEI, expires_at_for, memory_layer  # noqa: E402

TOOL_VERSION = "memory-lifetime-migration/1 (rules of 2026-11-30)"
FUZZY_DAYS = 45


def _parse(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def _iso(value):
    return value.astimezone(timezone.utc).isoformat() if value else None


def plan_row(row: dict, now: datetime) -> dict:
    said = _parse(row.get("observed_at"))
    flags = []
    if said is None:
        said = _parse(row.get("created_at"))
        flags.append("time_from_created_at")      # when it was said is not recorded; the save time stands in
    old = _parse(row.get("expires_at"))
    candidate = {"type": row["type"], "content": row["content"], "sensitive": row["sensitive"],
                 "event_time": row.get("event_time"), "persistence": row["persistence"]}
    named_day_until = None
    rule = memory_layer(candidate)
    if row["type"] == "event" and not row.get("event_time") and old is not None and said is not None:
        span = old - said
        local = old.astimezone(TAIPEI)
        if span < timedelta(days=FUZZY_DAYS - 1) and (local.hour, local.minute) == (0, 0) and row["persistence"] >= 1:
            # The old named-day rule ended an event at the midnight after the day after the named day.
            named_day_until = old
            rule = "episodic (named day, inferred from the old lifetime)"
            flags.append("named_day_inferred")
    if row["type"] == "life_story":
        new = None
        rule = "life_story (never expires)"
    elif said is None:
        new, rule = old, "unchanged (no time at all)"
        flags.append("no_time")
    else:
        new = expires_at_for(candidate, persistence=int(row["persistence"]), said_at=said,
                             named_day_until=named_day_until)
    status = row["status"]
    new_status = status
    if status == "active" and new is not None and new <= now:
        new_status = "expired"
    elif status == "expired" and (new is None or new > now):
        new_status = "would_reactivate"
    if status == "superseded":
        new_status, flags = "superseded", [*flags, "superseded_never_changed"]
    change = ("unchanged" if _iso(old) == _iso(new) else "extended" if (new is None or (old is not None and new > old))
              else "shortened" if old is not None else "now_expires")
    return {"id": row["id"], "type": row["type"], "persistence": row["persistence"], "sensitive": row["sensitive"],
            "content": row.get("content"), "status": status, "said_at": _iso(said), "old_expires_at": _iso(old),
            "new_expires_at": _iso(new), "rule": rule, "reason": _reason(rule, row, old, new), "change": change,
            "status_after": new_status, "flags": flags}


def _reason(rule: str, row: dict, old, new) -> str:
    """Why the lifetime changes, in the words the review list uses."""
    if _iso(old) == _iso(new):
        return "不變"
    if row["type"] == "life_story":
        return "往事不到期"
    if row["type"] == "event":
        if "named day" in rule:
            return "只有日期的事件：舊規則到該日隔天結束，新規則保留到該日之後一週"
        if row.get("event_time"):
            return "有時間的事件：舊規則事件後 1 天到期，新規則事件後 7 天（結果未確認前不視為完成）"
        if int(row["persistence"]) == 0:
            return "已過去的事件：舊規則存進去就到期，新規則到說的那天結束"
        return "模糊時間的事件：45 天，由說的時候起算"
    if rule == "working":
        return "只限今天的狀態：舊規則存進去就到期，新規則到台北時間當天結束（此刻狀態 3 小時）"
    if rule == "contextual":
        if old is None:
            return "原本不到期；新規則判為近期狀態（由說的時候起算 14／30 天）"
        if new is not None and new < old:
            return "近期症狀或心情：舊規則 30 天，新規則 14 天"
        return "近期狀態或變化：舊規則存進去就到期，新規則由說的時候起算 14／30 天"
    if rule == "core":
        return "核心資訊：不自動到期"
    return rule


def load_rows(args) -> list[dict]:
    if args.sqlite:
        import sqlite3
        connection = sqlite3.connect(args.sqlite)
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute("SELECT * FROM memories ORDER BY id")]
    from app.integration.postgres import Database
    secrets = json.loads(Path(args.secrets).read_text())
    database = Database(f"postgresql://vocare_runtime:{secrets['database_password']}@127.0.0.1:{args.port}/{args.database}")
    with database.transaction(args.senior) as connection:
        return [dict(row) for row in connection.raw.execute("SELECT * FROM memories ORDER BY id").fetchall()]


def apply(args, plans: list[dict], ids: set[int], out: Path) -> int:
    chosen = [plan for plan in plans if plan["id"] in ids and plan["change"] != "unchanged"
              and plan["status"] != "superseded"
              and (plan["status_after"] != "would_reactivate" or args.allow_reactivate)]
    backup = out / "applied_backup.json"
    backup.write_text(json.dumps({"tool": TOOL_VERSION, "applied_at": datetime.now(timezone.utc).isoformat(),
                                  "senior": args.senior, "rows": chosen}, ensure_ascii=False, indent=1))
    from app.integration.postgres import Database
    secrets = json.loads(Path(args.secrets).read_text())
    database = Database(f"postgresql://vocare_runtime:{secrets['database_password']}@127.0.0.1:{args.port}/{args.database}")
    with database.transaction(args.senior) as connection:
        for plan in chosen:
            status = {"would_reactivate": "active"}.get(plan["status_after"], plan["status_after"])
            connection.raw.execute("UPDATE memories SET expires_at = %s, status = %s WHERE id = %s AND status <> 'superseded'",
                                   (plan["new_expires_at"], status, plan["id"]))
    return len(chosen)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--senior", type=int, default=1)
    parser.add_argument("--sqlite", help="a SQLite memory.db instead of the integration database")
    parser.add_argument("--secrets", default=str(ROOT / "VoCare-integration/.integration/local-secrets.json"))
    parser.add_argument("--port", type=int, default=55432)
    parser.add_argument("--database", default="vocare_integration", help="e.g. a restored *_test copy to rehearse on")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--ids", type=Path, help="JSON list of memory ids that may be changed (with --apply)")
    parser.add_argument("--confirmed-demo-ids", type=Path, help="JSON list of ids known to be demo data (report only)")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--allow-reactivate", action="store_true")
    args = parser.parse_args()
    if args.apply and (args.ids is None or args.sqlite):
        parser.error("--apply needs --ids and works on the integration database only")
    now = datetime.now(timezone.utc)
    rows = load_rows(args)
    demo = set(json.loads(args.confirmed_demo_ids.read_text())) if args.confirmed_demo_ids else set()
    plans = [plan_row(row, now) | {"confirmed_demo": row["id"] in demo} for row in rows]
    args.out.mkdir(parents=True, exist_ok=True)
    summary = {
        "tool": TOOL_VERSION, "generated_at": now.isoformat(), "senior": args.senior, "rows": len(plans),
        "by_change": {}, "by_status_after": {}, "flags": {}, "confirmed_demo_rows": sum(p["confirmed_demo"] for p in plans),
        "affected": sum(p["change"] != "unchanged" for p in plans), "dry_run": not args.apply,
    }
    for plan in plans:
        summary["by_change"][plan["change"]] = summary["by_change"].get(plan["change"], 0) + 1
        key = f"{plan['status']}->{plan['status_after']}"
        summary["by_status_after"][key] = summary["by_status_after"].get(key, 0) + 1
        for flag in plan["flags"]:
            summary["flags"][flag] = summary["flags"].get(flag, 0) + 1
    (args.out / "plan.json").write_text(json.dumps({"summary": summary, "rows": plans}, ensure_ascii=False, indent=1))
    with (args.out / "plan.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=[key for key in plans[0] if key != "flags"] + ["flags"] if plans else ["id"])
        writer.writeheader()
        for plan in plans:
            writer.writerow({**plan, "flags": ";".join(plan["flags"])})
    if args.apply:
        summary["applied"] = apply(args, plans, set(json.loads(args.ids.read_text())), args.out)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
