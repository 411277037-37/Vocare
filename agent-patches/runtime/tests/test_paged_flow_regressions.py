"""Concurrent pagination regressions using synthetic, isolated SQLite only."""

from datetime import timedelta
import json
from urllib.parse import quote

import pytest

from app.paging import decode_cursor, encode_cursor
from app.reminders.storage import ReminderStore
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore
from tests.test_family_contacts import get, session
from tests.test_reminiscence import add_photo
from tests.test_web_reminder_flow import NOW, resolve, request


@pytest.fixture
def reminders(tmp_path):
    store = ReminderStore(tmp_path / "reminders.db")
    for index in range(55):
        store.create(f"合成提醒 {index+1}", NOW + timedelta(minutes=index+1), now=NOW)
    return store


@pytest.mark.parametrize("operation", ["cancel", "complete"])
@pytest.mark.parametrize("position", [0, 49, 50])
def test_reminder_keyset_does_not_skip_after_another_tab_resolves(reminders, operation, position):
    first = reminders.management_cursor_page()
    target = reminders.management_cursor_page(limit=100)["rows"][position]
    resolve(reminders, target, operation)
    second = reminders.management_cursor_page(cursor=first["next_cursor"])
    expected = {row.id for row in reminders.management_cursor_page(limit=100)["rows"]}
    seen = {row.id for row in first["rows"]+second["rows"]}
    assert not expected-seen
    assert second["next_cursor"] is None and second["total"] == 54
    assert not {row.id for row in first["rows"]} & {row.id for row in second["rows"]}


def test_new_reminder_is_not_inserted_into_an_existing_cursor_snapshot(reminders):
    first = reminders.management_cursor_page()
    added = reminders.create("另一處新增", NOW + timedelta(seconds=30), now=NOW)
    second = reminders.management_cursor_page(cursor=first["next_cursor"])
    assert second["total"] == 55 and len(second["rows"]) == 5
    assert added.id not in {row.id for row in first["rows"]+second["rows"]}
    assert reminders.management_cursor_page()["rows"][0].id == added.id


def test_changed_schedule_invalidates_instead_of_silently_skipping(reminders):
    first = reminders.management_cursor_page()
    # Simulate a separately committed schedule edit, without any notification.
    with reminders._connect() as connection:
        connection.execute("UPDATE reminders SET remind_at=? WHERE id=51", ((NOW+timedelta(seconds=20)).isoformat(),))
    with pytest.raises(ValueError, match="排序已變更"):
        reminders.management_cursor_page(cursor=first["next_cursor"])


def test_history_new_resolution_invalidates_but_new_pending_inserts_are_excluded(reminders):
    rows = reminders.management_cursor_page(limit=100)["rows"]
    for row in rows:
        resolve(reminders, row, "cancel")
    first = reminders.management_cursor_page(scope="history")
    new = reminders.create("新提醒", NOW+timedelta(hours=3), now=NOW)
    assert len(reminders.management_cursor_page(scope="history",cursor=first["next_cursor"])["rows"]) == 5
    # An older reminder's history sort data must not silently move across the boundary.
    with reminders._connect() as connection:
        connection.execute("UPDATE reminders SET resolved_at=? WHERE id=1", ((NOW+timedelta(minutes=1)).isoformat(),))
    with pytest.raises(ValueError, match="分頁已失效"):
        reminders.management_cursor_page(scope="history",cursor=first["next_cursor"])
    assert new.id > max(row.id for row in first["rows"])


def test_reminder_cursor_cannot_be_reused_in_other_scope(reminders):
    with pytest.raises(ValueError):
        reminders.management_cursor_page(scope="history",cursor=reminders.management_cursor_page()["next_cursor"])


@pytest.mark.parametrize("changes", [{"max":True},{"id":0},{"id":2**63},{"v":True},
    {"key":float("nan")},{"key":10**1000},{"sort":[]},{"scope":"unknown"}])
def test_reminder_cursor_fields_are_bounded(reminders,changes):
    token = reminders.management_cursor_page()["next_cursor"]
    page = decode_cursor(token, {"v","scope","max","key","id","sort"})
    with pytest.raises(ValueError):
        reminders.management_cursor_page(cursor=encode_cursor({**page,**changes}))


@pytest.fixture
def stories(tmp_path):
    album = PhotoStore(tmp_path / "album")
    album.initialize()
    photo = add_photo(album,"合成大量故事")
    with album.connect() as connection:
        connection.executemany("INSERT INTO album_stories VALUES (?,?,?,?,?,?,?)", [
            (f"synthetic-{i}",photo["id"],f"合成故事 {i}","合成原話"*250,
             json.dumps([f"turn-{i}"]),"user_quote",NOW.isoformat()) for i in range(2000)
        ])
    return album,photo


def test_library_bounds_large_single_photo_and_reads_all_pages_without_duplicates(stories):
    album,_ = stories
    first = album.story_library()
    assert first["story_count"] == 2000 and first["photo_count"] == 1
    assert len(first["groups"][0]["stories"]) == 20
    assert len(json.dumps(first,ensure_ascii=False).encode()) < 70000
    seen, page, pages = set(),first,0
    while True:
        ids = [row["id"] for group in page["groups"] for row in group["stories"]]
        assert len(ids) <= 20 and not seen.intersection(ids)
        seen.update(ids); pages += 1
        if not page["next_cursor"]:
            break
        assert pages <= 100
        page = album.story_library(cursor=page["next_cursor"])
    assert len(seen) == 2000 and pages == 100


def test_library_deleted_earlier_story_does_not_shift_keyset(stories):
    album,photo = stories
    first = album.story_library()
    album.delete_story(photo["id"],first["groups"][0]["stories"][1]["id"])
    second = album.story_library(cursor=first["next_cursor"])
    assert second["groups"][0]["stories"][0]["id"] == "synthetic-1979"
    assert second["story_count"] == 1999


def test_library_new_stories_wait_for_refresh_and_head_reuse_invalidates(stories):
    album,photo = stories
    first = album.story_library()
    with album.connect() as connection:
        connection.execute("INSERT INTO album_stories VALUES (?,?,?,?,?,?,?)",
                           ("new",photo["id"],"新增","合成新原話",'["new"]',"user_quote",NOW.isoformat()))
    second = album.story_library(cursor=first["next_cursor"])
    assert second["story_count"] == 2000 and all(row["id"]!="new" for group in second["groups"] for row in group["stories"])
    album.delete_story(photo["id"],first["groups"][0]["stories"][0]["id"])
    with pytest.raises(ValueError,match="清單已變更"):
        album.story_library(cursor=first["next_cursor"])


@pytest.mark.parametrize("token",["not-base64","W10","e30","x"*2049])
def test_malformed_cursors_rejected_in_both_stores(tmp_path,token):
    album = PhotoStore(tmp_path / "album"); album.initialize()
    with pytest.raises(ValueError):
        album.story_library(cursor=token)
    with pytest.raises(ValueError):
        ReminderStore(tmp_path/"reminders.db").management_cursor_page(cursor=token)


@pytest.mark.parametrize("query",["?cursor=bad","?cursor=","?offset=2","?cursor=a&cursor=b","?limit=100000"])
def test_story_http_rejects_bad_or_unbounded_queries(tmp_path,query):
    album = PhotoStore(tmp_path); album.initialize()
    assert get(session(album),"/api/stories"+query)[0] == 400


@pytest.mark.parametrize("query",["?scope=pending&cursor=bad","?offset=50","?cursor=","?scope=pending&scope=history","?limit=10000"])
def test_reminder_http_rejects_bad_or_legacy_continuations(tmp_path,query):
    album = PhotoStore(tmp_path); album.initialize()
    value = request(AlbumRuntime(album),"/api/reminders"+query); value.do_GET()
    assert value.errors[0][0] == 400


def test_story_http_continuation_forwards_cursor_and_remains_session_guarded(stories):
    album,_ = stories
    status, first = get(session(album), "/api/stories")
    assert status == 200 and first["limit"] == 20
    status, second = get(session(album), "/api/stories?cursor="+quote(first["next_cursor"],safe=""))
    assert status == 200 and second["groups"][0]["stories"][0]["id"] == "synthetic-1979"
    assert len(second["groups"][0]["stories"]) == 20
    denied = request(AlbumRuntime(album),"/api/stories?cursor="+quote(first["next_cursor"],safe=""),session=False)
    denied.do_GET()
    assert denied.errors[0][0] == 403


def test_reminder_http_continuation_survives_another_tab_cancellation(reminders):
    album = PhotoStore(reminders.db_path.parent); album.initialize()
    runtime = AlbumRuntime(album,voice_enabled=False)
    value = request(runtime,"/api/reminders?scope=pending"); value.do_GET()
    status, first = value.errors[0]
    assert status == 200 and len(first["rows"]) == 50
    resolve(reminders, reminders.get(first["rows"][0]["id"]), "cancel")
    path = "/api/reminders?scope=pending&cursor="+quote(first["next_cursor"],safe="")
    value = request(runtime,path); value.do_GET()
    status, second = value.errors[0]
    assert status == 200 and [row["id"] for row in second["rows"]] == [51,52,53,54,55]
    assert second["next_cursor"] is None
    denied = request(runtime,path,session=False); denied.do_GET()
    assert denied.errors[0][0] == 403
