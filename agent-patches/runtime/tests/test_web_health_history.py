"""Read-only health history with synthetic evidence and temporary SQLite files."""

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import sqlite3
from typing import get_args
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pytest

from app.health.schemas import HealthCategory
from app.health.storage import HealthObservationStore
from app.reminiscence import health as health_module
from app.reminiscence.health import health_history
from app.reminiscence.overview import HEALTH_LABELS, today_overview
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore
from tests.test_web_reminder_flow import request

NOW = datetime(2026, 10, 17, 12, 30, tzinfo=ZoneInfo("Asia/Taipei"))


@pytest.fixture
def album(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    HealthObservationStore(store.db_path).initialize()
    return store


def observation(store, *, when=NOW, category="sleep", state="present", text="使用者昨晚睡不好", source="我昨晚睡不好", confidence="high", legacy_offset=False):
    connection = store.connect()
    try:
        with connection:
            return connection.execute(
                "INSERT INTO health_observations (memory_id,category,content,source_text,confidence,state,observed_at,created_at) VALUES (1,?,?,?,?,?,?,?)",
                (category, text, source, confidence, state, (when if legacy_offset else when.astimezone(timezone.utc)).isoformat(), NOW.astimezone(timezone.utc).isoformat()),
            ).lastrowid
    finally:
        connection.close()


def get_health(store, query=None, *, session=True):
    runtime = AlbumRuntime(store, voice_enabled=False, notifications_enabled=False)
    value = request(runtime, "/api/health" + ("?" + urlencode(query) if query else ""), session=session)
    value.do_GET()
    assert runtime.stack is None
    return value.errors[0]


def test_history_shows_all_dates_original_evidence_and_statuses_without_rewriting(album):
    for index, state in enumerate(["present", "uncertain", "absent", "resolved", "scheduled"]):
        observation(album, when=NOW-timedelta(days=20+index), state=state, text=f"使用者合成內容 {index}", source=f"合成來源 {index}")
    before = hashlib.sha256(album.db_path.read_bytes()).hexdigest()
    result = health_history(album, now=NOW)
    assert result["total"] == 5 and len(result["entries"]) == 5 and result["next_cursor"] is None
    assert [row["state"] for row in result["entries"]] == ["present", "uncertain", "absent", "resolved", "scheduled"]
    assert result["entries"][0]["source_text"] == "合成來源 0"
    assert result["entries"][0]["content"] == "合成內容 0"
    assert result["entries"][0]["observed_at_display"] == "2026/09/27 12:30"
    assert hashlib.sha256(album.db_path.read_bytes()).hexdigest() == before


def test_missing_database_and_missing_table_are_empty_without_creating_anything(tmp_path):
    store = PhotoStore(tmp_path / "not-created")
    assert health_history(store, now=NOW)["entries"] == [] and not store.data_dir.exists()
    store.data_dir.mkdir()
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("CREATE TABLE unrelated(value TEXT)")
    before = store.db_path.read_bytes()
    assert health_history(store, now=NOW)["total"] == 0
    assert store.db_path.read_bytes() == before


@pytest.mark.parametrize("zone", ["UTC", "America/Los_Angeles", "Asia/Taipei"])
def test_date_filters_are_inclusive_taipei_days_in_all_host_timezones(album, monkeypatch, zone):
    monkeypatch.setenv("TZ", zone)
    boundary = datetime(2026, 10, 16, tzinfo=ZoneInfo("Asia/Taipei"))
    times = [boundary-timedelta(microseconds=1), boundary, boundary+timedelta(days=1,microseconds=-1), boundary+timedelta(days=1)]
    ids = [observation(album, when=moment.astimezone(timezone.utc)) for moment in times]
    rows = health_history(album, start="2026-10-16", end="2026-10-16", now=NOW)["entries"]
    assert [row["id"] for row in rows] == [ids[2], ids[1]]


def test_legacy_offsets_sort_by_actual_time_not_timestamp_text(album):
    early = observation(album, when=datetime(2026,10,16,23,0,tzinfo=ZoneInfo("Asia/Taipei")),legacy_offset=True)
    late = observation(album, when=datetime(2026,10,16,16,0,tzinfo=timezone.utc))
    assert [row["id"] for row in health_history(album,now=NOW)["entries"]] == [late,early]


def test_microsecond_times_have_exact_order_and_do_not_include_future_evidence(album):
    newer = observation(album,when=NOW-timedelta(microseconds=1))
    older = observation(album,when=NOW-timedelta(microseconds=2))
    assert [row["id"] for row in health_history(album,now=NOW)["entries"]] == [newer,older]
    observation(album,when=NOW+timedelta(microseconds=1))
    assert health_history(album,now=NOW)["total"] == 2


def test_future_observation_time_is_not_displayed_as_already_recorded(album):
    present = observation(album,when=NOW)
    observation(album,when=NOW+timedelta(seconds=1))
    assert [row["id"] for row in health_history(album,now=NOW)["entries"]] == [present]


def test_default_clock_is_explicitly_taipei_not_host_local_time(album,monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            assert str(tz) == "Asia/Taipei"
            return NOW
    monkeypatch.setattr(health_module,"datetime",Clock)
    assert health_history(album)["as_of"] == NOW.astimezone(timezone.utc).isoformat()


def test_category_filters_have_true_totals_and_match_all_contract_categories(album):
    assert set(get_args(HealthCategory)) == set(HEALTH_LABELS)
    for category in HEALTH_LABELS:
        observation(album,category=category)
    result = health_history(album,category="mobility",now=NOW)
    assert result["total"] == 1 and result["entries"][0]["label"] == "行動"


def test_keyset_paging_beyond_fifty_and_same_time_ties(album):
    ids = [observation(album) for _ in range(113)]
    cursor, seen = "", []
    for size in [50,50,13]:
        page = health_history(album,cursor=cursor,now=NOW)
        assert page["total"] == 113 and len(page["entries"]) == size
        seen.extend(row["id"] for row in page["entries"])
        cursor = page["next_cursor"]
    assert cursor is None and seen == list(reversed(ids)) and len(set(seen)) == 113


def test_paging_survives_deleting_an_earlier_row_and_excludes_backdated_new_rows(album):
    ids = [observation(album,when=NOW-timedelta(seconds=index)) for index in range(55)]
    first = health_history(album,now=NOW)
    with sqlite3.connect(album.db_path) as connection:
        connection.execute("DELETE FROM health_observations WHERE id=?",(ids[0],))
        connection.execute("DELETE FROM health_observations WHERE id=?",(first["entries"][-1]["id"],))
    new_id = observation(album,when=NOW-timedelta(seconds=52,microseconds=1))
    second = health_history(album,cursor=first["next_cursor"],now=NOW+timedelta(seconds=1))
    assert [row["id"] for row in second["entries"]] == ids[50:]
    assert new_id not in {row["id"] for row in second["entries"]}
    assert second["total"] == 53 and second["as_of"] == first["as_of"]
    assert health_history(album,now=NOW+timedelta(seconds=1))["total"] == 54


@pytest.mark.parametrize("kwargs", [
    {"start":"2026-02-30"}, {"start":"20261001"}, {"end":"2026-13-01"}, {"start":False},
    {"end":"9999-12-31"}, {"start":"2026-10-18","end":"2026-10-17"},
    {"category":"sleep' OR 1=1--"}, {"category":None}, {"limit":0}, {"limit":101}, {"limit":True},
    {"now":datetime(2026,10,17)}, {"cursor":"not-a-cursor"}, {"cursor":"字"*2049}, {"cursor":False},
])
def test_invalid_queries_are_rejected_without_writing(album,kwargs):
    before = album.db_path.read_bytes()
    with pytest.raises(ValueError):
        health_history(album,**({"now":NOW}|kwargs))
    assert album.db_path.read_bytes() == before


@pytest.mark.parametrize("field,value", [("v",2),("id",True),("id",-1),("max",2**64),("at","2026-10-17T00:00:00"),("at","0001-01-01T00:00:00+08:00"),("asof","2999-01-01T00:00:00Z"),("filters",{})])
def test_invalid_cursor_payloads_are_rejected(album,field,value):
    observation(album); observation(album)
    cursor = health_history(album,limit=1,now=NOW)["next_cursor"]
    payload = json.loads(base64.urlsafe_b64decode(cursor+"="*(-len(cursor)%4)))
    payload[field] = value
    corrupted = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    with pytest.raises(ValueError,match="分頁已失效"):
        health_history(album,cursor=corrupted,now=NOW)


def test_a_cursor_cannot_be_reused_under_different_filters(album):
    observation(album); observation(album)
    cursor = health_history(album,limit=1,now=NOW)["next_cursor"]
    with pytest.raises(ValueError,match="分頁已失效"):
        health_history(album,category="sleep",cursor=cursor,now=NOW)


def test_web_history_requires_session_and_never_loads_the_model(album):
    observation(album,when=NOW-timedelta(days=2))
    assert get_health(album,session=False)[0] == 403
    status, result = get_health(album)
    assert status == 200 and result["total"] == 1


@pytest.mark.parametrize("query", [
    {"from":"bad"},{"from":"2026-02-30"},{"category":"bad"},{"offset":"1"},
    {"from":["2026-10-01","2026-10-02"]}, {"cursor":"bad"},
])
def test_api_bad_queries_have_safe_json_errors(album,query):
    if isinstance(query.get("from"),list):
        value = request(AlbumRuntime(album),"/api/health?from=2026-10-01&from=2026-10-02")
        value.do_GET(); status,result = value.errors[0]
    else:
        status,result = get_health(album,query)
    assert status == 400 and isinstance(result["error"],str)


def test_database_failures_return_a_sanitized_retryable_error(tmp_path):
    store = PhotoStore(tmp_path)
    store.db_path.write_bytes(b"synthetic private database failure marker")
    status,result = get_health(store)
    assert status == 503 and "synthetic private" not in result["error"]


def test_homepage_topic_counts_use_the_complete_window_including_denied_and_resolved(album):
    for index in range(9):
        observation(album,when=NOW-timedelta(days=2,minutes=index),state=["present","absent","resolved"][index%3])
    for index in range(6):
        observation(album,when=NOW-timedelta(minutes=index),category="mobility",text="使用者合成行動近況")
    observation(album,when=NOW-timedelta(days=20))
    result = today_overview(album,now=NOW)
    assert result["health_count"] == 15 and len(result["health"]) == 6
    assert {row["category"]:row["count"] for row in result["health_topics"]} == {"mobility":6,"sleep":9}
