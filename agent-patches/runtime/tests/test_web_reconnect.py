"""Read-only receipt recovery and isolated session restart; no cloud or devices."""

import asyncio
import http.client
import json
from threading import Thread

import pytest

from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.server import AlbumServer
from app.reminiscence.storage import PhotoStore
from tests.test_reminiscence import add_photo, result
from tests.test_web_reminder_flow import request


@pytest.fixture
def app(tmp_path):
    store = PhotoStore(tmp_path / "isolated-reconnect")
    store.initialize()
    return AlbumRuntime(store, voice_enabled=False)


def read(app, query="request_id=synthetic-request", *, session=True):
    value = request(app, "/api/chat-status?" + query, session=session)
    value.do_GET()
    return value.errors[0]


@pytest.mark.parametrize("photo", [False, True])
def test_receipt_recovers_committed_general_or_photo_reply_without_model_or_writes(app, photo):
    photo_id = add_photo(app.store)["id"] if photo else None
    saved = app.store.record(photo_id, "合成已完成對話", "synthetic-request", result())
    before = app.store.db_path.read_bytes()
    code, data = read(app, "request_id=synthetic-request" + (f"&photo_id={photo_id}" if photo_id else ""))
    assert code == 200 and data == {
        "request_id": "synthetic-request", "photo_id": photo_id,
        "state": "completed", "exchange": saved,
    }
    assert app.store.db_path.read_bytes() == before
    assert app.stack is None and app.recognizer is None and app.tts is None
    assert app.reminder_scheduler is None


@pytest.mark.parametrize("photo", [False, True])
def test_absent_receipt_is_unconfirmed_not_failed_or_safe_to_repeat(app, photo):
    photo_id = add_photo(app.store)["id"] if photo else None
    code, data = read(app, "request_id=synthetic-request" + (f"&photo_id={photo_id}" if photo_id else ""))
    assert code == 200 and data["state"] == "unconfirmed" and data["exchange"] is None
    assert app.stack is None and app.store.general_detail()["exchanges"] == []


@pytest.mark.parametrize("saved_photo", [False, True])
def test_receipt_rejects_cross_scope_ids(app, saved_photo):
    photo_id = add_photo(app.store)["id"]
    app.store.record(photo_id if saved_photo else None, "合成範圍測試", "synthetic-request", result())
    code, data = read(app, "request_id=synthetic-request" + ("" if saved_photo else f"&photo_id={photo_id}"))
    assert code == 404 and "exchange" not in data
    assert "合成範圍測試" not in json.dumps(data, ensure_ascii=False)


@pytest.mark.parametrize("query", [
    "", "request_id=", "request_id=short", "request_id=" + "x" * 101,
    "request_id=synthetic-request&request_id=another-request",
    "request_id=synthetic-request&photo_id=",
    "request_id=synthetic-request&photo_id=p&photo_id=q",
    "request_id=synthetic-request&text=not-permitted-in-url",
])
def test_receipt_rejects_malformed_or_unknown_query_parameters(app, query):
    code, _ = read(app, query)
    assert code == 400 and app.stack is None


def test_receipt_requires_the_existing_same_site_session(app):
    code, data = read(app, session=False)
    assert code == 403 and data["code"] == "session_expired"
    assert app.stack is None


def test_invalid_origin_is_not_reported_as_a_reconnectable_expired_session(app):
    value = request(app, "/api/chat-status?request_id=synthetic-request")
    value.headers["Origin"] = "https://unrelated.example"
    value.do_GET()
    code, data = value.errors[0]
    assert code == 403 and "code" not in data


def test_expired_mutation_token_has_a_recoverable_code_but_does_not_run_chat(app):
    value = request(app, "/api/chat", {"text": "合成請求", "request_id": "synthetic-request"})
    value.headers.replace_header("X-Album-Token", "expired-synthetic-token")
    value.do_POST()
    assert value.errors[0][0] == 403 and value.errors[0][1]["code"] == "session_expired"
    assert app.store.general_detail()["exchanges"] == [] and app.stack is None


def test_deleted_photo_receipt_is_not_recovered_in_another_conversation(app):
    assert read(app, "request_id=synthetic-request&photo_id=missing-photo")[0] == 404


def test_receipt_read_handles_database_failure_without_returning_internal_details(app, monkeypatch):
    import sqlite3
    monkeypatch.setattr(app.store, "cached", lambda _: (_ for _ in ()).throw(sqlite3.OperationalError("synthetic private database path")))
    code, data = read(app)
    assert code == 503 and "private" not in json.dumps(data)


def test_real_http_restart_reissues_session_and_recovers_old_receipt_read_only(app):
    saved = app.store.record(None, "合成重啟前已完成對話", "synthetic-request", result())
    loop = asyncio.new_event_loop()
    server = AlbumServer(0, app, loop)  # Bind before starting any thread.
    worker = Thread(target=loop.run_forever)
    web = Thread(target=server.serve_forever)
    worker.start(); web.start()
    port = server.server_port
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    cookie = ""

    def get(path):
        connection.request("GET", path, headers={"Cookie": cookie})
        response = connection.getresponse()
        return response.status, json.loads(response.read()), response.getheader("Set-Cookie")

    try:
        code, bootstrap, cookies = get("/api/bootstrap")
        assert code == 200
        old_token = bootstrap["token"]; cookie = cookies.split(";", 1)[0]
        connection.close(); server.shutdown(); web.join(3); server.server_close()
        server = AlbumServer(port, app, loop)
        web = Thread(target=server.serve_forever); web.start()
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        code, data, _ = get("/api/chat-status?request_id=synthetic-request")
        assert code == 403 and data["code"] == "session_expired"
        code, bootstrap, cookies = get("/api/bootstrap")
        assert code == 200 and bootstrap["token"] != old_token
        cookie = cookies.split(";", 1)[0]
        code, data, _ = get("/api/chat-status?request_id=synthetic-request")
        assert code == 200 and data["state"] == "completed" and data["exchange"] == saved
        assert app.stack is None and len(app.store.general_detail()["exchanges"]) == 1
    finally:
        connection.close(); server.shutdown(); web.join(3); server.server_close()
        server.execute(app.close()); loop.call_soon_threadsafe(loop.stop); worker.join(3); loop.close()
