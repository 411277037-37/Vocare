"""Synthetic images and fake Groq responses only; never real photos or cloud."""

import asyncio
import base64
import io
import json
import sqlite3
from types import SimpleNamespace

from PIL import Image
import pytest

from app.memory.storage import MemoryStore
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore, SCHEMA
from app.reminiscence.vision import (
    DEFAULT_VISION_MODEL, DESCRIPTION_INSTRUCTIONS, PHOTO_VISION_CONSENT_VERSION,
    GroqPhotoDescriber, PhotoDescriptionConflict, PhotoDescriptionError,
    parse_description, prepare_vision_image,
)
from tests.test_reminiscence import add_photo, handler, image_bytes


@pytest.fixture
def album(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    return store


def upload(**changes):
    return {"consent_version": PHOTO_VISION_CONSENT_VERSION,
            "image_base64": base64.b64encode(image_bytes()).decode(), **changes}


class Describer:
    def __init__(self, text="三個人站在建築物前。"):
        self.calls = []
        self.text = text

    async def describe(self, image):
        self.calls.append(image)
        return self.text


def response(content='{"description":"照片裡有一棟建築。"}', *, finish="stop", **message_fields):
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish,
        message=SimpleNamespace(content=content, **message_fields))])


@pytest.mark.parametrize("format", ["JPEG", "PNG", "WEBP"])
def test_prepare_shrinks_reencodes_and_strips_private_metadata(format):
    source = io.BytesIO()
    exif = Image.Exif(); exif[270] = "private family identity"; exif[306] = "2000:01:01 00:00:00"
    Image.new("RGB", (2000, 1500), "#abc123").save(source, format=format, exif=exif)
    original = source.getvalue()
    prepared = prepare_vision_image(original)
    with Image.open(io.BytesIO(prepared)) as image:
        assert image.format == "JPEG" and image.size == (1280, 960)
        assert not image.getexif()
    assert b"private family identity" not in prepared
    assert source.getvalue() == original


@pytest.mark.parametrize("data", [b"", b"not an image", b"<svg/>", b"x" * (8 * 1024 * 1024 + 1), None],
                         ids=["empty", "invalid", "svg", "oversize", "wrong-type"])
def test_invalid_image_never_reaches_a_provider(data):
    with pytest.raises(ValueError):
        prepare_vision_image(data)


@pytest.mark.parametrize("rotation", [True, "90", 1, 360, None])
def test_invalid_rotation_is_rejected(rotation):
    with pytest.raises(ValueError):
        prepare_vision_image(image_bytes(), rotation)


def test_preparation_honours_orientation_without_changing_original():
    original = image_bytes()
    with Image.open(io.BytesIO(prepare_vision_image(original, 90))) as image:
        assert image.size == (30, 40)
    assert original == image_bytes()


def test_parser_accepts_only_one_complete_description():
    assert parse_description(response()) == "照片裡有一棟建築。"


@pytest.mark.parametrize("reply", [
    SimpleNamespace(choices=[]), response(finish="length"), response(finish=None),
    response(tool_calls=[{"function": "set_reminder"}]), response(refusal="no"),
    response("not JSON"), response('[]'), response('{"description":"x","people":"爸爸"}'),
    response('{"description":null}'), response('{"description":123}'),
    response(json.dumps({"description": "x" * 1001})), response('{"description":""}'),
    response('{"description":"  "}'), response(json.dumps({"description": "bad\x00text"})),
    response('<think>private</think>{"description":"caption"}'), response("x" * 8001),
])
def test_malformed_or_incomplete_model_text_is_not_exposed(reply):
    with pytest.raises(PhotoDescriptionError):
        parse_description(reply)


@pytest.mark.parametrize("model", [None, "synthetic/vision-model"])
def test_provider_uses_fixed_destination_no_sdk_retries_and_no_agent_context(monkeypatch, model):
    captured = {}
    monkeypatch.setenv("GROQ_API_KEY", "synthetic-test-key")
    monkeypatch.delenv("VOCARE_PHOTO_VISION_MODEL", raising=False)
    if model is not None:
        monkeypatch.setenv("VOCARE_PHOTO_VISION_MODEL", model)
    monkeypatch.setattr("app.llm.env.load_groq_env", lambda: None)

    class FakeClient:
        def __init__(self, **kwargs):
            captured["configuration"] = kwargs
            self.chat = SimpleNamespace(completions=self)
        async def __aenter__(self): return self
        async def __aexit__(self, *_): captured["closed"] = True
        async def create(self, **kwargs):
            captured["request"] = kwargs
            return response()

    monkeypatch.setattr("groq.AsyncGroq", FakeClient)
    prepared = prepare_vision_image(image_bytes())
    assert asyncio.run(GroqPhotoDescriber().describe(prepared)) == "照片裡有一棟建築。"
    assert captured["configuration"] == {"api_key":"synthetic-test-key", "base_url":"https://api.groq.com", "timeout":40, "max_retries":0}
    request = captured["request"]
    assert request["model"] == (model or DEFAULT_VISION_MODEL) and request["stream"] is False
    assert request["response_format"] == {"type":"json_object"} and "tools" not in request
    assert len(request["messages"]) == 2 and request["messages"][0]["content"] == DESCRIPTION_INSTRUCTIONS
    image_url = request["messages"][1]["content"][1]["image_url"]["url"]
    assert base64.b64decode(image_url.split(",", 1)[1]) == prepared
    assert captured["closed"] is True


def test_provider_missing_key_never_constructs_client(monkeypatch):
    monkeypatch.setattr("app.llm.env.load_groq_env", lambda: None)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr("groq.AsyncGroq", lambda **_: pytest.fail("must not construct a client"))
    with pytest.raises(PhotoDescriptionError, match="照片未送出"):
        asyncio.run(GroqPhotoDescriber().describe(b"synthetic"))


def test_provider_sdk_errors_never_expose_credentials_or_payload(monkeypatch, caplog):
    monkeypatch.setenv("GROQ_API_KEY", "synthetic-secret")
    monkeypatch.setattr("app.llm.env.load_groq_env", lambda: None)
    def fail(**_): raise RuntimeError("synthetic-secret and private image bytes")
    monkeypatch.setattr("groq.AsyncGroq", fail)
    with pytest.raises(PhotoDescriptionError) as failure:
        asyncio.run(GroqPhotoDescriber().describe(b"synthetic"))
    assert "synthetic-secret" not in str(failure.value) + caplog.text
    assert "private image bytes" not in str(failure.value) + caplog.text


@pytest.mark.parametrize("consent", [None, "", "old", True, "2026-10-17-v1"])
def test_analysis_requires_separate_versioned_photo_consent(album, consent):
    provider = Describer(); runtime = AlbumRuntime(album, photo_describer=provider)
    with pytest.raises(ValueError, match="照片傳送"):
        asyncio.run(runtime.describe_photo(upload(consent_version=consent)))
    assert not provider.calls and album.list() == []


def test_analysis_is_ephemeral_and_does_not_load_full_agent_or_write_any_records(album):
    provider = Describer(); runtime = AlbumRuntime(album, photo_describer=provider)
    before = album.db_path.read_bytes()
    draft = asyncio.run(runtime.describe_photo(upload()))
    assert draft == {"description":provider.text, "source":"ai_draft", "review_required":True, "photo_id":None, "photo_updated_at":None}
    assert len(provider.calls) == 1 and runtime.stack is None
    assert album.db_path.read_bytes() == before and album.list() == []
    assert sorted(path.name for path in album.data_dir.iterdir()) == ["memory.db", "photos"]


@pytest.mark.parametrize("changes", [
    {"image_base64":"https://example.org/private.jpg"}, {"image_base64":"!!!"},
    {"image_base64":None}, {"photo_id":"../../.env"}, {"image_url":"http://internal"},
    {"rotation":True}, {"rotation":1800}, {"notes":"must not send family context"},
])
def test_invalid_analysis_payload_is_rejected_without_model_calls(album, changes):
    provider = Describer(); runtime = AlbumRuntime(album, photo_describer=provider)
    with pytest.raises((ValueError, KeyError)):
        asyncio.run(runtime.describe_photo(upload(**changes)))
    assert not provider.calls


def test_existing_photo_analysis_uses_pinned_photo_and_unsaved_rotation(album):
    photo = add_photo(album); provider = Describer(); runtime = AlbumRuntime(album, photo_describer=provider)
    original = album.image_path(photo["id"]).read_bytes()
    draft = asyncio.run(runtime.describe_photo({"photo_id":photo["id"], "consent_version":PHOTO_VISION_CONSENT_VERSION,
        "expected_updated_at":photo["updated_at"], "rotation":90}))
    with Image.open(io.BytesIO(provider.calls[0])) as sent:
        assert sent.size == (30, 40) and not sent.getexif()
    assert draft["photo_id"] == photo["id"] and draft["photo_updated_at"] == photo["updated_at"]
    assert album.get(photo["id"])["rotation"] == 0 and album.get(photo["id"])["visual_description"] == ""
    assert album.image_path(photo["id"]).read_bytes() == original


def test_stale_existing_photo_is_not_transmitted(album):
    photo = add_photo(album); provider = Describer(); runtime = AlbumRuntime(album, photo_describer=provider)
    with pytest.raises(PhotoDescriptionConflict, match="尚未傳送"):
        asyncio.run(runtime.describe_photo({"photo_id":photo["id"], "consent_version":PHOTO_VISION_CONSENT_VERSION,
            "expected_updated_at":"old"}))
    assert not provider.calls


@pytest.mark.parametrize("operation", ["edit", "delete"])
def test_photo_changed_while_preparing_copy_is_rechecked_before_cloud(album, monkeypatch, operation):
    photo = add_photo(album); provider = Describer(); runtime = AlbumRuntime(album, photo_describer=provider)
    def prepare_then_change(data, rotation):
        prepared = prepare_vision_image(data, rotation)
        if operation == "edit":
            album.update(photo["id"], {"title":"updated while preparing"})
        else:
            album.delete(photo["id"])
        return prepared
    monkeypatch.setattr("app.reminiscence.vision.prepare_vision_image", prepare_then_change)
    with pytest.raises((PhotoDescriptionConflict, KeyError)):
        asyncio.run(runtime.describe_photo({"photo_id":photo["id"], "consent_version":PHOTO_VISION_CONSENT_VERSION,
            "expected_updated_at":photo["updated_at"]}))
    assert not provider.calls, "A photo changed/deleted before cloud dispatch must not be transmitted"


@pytest.mark.parametrize("operation", ["edit", "delete"])
def test_existing_photo_changed_during_analysis_never_receives_old_draft(album, operation):
    photo = add_photo(album)
    class ChangingProvider(Describer):
        async def describe(self, image):
            if operation == "edit": album.update(photo["id"], {"title":"new family text"})
            else: album.delete(photo["id"])
            return self.text
    runtime = AlbumRuntime(album, photo_describer=ChangingProvider())
    with pytest.raises((PhotoDescriptionConflict, KeyError)):
        asyncio.run(runtime.describe_photo({"photo_id":photo["id"], "consent_version":PHOTO_VISION_CONSENT_VERSION,
            "expected_updated_at":photo["updated_at"]}))


def test_parallel_analysis_fails_busy_without_queuing_or_resending(album):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        class BlockingProvider(Describer):
            async def describe(self, image):
                self.calls.append(image); entered.set(); await release.wait(); return self.text
        provider = BlockingProvider(); runtime = AlbumRuntime(album, photo_describer=provider)
        first = asyncio.create_task(runtime.describe_photo(upload()))
        await entered.wait()
        with pytest.raises(PhotoDescriptionConflict, match="沒有排入"):
            await runtime.describe_photo(upload())
        release.set(); await first
        assert len(provider.calls) == 1
    asyncio.run(scenario())


def test_unreviewed_description_is_not_saved_or_used_in_context(album):
    with pytest.raises(ValueError, match="核對"):
        album.add(image_bytes(), {"title":"test", "visual_description":"模型的草稿"})
    assert not album.list()
    photo = add_photo(album)
    with pytest.raises(ValueError, match="核對"):
        album.update(photo["id"], {"title":"test", "visual_description":"模型的草稿",
            "description_expected_updated_at":photo["updated_at"]})
    assert "模型的草稿" not in album.context(photo["id"]).prompt()


def test_reviewed_description_is_separate_from_family_text_stories_and_memory(album):
    photo = album.add(image_bytes(), {"title":"家屬的標題", "notes":"家屬補充", "visual_description":"三個人站在門口。",
        "visual_description_reviewed":True}, request_id="caption-add-request")
    assert photo["notes"] == "家屬補充" and photo["visual_description"] == "三個人站在門口。"
    context = json.loads(album.context(photo["id"]).prompt())
    assert context["家屬提供的照片背景（未由本人確認）"]["補充"] == "家屬補充"
    assert context["AI 輔助、家屬核對的照片描述（可能有誤，非本人記憶）"] == photo["visual_description"]
    assert context["使用者選擇保存的故事原話"] == []
    assert MemoryStore(album.db_path).all_memories() == [] and MemoryStore(album.db_path).pending_turns() == []


def test_reviewed_photo_retry_is_idempotent_but_changed_description_is_rejected(album):
    values = {"title":"test", "visual_description":"一棟建築。", "visual_description_reviewed":True}
    first = album.add(image_bytes(), values, request_id="photo-caption-id")
    assert album.add(image_bytes(), values, request_id="photo-caption-id")["id"] == first["id"]
    with pytest.raises(ValueError, match="不同內容"):
        album.add(image_bytes(), {**values,"visual_description":"另一棟建築。"}, request_id="photo-caption-id")
    assert len(album.list()) == 1


def test_legacy_metadata_updates_keep_description_and_explicit_removal_is_versioned(album):
    photo = album.add(image_bytes(), {"title":"test", "visual_description":"有一棵樹。", "visual_description_reviewed":True})
    updated = album.update(photo["id"], {"title":"new family title"})
    assert updated["visual_description"] == photo["visual_description"]
    with pytest.raises(PhotoDescriptionConflict):
        album.update(photo["id"], {"title":"old", "visual_description":"", "description_expected_updated_at":photo["updated_at"]})
    removed = album.update(photo["id"], {"title":"new family title", "visual_description":"", "description_expected_updated_at":updated["updated_at"]})
    assert removed["visual_description"] == ""


def test_unchanged_description_still_requires_current_version_to_prevent_lost_updates(album):
    photo = album.add(image_bytes(), {"title":"test", "visual_description":"樹。", "visual_description_reviewed":True})
    album.update(photo["id"], {"title":"new"})
    with pytest.raises(PhotoDescriptionConflict):
        album.update(photo["id"], {"title":"old", "visual_description":"樹。", "description_expected_updated_at":photo["updated_at"]})


def test_plain_photo_background_edit_rejects_a_stale_version_without_any_ai_description(album):
    photo = add_photo(album)
    latest = album.update(photo["id"], {"title":"new title", "notes":"另一個視窗的補充",
        "expected_updated_at":photo["updated_at"]})
    with pytest.raises(PhotoDescriptionConflict):
        album.update(photo["id"], {"title":"old title", "notes":"我的未送出草稿",
            "expected_updated_at":photo["updated_at"]})
    assert album.get(photo["id"])["notes"] == latest["notes"]


def test_photo_general_and_description_versions_cannot_disagree(album):
    photo = add_photo(album)
    with pytest.raises(PhotoDescriptionConflict):
        album.update(photo["id"], {"title":"test", "expected_updated_at":"stale-version",
            "description_expected_updated_at":photo["updated_at"], "visual_description":"tree",
            "visual_description_reviewed":True})
    assert album.get(photo["id"])["visual_description"] == ""


def test_plain_photo_version_is_checked_atomically_after_the_initial_read(album, monkeypatch):
    photo = add_photo(album); get = album.get; changed = False
    def change_after_read(photo_id):
        nonlocal changed
        captured = get(photo_id)
        if not changed:
            changed = True
            connection = album.connect()
            try:
                with connection:
                    connection.execute("UPDATE album_photos SET notes=?,updated_at=? WHERE id=?",
                        ("concurrent update", "concurrent-version", photo_id))
            finally:
                connection.close()
        return captured
    monkeypatch.setattr(album, "get", change_after_read)
    with pytest.raises(PhotoDescriptionConflict):
        album.update(photo["id"], {"title":"old snapshot", "notes":"must not overwrite",
            "expected_updated_at":photo["updated_at"]})
    assert get(photo["id"])["notes"] == "concurrent update"


@pytest.mark.parametrize("expected", [None, True, [], "old-version", ""])
def test_bad_plain_photo_versions_cannot_write(album, expected):
    photo = add_photo(album)
    with pytest.raises(PhotoDescriptionConflict):
        album.update(photo["id"], {"title":"must not write", "expected_updated_at":expected})
    assert album.get(photo["id"])["title"] == photo["title"]


def test_new_photo_version_field_can_guard_a_reviewed_caption_without_legacy_field(album):
    photo = add_photo(album)
    saved = album.update(photo["id"], {"title":"updated", "visual_description":"A tree.",
        "visual_description_reviewed":True, "expected_updated_at":photo["updated_at"]})
    assert saved["title"] == "updated" and saved["visual_description"] == "A tree."
    assert saved["updated_at"] != photo["updated_at"]


def test_http_stale_background_edit_can_read_latest_without_replaying_a_write(album):
    runtime = AlbumRuntime(album)
    photo = add_photo(album)
    latest = album.update(photo["id"], {"title":"new title", "notes":"new family note"})
    request = handler({"Host":"127.0.0.1:5186", "Cookie":"AlbumSession=test-token", "X-Album-Token":"test-token",
        "Content-Type":"application/json"}, runtime)
    request.path = f"/api/photos/{photo['id']}"
    request._body = lambda: json.dumps({"title":"stale title", "notes":"stale draft", "expected_updated_at":photo["updated_at"]}).encode()
    request.do_POST()
    assert request.errors[-1][0] == 409
    request.do_GET()
    code, data = request.errors[-1]
    assert code == 200 and data["photo"]["notes"] == latest["notes"]
    assert runtime.stack is None and not MemoryStore(album.db_path).pending_turns()


def test_additive_migration_preserves_old_photo_and_blank_description(tmp_path):
    connection = sqlite3.connect(tmp_path / "memory.db")
    with connection:
        connection.executescript(SCHEMA)
        connection.execute("INSERT INTO album_photos VALUES (?,?,?,?,?,?,?,?)", ("old", "old title", "", "", "", "old notes", "2026-01-01", "2026-01-01"))
    connection.close()
    store = PhotoStore(tmp_path); store.initialize(); store.initialize()
    assert store.get("old")["notes"] == "old notes" and store.get("old")["visual_description"] == ""


def post(runtime, values, **headers):
    request = handler({"Host":"127.0.0.1:5186", "Cookie":"AlbumSession=test-token", "X-Album-Token":"test-token",
        "Content-Type":"application/json", **headers}, runtime)
    request.server.execute = asyncio.run
    request.path = "/api/photo-description"
    request._body = lambda: json.dumps(values).encode()
    request.do_POST()
    return request.errors[-1]


def test_http_photo_consent_is_independent_from_cloud_chat_consent(album):
    provider = Describer(); runtime = AlbumRuntime(album, photo_describer=provider)
    assert post(runtime, upload(consent_version=None), **{"X-VoCare-Cloud-Consent":"2026-10-17-v1"})[0] == 428
    assert not provider.calls
    status, draft = post(runtime, upload())
    assert status == 200 and draft["review_required"] is True and len(provider.calls) == 1


@pytest.mark.parametrize("headers", [
    {"Cookie":""}, {"X-Album-Token":"wrong"}, {"Host":"evil.example"}, {"Origin":"https://evil.example"},
])
def test_http_photo_analysis_remains_same_origin_and_token_guarded(album, headers):
    provider = Describer(); runtime = AlbumRuntime(album, photo_describer=provider)
    assert post(runtime, upload(), **headers)[0] == 403 and not provider.calls


def test_http_analysis_returns_safe_unavailable_error_and_preserves_photo(album):
    class FailingProvider:
        async def describe(self, _): raise PhotoDescriptionError("安全的測試錯誤")
    runtime = AlbumRuntime(album, photo_describer=FailingProvider())
    assert post(runtime, upload()) == (503, {"error":"安全的測試錯誤", "code":"photo_description_unavailable"})
    assert album.list() == []


def test_reviewed_description_only_enters_current_photo_final_context_not_user_evidence(album):
    from app.agent.test_unified_planner import response_json
    from tests.test_text_agent_cli import _session
    photo = album.add(image_bytes(), {"title":"test", "visual_description":"caption-only-synthetic-marker",
        "visual_description_reviewed":True})
    other = add_photo(album)
    assert "caption-only-synthetic-marker" not in album.context(other["id"]).prompt()
    session, llm, client, _, _ = _session(album.data_dir, response_json(memory=False))
    async def scenario():
        await session.respond("這是我家的門口。", deliver=lambda _:None, photo_context=album.context(photo["id"]))
        assert session.memory._pending[0].user_text == "這是我家的門口。"
        assert session.history.turns[0]["content"] == "這是我家的門口。"
        await session.memory.shutdown()
    asyncio.run(scenario())
    system = llm.calls[0][0]["content"]
    assert "caption-only-synthetic-marker" in system and "非本人記憶" in system
    assert "caption-only-synthetic-marker" not in json.dumps(client.completions.calls)
    assert MemoryStore(album.db_path).all_memories() == []


def test_runtime_shutdown_drains_analysis_without_loading_models_or_accepting_new_work(album):
    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        class BlockingProvider(Describer):
            async def describe(self, image):
                self.calls.append(image); entered.set(); await release.wait(); return self.text
        provider = BlockingProvider(); runtime = AlbumRuntime(album, photo_describer=provider)
        analyzing = asyncio.create_task(runtime.describe_photo(upload()))
        await entered.wait()
        closing = asyncio.create_task(runtime.close()); await asyncio.sleep(0)
        assert not closing.done()
        with pytest.raises(ValueError, match="已關閉"):
            await runtime.describe_photo(upload())
        release.set(); await analyzing; await closing
        assert runtime.stack is None and len(provider.calls) == 1
    asyncio.run(scenario())


def test_real_http_opt_in_description_review_and_reload_flow(album):
    import http.client
    from threading import Thread
    from app.reminiscence.server import AlbumServer

    provider = Describer(); runtime = AlbumRuntime(album, voice_enabled=False, photo_describer=provider)
    loop = asyncio.new_event_loop(); server = AlbumServer(0, runtime, loop)
    worker = Thread(target=loop.run_forever); web = Thread(target=server.serve_forever)
    worker.start(); web.start()
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    cookie = token = ""
    def api(method, path, body=None):
        connection.request(method, path, body=json.dumps(body) if body is not None else None,
            headers={"Cookie":cookie, "X-Album-Token":token, "Content-Type":"application/json"})
        reply = connection.getresponse(); data = reply.read()
        return reply.status, json.loads(data), reply.getheader("Set-Cookie")
    try:
        code, boot, cookies = api("GET", "/api/bootstrap")
        assert code == 200 and boot["photo_vision_consent_version"] == PHOTO_VISION_CONSENT_VERSION
        cookie, token = cookies.split(";", 1)[0], boot["token"]
        assert api("POST", "/api/photo-description", upload(consent_version=None))[0] == 428
        assert not provider.calls
        code, draft, _ = api("POST", "/api/photo-description", upload())
        assert code == 200 and draft["review_required"] is True and len(provider.calls) == 1
        assert api("GET", "/api/photos")[1]["photos"] == []
        body = {**upload(), "title":"synthetic HTTP photo", "visual_description":draft["description"], "request_id":"http-caption-request"}
        assert api("POST", "/api/photos", body)[0] == 400
        body["visual_description_reviewed"] = True
        code, saved, _ = api("POST", "/api/photos", body)
        assert code == 201
        photo = api("GET", "/api/photos/" + saved["photo"]["id"])[1]["photo"]
        assert photo["visual_description"] == provider.text and photo["notes"] == ""
        assert runtime.stack is None and not MemoryStore(album.db_path).all_memories()
    finally:
        connection.close(); server.shutdown(); web.join(3)
        server.server_close(); server.execute(runtime.close())
        loop.call_soon_threadsafe(loop.stop); worker.join(3); loop.close()
