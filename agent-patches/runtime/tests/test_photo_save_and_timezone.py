"""Photo upload retry ownership and Taipei dashboard boundaries; synthetic data only."""

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from zoneinfo import ZoneInfo

import pytest

from app.reminiscence import overview
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore
from app.reminders.storage import ReminderStore
from tests.test_reminiscence import image_bytes
from tests.test_web_reminder_flow import request


@pytest.fixture
def album(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    return store


def test_upload_request_survives_reopen_without_duplicate_files(album):
    data, fields = image_bytes(), {"title": "合成照片"}
    first = album.add(data, fields, request_id="photo-upload-first")
    reopened = PhotoStore(album.data_dir)
    reopened.initialize()
    assert reopened.add(data, fields, request_id="photo-upload-first") == first
    assert len(reopened.list()) == 1
    assert sorted(path.name for path in album.media_dir.iterdir()) == [f"{first['id']}.display.jpg", f"{first['id']}.jpg", f"{first['id']}.thumb.jpg"]


def test_identical_uploads_are_allowed_for_distinct_intentional_operations(album):
    data = image_bytes()
    rows = [album.add(data, {"title": "合成照片"}, request_id=f"photo-operation-{index}") for index in range(2)]
    assert rows[0]["id"] != rows[1]["id"] and len(album.list()) == 2


@pytest.mark.parametrize("changed", ["metadata", "image"])
def test_upload_id_cannot_be_reused_for_other_evidence(album, changed):
    data, fields = image_bytes(), {"title": "合成照片"}
    first = album.add(data, fields, request_id="photo-upload-version")
    with pytest.raises(ValueError, match="不同內容"):
        album.add(data + b"synthetic difference" if changed == "image" else data,
                  {"title": "不同照片"} if changed == "metadata" else fields, request_id="photo-upload-version")
    assert album.list()[0]["id"] == first["id"] and len(album.list()) == 1


@pytest.mark.parametrize("request_id", ["", "short", [], True, "x" * 101, "\x00" * 8])
def test_invalid_upload_ids_never_write_files_or_rows(album, request_id):
    with pytest.raises(ValueError):
        album.add(image_bytes(), {"title": "合成照片"}, request_id=request_id)
    assert not album.list() and not list(album.media_dir.iterdir())


def test_concurrent_upload_retries_commit_one_photo(album):
    data = image_bytes()
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(lambda _: album.add(data, {"title": "合成照片"}, request_id="concurrent-upload"), range(8)))
    assert len({row["id"] for row in results}) == 1 and len(album.list()) == 1
    assert len(list(album.media_dir.iterdir())) == 3, "original, coverflow display copy and thumbnail"


def test_failed_upload_rolls_back_request_and_can_retry(album, monkeypatch):
    data = image_bytes()
    write = album._write_derivative
    with monkeypatch.context() as patch:
        # The display copy is already on disk when the thumbnail fails; both must go.
        def fail(image, photo_id, kind):
            if kind == "thumb":
                raise OSError("synthetic thumbnail failure")
            return write(image, photo_id, kind)
        patch.setattr(album, "_write_derivative", fail)
        with pytest.raises(OSError):
            album.add(data, {"title": "合成照片"}, request_id="retry-after-storage-error")
    assert not album.list() and not list(album.media_dir.iterdir())
    with sqlite3.connect(album.db_path) as connection:
        assert connection.execute("SELECT COUNT(*) FROM album_photo_requests").fetchone()[0] == 0
    album.add(data, {"title": "合成照片"}, request_id="retry-after-storage-error")
    assert len(album.list()) == 1


def test_additive_request_migration_keeps_legacy_photos_and_old_callers(album):
    first = album.add(image_bytes(), {"title": "舊照片"})
    with sqlite3.connect(album.db_path) as connection:
        connection.execute("DROP TABLE album_photo_requests")
    album.initialize()
    album.initialize()
    assert album.get(first["id"]) == first
    album.add(image_bytes(), {"title": "舊介面新增"})
    assert len(album.list()) == 2


def test_upload_api_forwards_request_id_and_keeps_authentication(album):
    runtime = AlbumRuntime(album, voice_enabled=False)
    body = {"title": "合成照片", "image_base64": base64.b64encode(image_bytes()).decode(), "request_id": "api-upload-first"}
    denied = request(runtime, "/api/photos", body, session=False)
    denied.do_POST()
    assert denied.errors[0][0] == 403 and not album.list()
    saved = []
    for _ in range(2):
        value = request(runtime, "/api/photos", body)
        value.do_POST()
        assert value.errors[0][0] == 201
        saved.append(value.errors[0][1]["photo"])
    assert saved[0] == saved[1] and len(album.list()) == 1
    conflict = request(runtime, "/api/photos", {**body, "title": "其他內容"})
    conflict.do_POST()
    assert conflict.errors[0][0] == 400 and len(album.list()) == 1


@pytest.mark.parametrize("server_timezone", ["UTC", "America/Los_Angeles", "Asia/Taipei"])
def test_dashboard_taipei_boundaries_do_not_follow_host_timezone(tmp_path, server_timezone):
    script = """
import json, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from app.reminiscence.storage import PhotoStore
from app.reminiscence.overview import today_overview
from app.reminders.storage import ReminderStore
from app.health.storage import HealthObservationStore
store = PhotoStore(Path(sys.argv[1])); store.initialize()
zone = ZoneInfo('Asia/Taipei')
now = datetime(2026, 10, 16, 23, 30, tzinfo=zone)
reminders = ReminderStore(store.data_dir / 'reminders.db')
times = [now.replace(hour=8, minute=0), now + timedelta(hours=1, minutes=15), now.replace(hour=0, minute=0) + timedelta(days=8)]
for index, at in enumerate(times):
    reminders.create('合成吃藥' if index == 0 else '合成提醒', at.astimezone(timezone.utc), now=now-timedelta(days=1))
HealthObservationStore(store.db_path).append_candidate({'type':'fact','content':'使用者今天睡不好','confidence':'high','sensitive':'health'}, '合成睡眠文字', 1, now=now.replace(hour=0, minute=15))
first = today_overview(store, now=now)
second = today_overview(store, now=now.astimezone(timezone.utc))
assert first == second
print(json.dumps({'now':first['now'], 'display':[(r['day'],r['time']) for r in first['reminders']], 'snapshots':[r['remind_at'] for r in first['reminders']], 'today':first['today_reminders'], 'medication':first['today_medication'], 'health_day':first['health'][0]['day']}))
"""
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path / "album")], cwd=root,
                            env={**os.environ, "TZ": server_timezone}, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    payload = json.loads(result.stdout)
    assert payload["now"] == "2026-10-16T23:30:00+08:00"
    assert payload["display"] == [["今天", "08:00"], ["明天", "00:45"]]
    assert payload["today"] == payload["medication"] == 1 and payload["health_day"] == "今天"
    assert all(value.endswith("+00:00") for value in payload["snapshots"])


def test_default_dashboard_clock_is_explicitly_taipei(album, monkeypatch):
    now = datetime(2026, 10, 16, 23, 30, tzinfo=ZoneInfo("Asia/Taipei"))
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz == ZoneInfo("Asia/Taipei")
            return now.astimezone(tz)
    monkeypatch.setattr(overview, "datetime", Clock)
    assert overview.today_overview(album)["now"] == now.isoformat()


def test_dashboard_rejects_an_ambiguous_naive_clock(album):
    with pytest.raises(ValueError, match="timezone-aware"):
        overview.today_overview(album, now=datetime(2026, 10, 16, 23, 30))
