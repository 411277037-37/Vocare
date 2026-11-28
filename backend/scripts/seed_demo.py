from __future__ import annotations

import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import text, select


PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from app.config import settings  # noqa: E402
from app.database import (  # noqa: E402
    engine,
    require_local_development_database,
    transaction,
)
from app.services import VoCareService  # noqa: E402
from app.models import UserAccount  # noqa: E402
from scripts.seed_contacts import ensure_demo_contacts  # noqa: E402


def reset_demo_data() -> None:
    require_local_development_database("重設展示資料", settings)
    table_names = (
        "user_accounts",
        "messages",
        "alerts",
        "check_ins",
        "life_statuses",
        "reminders",
        "medication_records",
        "medications",
        "senior_family_links",
        "family_members",
        "seniors",
    )
    with engine.begin() as connection:
        connection.execute(
            text(f"TRUNCATE TABLE {', '.join(table_names)} RESTART IDENTITY CASCADE")
        )


def main() -> None:
    try:
        require_local_development_database("建立展示資料", settings)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None

    service = VoCareService()
    with transaction() as session:
        accounts = {row.email: service._account_dict(row, session) for row in session.scalars(
            select(UserAccount).where(UserAccount.email.in_(["senior@vocare.demo", "family@vocare.demo"]))
        )}
    if len(accounts) == 2:
        ensure_demo_contacts(service)
        print("Demo 資料已存在，保留現有資料")
        return

    senior_account = accounts.get("senior@vocare.demo") or service.register_senior(
        {
            "name": "王志明",
            "birth_date": date(1952, 6, 18),
            "phone": "0912-345-678",
            "preferred_language": "zh-TW",
            "email": "senior@vocare.demo",
            "password": "SeniorDemo123!",
        }
    )
    family_account = accounts.get("family@vocare.demo") or service.register_family(
        {
            "name": "王小美",
            "relationship_label": "女兒",
            "phone": "0988-123-456",
            "email": "family@vocare.demo",
            "password": "FamilyDemo123!",
        }
    )
    senior_id = senior_account["profile_id"]
    family_member_id = family_account["profile_id"]
    if "senior@vocare.demo" not in accounts:
        # The demo senior can talk at once: 「直接對話」 listens without first visiting 設定.
        # Real accounts keep the privacy default (microphone off) until the senior turns it on.
        service.update_senior_settings(senior_id, {"microphone_enabled": True})
    service.link_family(
        {
            "senior_id": senior_id,
            "family_member_id": family_member_id,
            "can_view_health": True,
            "can_receive_alerts": True,
        }
    )
    ensure_demo_contacts(service)
    medication = service.create_medication(
        {
            "senior_id": senior_id,
            "name": "血壓藥",
            "dosage": "1 顆",
            "instruction": "早餐後服用",
            "reminder_times": ["08:00"],
        }
    )
    service.create_medication(
        {
            "senior_id": senior_id,
            "name": "維生素 D",
            "dosage": "1 顆",
            "instruction": "午餐後服用",
            "reminder_times": ["12:30"],
        }
    )
    local_timezone = ZoneInfo(settings.app_timezone)
    today = datetime.now(local_timezone).date()
    local_midnight = datetime.combine(today, time.min, tzinfo=local_timezone)
    medication_time = (local_midnight + timedelta(hours=8)).astimezone(timezone.utc)
    service.record_medication(
        {
            "medication_id": medication["id"],
            "scheduled_at": medication_time,
            "status": "taken",
            "taken_at": medication_time + timedelta(minutes=5),
            "note": "語音回報已服藥",
        }
    )
    service.create_check_in(
        {
            "senior_id": senior_id,
            "status": "safe",
            "note": "今天精神不錯",
            "checked_at": (local_midnight + timedelta(hours=9)).astimezone(
                timezone.utc
            ),
        }
    )
    service.create_reminder(
        {
            "senior_id": senior_id,
            "reminder_type": "appointment",
            "title": "回診提醒",
            "description": "下午回診，記得攜帶健保卡。",
            "scheduled_at": (local_midnight + timedelta(hours=18)).astimezone(
                timezone.utc
            ),
            "missed_after_minutes": 60,
        }
    )
    service.create_life_status(
        {
            "senior_id": senior_id,
            "category": "hydration",
            "amount_ml": 350,
            "note": "上午飲水",
            "recorded_at": (local_midnight + timedelta(hours=10)).astimezone(
                timezone.utc
            ),
        }
    )
    service.create_life_status(
        {
            "senior_id": senior_id,
            "category": "sleep",
            "sleep_hours": 7.5,
            "note": "昨晚睡眠",
            "recorded_at": (local_midnight + timedelta(hours=7)).astimezone(
                timezone.utc
            ),
        }
    )
    service.create_alert(
        {
            "senior_id": senior_id,
            "alert_type": "device",
            "severity": "warning",
            "title": "穿戴裝置電量偏低",
            "message": "目前剩餘 18%，建議協助長者充電。",
        }
    )
    service.create_message(
        {
            "senior_id": senior_id,
            "family_member_id": family_member_id,
            "sender_role": "family",
            "content": "爸爸，晚一點我會打電話給你。",
        }
    )

    print("VoCare PostgreSQL 展示資料建立完成")
    print(f"長者 ID: {senior_id}，帳號: senior@vocare.demo / SeniorDemo123!")
    print(f"家屬 ID: {family_member_id}，帳號: family@vocare.demo / FamilyDemo123!")


if __name__ == "__main__":
    main()
