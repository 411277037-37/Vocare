"""The optional VoCare 陪伴員 (Anam). No network: Anam's API is replaced by stand-ins."""

import asyncio
import base64
import http.client
import io
import json
from threading import Thread
from types import SimpleNamespace
import wave

import httpx
import numpy as np
import pytest

from app.reminiscence import anam, setup
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.server import AlbumServer, content_security_policy
from app.reminiscence.storage import PhotoStore
from tests.old_web import WEB_DIR
from tests.test_reminiscence import result


def wav_bytes(seconds=0.5, rate=24000):
    samples = (np.sin(np.arange(int(seconds * rate)) / 8) * 8000).astype("<i2")
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setnchannels(1); file.setsampwidth(2); file.setframerate(rate); file.writeframes(samples.tobytes())
    return output.getvalue()


def test_the_key_comes_from_the_environment_or_the_ignored_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("ANAM_API_KEY", raising=False)
    env = tmp_path / ".env"
    assert anam.api_key(env) == ""
    env.write_text("GROQ_API_KEY=x\nANAM_API_KEY='abc=='\n")
    assert anam.api_key(env) == "abc=="
    monkeypatch.setenv("ANAM_API_KEY", "from-shell")
    assert anam.api_key(env) == "from-shell"


def test_csp_opens_anam_only_when_it_is_set_up():
    assert "anam.ai" not in content_security_policy(None)
    assert "connect-src 'self' https://api.anam.ai wss://*.anam.ai;" in content_security_policy(None, True)


def test_kokoro_wav_becomes_16_khz_pcm():
    pcm = anam.pcm16k(wav_bytes(0.5, 24000))
    assert len(pcm) == 2 * 8000
    assert np.abs(np.frombuffer(pcm, "<i2")).max() > 7000


def test_session_is_avatar_only_with_our_own_audio(monkeypatch):
    monkeypatch.setenv("ANAM_API_KEY", "secret")
    sent = {}
    def post(url, *, json, headers, timeout):
        sent.update(url=url, body=json, auth=headers["Authorization"])
        return SimpleNamespace(status_code=200, json=lambda: {"sessionToken": "token-1"})
    monkeypatch.setattr(anam.httpx, "post", post)
    assert anam.session_token("mei") == "token-1"
    persona = sent["body"]["personaConfig"]
    assert sent["url"].endswith("/v1/auth/session-token") and sent["auth"] == "Bearer secret"
    assert persona == {"avatarId": anam.AVATARS["mei"][0], "enableAudioPassthrough": True,
                       "avatarModel": anam.MODEL, "directorNotes": {"presetStyle": "warm"}}
    assert "voiceId" not in persona and "llmId" not in persona and "systemPrompt" not in persona
    with pytest.raises(ValueError):
        anam.session_token("not-a-stock-face")


@pytest.mark.parametrize("answer", [SimpleNamespace(status_code=401, json=dict), httpx.ConnectError("offline")])
def test_a_refused_or_unreachable_anam_is_an_anam_error(monkeypatch, answer):
    monkeypatch.setenv("ANAM_API_KEY", "secret")
    def post(*_args, **_kwargs):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(anam.httpx, "post", post)
    with pytest.raises(anam.AnamError):
        anam.session_token("hana")


def test_the_still_is_cut_from_the_lossless_source_when_it_matches(monkeypatch, tmp_path):
    # 2026-11-30: Anam's landscape still is a small lossy WebP; the same frame from the square source is sharper.
    from io import BytesIO

    from PIL import Image
    rng = np.random.default_rng(3)  # smooth like a photo: a coarse random picture scaled up
    source = Image.fromarray(rng.integers(0, 255, (8, 8, 3), dtype=np.uint8)).resize((96, 96), Image.BICUBIC)
    still = BytesIO()
    source.crop((0, 20, 96, 84)).save(still, format="JPEG", quality=60)  # cut off-centre, like the 11-21 face
    png = BytesIO()
    source.save(png, format="PNG")
    monkeypatch.setenv("ANAM_API_KEY", "secret")

    def get(url, **_kwargs):
        if "/v1/avatars/" in url:
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
                "landscapeImageUrl": "https://cdn.example/face.jpg", "sourceImageUrl": "https://cdn.example/source.png"})
        body, kind = (png.getvalue(), "image/png") if url.endswith("source.png") else (still.getvalue(), "image/jpeg")
        return SimpleNamespace(raise_for_status=lambda: None, content=body, headers={"content-type": kind})
    monkeypatch.setattr(anam.httpx, "get", get)
    data, kind = anam.poster("hana", tmp_path / "anam")
    assert kind == "image/webp" and (tmp_path / "anam" / "hana.webp").is_file()
    cut = np.asarray(Image.open(BytesIO(data)).convert("RGB"), dtype=float)
    assert cut.shape == (64, 96, 3)
    assert np.abs(cut - np.asarray(source.crop((0, 20, 96, 84)), dtype=float)).mean() < 3


def test_a_source_that_does_not_match_keeps_the_still(monkeypatch, tmp_path):
    from io import BytesIO

    from PIL import Image
    rng = np.random.default_rng(4)
    still = BytesIO()
    Image.fromarray(rng.integers(0, 255, (64, 96, 3), dtype=np.uint8)).save(still, format="JPEG")
    other = BytesIO()
    Image.fromarray(rng.integers(0, 255, (96, 96, 3), dtype=np.uint8)).save(other, format="PNG")
    monkeypatch.setenv("ANAM_API_KEY", "secret")

    def get(url, **_kwargs):
        if "/v1/avatars/" in url:
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
                "landscapeImageUrl": "https://cdn.example/face.jpg", "sourceImageUrl": "https://cdn.example/source.png"})
        body, kind = (other.getvalue(), "image/png") if url.endswith("source.png") else (still.getvalue(), "image/jpeg")
        return SimpleNamespace(raise_for_status=lambda: None, content=body, headers={"content-type": kind})
    monkeypatch.setattr(anam.httpx, "get", get)
    assert anam.poster("hana", tmp_path / "anam") == (still.getvalue(), "image/jpeg")


def test_no_key_means_no_session(monkeypatch, tmp_path):
    monkeypatch.delenv("ANAM_API_KEY", raising=False)
    monkeypatch.setattr(anam, "PROJECT_ENV", tmp_path / ".env")
    monkeypatch.setattr(anam.httpx, "post", lambda *a, **k: pytest.fail("no request without a key"))
    with pytest.raises(anam.AnamError):
        anam.session_token("hana")


def test_the_still_picture_is_read_once_then_kept(monkeypatch, tmp_path):
    monkeypatch.setenv("ANAM_API_KEY", "secret")
    calls = []
    def get(url, **_kwargs):
        calls.append(url)
        if "/v1/avatars/" in url:
            return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"landscapeImageUrl": "https://cdn.example/face.png"})
        return SimpleNamespace(raise_for_status=lambda: None, content=b"\x89PNG-face", headers={"content-type": "image/png"})
    monkeypatch.setattr(anam.httpx, "get", get)
    assert anam.poster("hana", tmp_path / "anam") == (b"\x89PNG-face", "image/png")
    assert anam.poster("hana", tmp_path / "anam") == (b"\x89PNG-face", "image/png")
    assert len(calls) == 2 and (tmp_path / "anam" / "hana.png").is_file()


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "PROJECT_ROOT", tmp_path)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    store = PhotoStore(tmp_path / "local-data"); store.initialize()
    return AlbumRuntime(store, voice_enabled=False)


MINE = "e6b90dae-8130-4b04-83ce-ad538284f010"


def serve(app, monkeypatch, key):
    monkeypatch.setattr(anam, "warm_posters", lambda *_: None)  # no background requests to Anam in tests
    monkeypatch.setattr(anam, "custom_avatars", lambda: [{"key": MINE, "label": "VoCare"}])
    if key:
        monkeypatch.setenv("ANAM_API_KEY", key)
    else:
        monkeypatch.delenv("ANAM_API_KEY", raising=False)
        monkeypatch.setattr(anam, "PROJECT_ENV", app.store.data_dir / ".env")
    loop = asyncio.new_event_loop(); server = AlbumServer(0, app, loop)
    worker = Thread(target=loop.run_forever); web = Thread(target=server.serve_forever)
    worker.start(); web.start()
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    session = {}
    def api(method, path, body=None):
        headers = {"Cookie": session.get("cookie", ""), "X-Album-Token": session.get("token", ""), "Content-Type": "application/json"}
        connection.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        response = connection.getresponse(); content = response.read()
        kind = response.getheader("Content-Type", "")
        return response.status, json.loads(content) if "json" in kind else content, response
    status, boot, response = api("GET", "/api/bootstrap")
    session.update(cookie=response.getheader("Set-Cookie").split(";", 1)[0], token=boot["token"])
    def close():
        connection.close(); server.shutdown(); web.join(3)
        server.server_close(); server.execute(app.close())
        loop.call_soon_threadsafe(loop.stop); worker.join(3); loop.close()
    return api, close, response


def test_without_a_key_the_companion_is_offered_as_unavailable(app, monkeypatch):
    api, close, boot = serve(app, monkeypatch, "")
    try:
        assert "anam.ai" not in boot.getheader("Content-Security-Policy")
        status, info, _ = api("GET", "/api/anam")
        assert status == 200 and info["configured"] is False and info["default"] in {a["key"] for a in info["avatars"]}
        status, error, _ = api("POST", "/api/anam/session", {"avatar": "hana"})
        assert status == 503 and error["code"] == "anam_unavailable"
    finally:
        close()


def test_with_a_key_the_reply_is_said_sentence_by_sentence_at_the_chosen_speed(app, monkeypatch):
    app.voice_enabled = True
    spoken = []
    async def speech_wav(text, speed=None):
        spoken.append((text, speed)); return wav_bytes(0.5)
    app.speech_wav = speech_wav
    exchange = app.store.record(None, "合成的問題", "anam-request", result(text="今天天氣很好，我們出去走走吧。你覺得呢？晚上早點休息。"))
    monkeypatch.setattr(anam.httpx, "post", lambda *a, **k: SimpleNamespace(status_code=200, json=lambda: {"sessionToken": "tok"}))
    api, close, boot = serve(app, monkeypatch, "secret")
    try:
        assert "https://api.anam.ai wss://*.anam.ai" in boot.getheader("Content-Security-Policy")
        info = api("GET", "/api/anam")[1]
        assert info["configured"] is True and info["avatars"][-1] == {"key": MINE, "label": "VoCare"}
        assert api("POST", "/api/anam/session", {"avatar": MINE})[1] == {"session_token": "tok"}
        if WEB_DIR.is_dir():  # the vendored script went with the removed page files
            assert api("GET", "/vendor/anam.js")[0] == 200
        assert api("POST", "/api/anam/session", {"avatar": "kevin"})[1] == {"session_token": "tok"}
        assert api("POST", "/api/anam/session", {"avatar": "../x"})[0] == 400
        first = api("POST", "/api/anam/speech", {"exchange_id": exchange["id"], "part": 0, "speed": 1.2})[1]
        assert first["parts"] >= 2 and first["part"] == 0 and first["seconds"] == 0.5
        assert len(base64.b64decode(first["audio"])) == 2 * 8000
        assert spoken[0][1] == 1.2 and spoken[0][0] in exchange["spoken_text"]
        assert api("POST", "/api/anam/speech", {"exchange_id": exchange["id"], "part": 99})[0] == 400
        assert api("POST", "/api/anam/speech", {"exchange_id": exchange["id"], "part": 0, "speed": 3})[0] == 400
    finally:
        close()


def test_the_accounts_own_faces_are_listed_and_cached(monkeypatch):
    monkeypatch.setenv("ANAM_API_KEY", "secret")
    monkeypatch.setitem(anam._custom, "read", None)
    calls = []
    stock = {"id": "30fa96d0-26c4-4e55-94a0-517025942e18", "displayName": "Cara", "createdByOrganizationId": None,
             "renderStyle": "realistic"}
    # A face named in CUSTOM_LABELS gets that name; a new one keeps its Anam name, or 「未命名」 without one.
    second, third = "0b6f7c2a-1d2e-4f30-8a41-5b6c7d8e9f01", "9a8b7c6d-5e4f-4a3b-9c2d-1e0f2a3b4c5d"
    def get(url, *, params, **_kwargs):
        calls.append(params)
        # The account's faces are "realistic" like the stock ones (2026-11-17) and may be on any page.
        rows = ([{"id": MINE, "displayName": "VoCare 10-23", "createdByOrganizationId": "org", "renderStyle": "realistic"}]
                + [stock] * (anam.AVATAR_PAGE_SIZE - 1) if params["page"] == 1
                else [stock, {"id": second, "displayName": " 新形象 ", "createdByOrganizationId": "org"},
                      {"id": third, "displayName": "", "createdByOrganizationId": "org"}])
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": rows})
    monkeypatch.setattr(anam.httpx, "get", get)
    mine = [{"key": MINE, "label": "陪伴員・揮手（10-23）"}, {"key": second, "label": "新形象"},
            {"key": third, "label": "未命名"}]
    assert anam.custom_avatars() == mine
    assert anam.custom_avatars() == mine
    assert [call["page"] for call in calls] == [1, 2] and all("renderStyle" not in call for call in calls)
    assert anam.avatar_id(MINE) == MINE
    for junk in ("../etc", "hana2", MINE.upper()):
        with pytest.raises(ValueError):
            anam.avatar_id(junk)


def test_faces_are_read_on_a_freshly_booted_computer(monkeypatch):
    """The cache once took "read at 0.0" as fresh while the clock was under 300 s (a new CI runner, a just-booted host)."""
    monkeypatch.setenv("ANAM_API_KEY", "secret")
    monkeypatch.setitem(anam._custom, "read", None)
    monkeypatch.setitem(anam._custom, "avatars", [])
    monkeypatch.setattr(anam.time, "monotonic", lambda: 12.0)
    rows = [{"id": MINE, "displayName": "x", "createdByOrganizationId": "org"}]
    monkeypatch.setattr(anam.httpx, "get", lambda *a, **k: SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"data": rows}))
    assert [face["key"] for face in anam.custom_avatars()] == [MINE]

