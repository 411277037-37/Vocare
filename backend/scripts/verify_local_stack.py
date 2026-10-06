from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


PROJECT_ROOT = Path(__file__).resolve().parent.parent
API_ROOT = os.getenv("VOCARE_LOCAL_API_URL", "http://127.0.0.1:8000")
API_BASE = f"{API_ROOT}/api/v1"


def api_request(
    path: str,
    *,
    method: str = "GET",
    token: str | None = None,
    payload: dict[str, Any] | None = None,
) -> Any:
    headers = {"Content-Type": "application/json", "X-VoCare-CSRF": "1"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"{API_BASE}{path}",
        data=json.dumps(payload).encode("utf-8") if payload is not None else None,
        headers=headers,
        method=method,
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            body = response.read()
            return json.loads(body) if body else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {path} 失敗：HTTP {exc.code} {detail}") from exc


def login(role: str) -> dict[str, Any]:
    credentials = (
        {"email": "senior@vocare.demo", "password": "SeniorDemo123!"}
        if role == "senior"
        else {"email": "family@vocare.demo", "password": "FamilyDemo123!"}
    )
    return api_request("/auth/login", method="POST", payload=credentials)


def start_api() -> subprocess.Popen[bytes]:
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8000",
        ],
        cwd=PROJECT_ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(80):
        if process.poll() is not None:
            raise RuntimeError("FastAPI 啟動失敗")
        try:
            with urllib.request.urlopen(f"{API_ROOT}/health/ready", timeout=0.25) as response:
                if response.status == 200:
                    return process
        except (OSError, urllib.error.URLError):
            time.sleep(0.1)
    process.terminate()
    raise RuntimeError("FastAPI 就緒檢查逾時")


def stop_api(process: subprocess.Popen[bytes]) -> None:
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main() -> None:
    sys.path.insert(0, str(PROJECT_ROOT))
    from app.database import require_local_development_database

    require_local_development_database("本機寫入驗證")
    local_timezone = ZoneInfo("Asia/Taipei")
    today = datetime.now(local_timezone).date().isoformat()
    marker = f"本機前後端串接驗證 {datetime.now(local_timezone).strftime('%H:%M:%S')}"
    process = start_api()
    try:
        senior = login("senior")
        family = login("family")
        senior_token = senior["access_token"]
        family_token = family["access_token"]
        senior_id = senior["user"]["profile_id"]

        reminder = api_request(
            "/reminders",
            method="POST",
            token=senior_token,
            payload={
                "senior_id": senior_id,
                "reminder_type": "appointment",
                "title": marker,
                "description": "由本機整合測試建立",
                "scheduled_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                "missed_after_minutes": 60,
            },
        )
        family_reminders_before_restart = api_request(
            f"/seniors/{senior_id}/reminders?limit=100",
            token=family_token,
        )
        api_request(
            "/life-statuses",
            method="POST",
            token=senior_token,
            payload={
                "senior_id": senior_id,
                "category": "meal",
                "meal_status": "finished",
                "note": "本機整合測試",
            },
        )
        check_in = api_request(
            "/check-ins",
            method="POST",
            token=senior_token,
            payload={
                "senior_id": senior_id,
                "status": "safe",
                "note": "本機整合測試",
            },
        )
        schedule = api_request(
            f"/seniors/{senior_id}/medication-schedule?date={today}",
            token=senior_token,
        )
        pending = next(
            (
                item
                for item in schedule
                if item["status"] in {"pending", "snoozed", "missed"}
            ),
            None,
        )
        if pending is None:
            raise RuntimeError("找不到可更新的今日用藥紀錄")
        api_request(
            f"/medication-records/{pending['id']}",
            method="PATCH",
            token=senior_token,
            payload={"status": "taken", "note": "本機整合測試"},
        )
        summary_before_restart = api_request(
            f"/seniors/{senior_id}/daily-summary?date={today}",
            token=family_token,
        )
    finally:
        stop_api(process)

    process = start_api()
    try:
        senior_after_restart = login("senior")
        family_after_restart = login("family")
        reminders_after_restart = api_request(
            f"/seniors/{senior_id}/reminders?limit=100",
            token=family_after_restart["access_token"],
        )
        summary_after_restart = api_request(
            f"/seniors/{senior_id}/daily-summary?date={today}",
            token=family_after_restart["access_token"],
        )
    finally:
        stop_api(process)

    persisted = any(
        item["id"] == reminder["id"] and item["title"] == marker
        for item in reminders_after_restart
    )
    if not persisted:
        raise RuntimeError("照顧端在重新啟動後找不到老人端建立的提醒")
    family_saw_reminder_immediately = any(
        item["id"] == reminder["id"] and item["title"] == marker
        for item in family_reminders_before_restart
    )
    if not family_saw_reminder_immediately:
        raise RuntimeError("照顧端未立即讀到老人端建立的提醒")
    if check_in["status"] != "safe":
        raise RuntimeError("平安回報未正確寫入")
    if summary_after_restart["meals_finished"] < 1:
        raise RuntimeError("生活回報未出現在家屬摘要")
    if summary_after_restart["medication_taken"] < 2:
        raise RuntimeError("用藥更新未在重新啟動後保留")

    print(
        json.dumps(
            {
                "status": "passed",
                "health": "ready",
                "senior_login": True,
                "family_login": True,
                "created_reminder_id": reminder["id"],
                "caregiver_saw_new_reminder_immediately": family_saw_reminder_immediately,
                "reminder_persisted_after_restart": persisted,
                "safe_check_in_id": check_in["id"],
                "medication_taken_before_restart": summary_before_restart[
                    "medication_taken"
                ],
                "medication_taken_after_restart": summary_after_restart[
                    "medication_taken"
                ],
                "meals_finished_after_restart": summary_after_restart[
                    "meals_finished"
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
