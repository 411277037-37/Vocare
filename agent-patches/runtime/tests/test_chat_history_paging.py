"""Bounded UI history with temporary SQLite only; no model/network/audio."""

import json

import pytest

from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore
from tests.test_reminiscence import add_photo
from tests.test_web_reminder_flow import request as make_request


def request(runtime, path, **kwargs):
    value = make_request(runtime, path, **kwargs)
    value.do_GET()
    return value.errors[0]


@pytest.fixture
def store(tmp_path):
    value = PhotoStore(tmp_path)
    value.initialize()
    return value


def seed(store, photo_id=None, count=123, start=1):
    # Timestamps intentionally tie; UI history follows insertion, not wall clock.
    table = "album_exchanges" if photo_id else "companion_exchanges"
    prefix = (photo_id or "general") + ":"
    base = int((photo_id or "0" * 32)[:12], 16) << 64
    ids = [f"{base + index:032x}" for index in range(start, start + count)]
    connection = store.connect()
    try:
        with connection:
            for index, exchange_id in enumerate(ids, start):
                values = [exchange_id, prefix + exchange_id, f"合成原話 {index}", f"合成回覆 {index}", "合成朗讀", "completed", "2026-10-17T00:00:00+00:00", "synthetic", "chat", "[]"]
                columns = "id,request_id,user_text,assistant_text,spoken_text,status,created_at,input_hash,route,sources"
                if photo_id:
                    columns += ",photo_id"
                    values.append(photo_id)
                connection.execute(f"INSERT INTO {table} ({columns}) VALUES ({','.join('?' for _ in values)})", values)
    finally:
        connection.close()
    return ids


@pytest.mark.parametrize("photo", [False, True])
@pytest.mark.parametrize("count", [0, 1, 49, 50, 51, 100, 123])
def test_recent_first_and_complete_backward_walk(store, photo, count):
    photo_id = add_photo(store)["id"] if photo else None
    ids = seed(store, photo_id, count)
    page = store.conversation_page(photo_id)
    assert [row["id"] for row in page["exchanges"]] == ids[-50:]
    assert page["history"]["latest_cursor"] == (ids[-1] if ids else None)
    collected = page["exchanges"]
    while page["history"]["has_more"]:
        page = store.conversation_page(photo_id, before=page["history"]["next_cursor"])
        assert len(page["exchanges"]) <= 50
        collected = page["exchanges"] + collected
    assert [row["id"] for row in collected] == ids
    assert page["history"]["next_cursor"] is None


@pytest.mark.parametrize("photo", [False, True])
def test_new_appends_do_not_shift_backward_page(store, photo):
    photo_id = add_photo(store)["id"] if photo else None
    ids = seed(store, photo_id)
    first = store.conversation_page(photo_id)
    seed(store, photo_id, count=60, start=124)
    second = store.conversation_page(photo_id, before=first["history"]["next_cursor"])
    assert [row["id"] for row in second["exchanges"]] == ids[23:73]


@pytest.mark.parametrize("photo", [False, True])
def test_incremental_refresh_pins_snapshot_and_never_omits_new_turns(store, photo):
    photo_id = add_photo(store)["id"] if photo else None
    ids = seed(store, photo_id)
    new_ids = seed(store, photo_id, count=123, start=124)
    page = store.conversation_page(photo_id, after=ids[-1])
    assert [row["id"] for row in page["exchanges"]] == new_ids[:50]
    assert page["history"]["until"] == new_ids[-1]
    seed(store, photo_id, count=4, start=247)
    collected = list(page["exchanges"])
    while page["history"]["has_more"]:
        page = store.conversation_page(photo_id, after=page["history"]["next_cursor"], until=page["history"]["until"])
        collected += page["exchanges"]
    assert [row["id"] for row in collected] == new_ids
    assert page["history"]["latest_cursor"] == new_ids[-1]
    empty = store.conversation_page(photo_id, after=new_ids[-1], until=new_ids[-1])
    assert empty["exchanges"] == [] and not empty["history"]["has_more"]
    assert empty["history"]["latest_cursor"] == new_ids[-1]


def test_scope_validation_and_nonexistent_boundaries(store):
    p, q = add_photo(store)["id"], add_photo(store)["id"]
    photo_turn = seed(store, p, count=1)[0]
    general_turn = seed(store, count=1)[0]
    for scope, cursor in [(q, photo_turn), (None, photo_turn), (p, general_turn), (None, "f" * 32)]:
        for direction in ("before", "after"):
            with pytest.raises(ValueError):
                store.conversation_page(scope, **{direction: cursor})
    with pytest.raises(KeyError):
        store.conversation_page("f" * 32)


@pytest.mark.parametrize("kwargs", [
    {"before":"bad"}, {"after":"' OR 1=1 --"}, {"before":None},
    {"before":"a" * 33}, {"before":"A" * 32}, {"until":"a" * 32},
    {"before":"a" * 32, "after":"b" * 32},
])
def test_invalid_cursor_inputs(store, kwargs):
    with pytest.raises(ValueError):
        store.conversation_page(**kwargs)


def test_reversed_forward_range_is_rejected(store):
    ids = seed(store, count=3)
    with pytest.raises(ValueError):
        store.conversation_page(after=ids[-1], until=ids[0])


def test_ids_survive_vacuum_and_deleted_earlier_turns(store):
    ids = seed(store)
    page = store.conversation_page()
    connection = store.connect()
    try:
        with connection:
            connection.execute("DELETE FROM companion_exchanges WHERE id=?", (ids[0],))
        connection.execute("VACUUM")
    finally:
        connection.close()
    older = store.conversation_page(before=page["history"]["next_cursor"])
    assert [row["id"] for row in older["exchanges"]] == ids[23:73]


def test_photo_story_and_model_context_never_need_full_chat_detail(store, monkeypatch):
    p = add_photo(store)["id"]
    ids = seed(store, p)
    monkeypatch.setattr(store, "detail", lambda *a: pytest.fail("Unbounded detail read"))
    story = store.save_story(p, [ids[101], ids[0]], "跨頁故事")
    assert story["turn_ids"] == [ids[0], ids[101]]
    assert story["content"] == "合成原話 1\n\n合成原話 102"
    assert store.context(p).stories == (story["content"],)
    assert len(store.history(p)) == 12  # UI pagination doesn't change model context.
    recent = store.conversation_page(p)
    assert next(row for row in recent["exchanges"] if row["id"] == ids[101])["saved"]
    older = store.conversation_page(p, before=ids[23])
    assert older["exchanges"][0]["saved"]
    store.delete_story(p, story["id"])
    assert not store.conversation_page(p, before=ids[23])["exchanges"][0]["saved"]


def test_sources_safety_and_read_only_history(store):
    ids = seed(store)
    connection = store.connect()
    try:
        with connection:
            connection.execute("UPDATE companion_exchanges SET sources=? WHERE id=?", (json.dumps([{"url":"https://example.org/education"}]), ids[0]))
            connection.execute("UPDATE companion_exchanges SET status='blocked_by_safety',user_text='' WHERE id=?", (ids[1],))
        statements = []
        connection.set_trace_callback(statements.append)
        original = store.connect
        store.connect = lambda: connection
        page = store.conversation_page(before=ids[23])
    finally:
        store.connect = original
    assert page["exchanges"][0]["sources"][0]["url"].startswith("https:")
    assert page["exchanges"][1]["user_text"] == ""
    assert not any(sql.upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE")) for sql in statements)


@pytest.mark.parametrize("photo", [False, True])
def test_http_default_is_bounded_and_paging_requires_session(store, photo):
    p = add_photo(store)["id"] if photo else None
    ids = seed(store, p)
    runtime = AlbumRuntime(store, voice_enabled=False)
    route = f"/api/photos/{p}" if p else "/api/conversation"
    code, first = request(runtime, route)
    assert code == 200 and len(first["exchanges"]) == 50
    code, older = request(runtime, route + "?before=" + first["history"]["next_cursor"])
    assert code == 200 and older["exchanges"][-1]["id"] == ids[72]
    assert request(runtime, route + "?before=" + ids[1], session=False)[0] == 403


@pytest.mark.parametrize("query", ["before=", "before=bad", "before=a&before=b", "limit=500000", "after=&until=", "until=" + "a" * 32])
def test_http_rejects_ambiguous_or_unbounded_parameters(store, query):
    assert request(AlbumRuntime(store, voice_enabled=False), "/api/conversation?" + query)[0] == 400


def test_photo_history_query_uses_ordered_index(store):
    p = add_photo(store)["id"]
    seed(store, p)
    plan = store._query("EXPLAIN QUERY PLAN SELECT * FROM album_exchanges WHERE photo_id=? AND rowid<? ORDER BY rowid DESC LIMIT 51", (p, 100))
    assert any("idx_album_exchange_history" in row["detail"] for row in plan)
    assert not any("TEMP B-TREE" in row["detail"] for row in plan)


def test_ten_thousand_turns_still_return_only_fifty_without_full_detail(store, monkeypatch):
    seed(store, count=10000)
    monkeypatch.setattr(store, "general_detail", lambda: pytest.fail("Unbounded general history"))
    code, page = request(AlbumRuntime(store, voice_enabled=False), "/api/conversation")
    assert code == 200 and len(page["exchanges"]) == 50
    assert page["exchanges"][0]["user_text"] == "合成原話 9951"
    assert len(json.dumps(page).encode()) < 100_000
