"""VoCare 陪伴員 (Anam) endpoints of the web integration's Agent service; Anam itself is stubbed."""

import base64
import io
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.integration.server import Registry, create_app
from app.reminiscence import anam

TOKEN = "integration-test-token-01234567890"
HEADERS = {"Authorization": "Bearer " + TOKEN}


def wav(seconds, rate=24000):
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1); handle.setsampwidth(2); handle.setframerate(rate)
        handle.writeframes((np.sin(np.arange(int(seconds * rate)) / 20) * 8000).astype("<i2").tobytes())
    return out.getvalue()


class Speech:
    def __init__(self):
        self.said, self.voices = [], []

    async def speech_wav(self, text, voice=None):
        self.said.append(text)
        self.voices.append(voice)
        return wav(0.5)


@pytest.fixture
def service(monkeypatch, tmp_path):
    registry = Registry(database=None, stack_factory=lambda *a: None, speech=Speech())
    receipts = {}
    registry.receipt = lambda senior_id, request_id: receipts.get((senior_id, str(request_id)), {"state": "missing"})
    warmed = []
    monkeypatch.setattr(anam, "warm_posters", lambda directory: warmed.append(directory))
    monkeypatch.setattr(anam, "custom_avatars", lambda: [{"key": "11111111-2222-3333-4444-555555555555", "label": "陪伴員"}])
    monkeypatch.setattr("app.integration.server.ANAM_POSTERS", tmp_path)
    with TestClient(create_app(registry, TOKEN)) as client:
        yield client, registry, receipts, warmed


def test_without_a_key_the_faces_are_listed_but_not_configured(service, monkeypatch):
    client, *_ , warmed = service
    monkeypatch.setattr(anam, "api_key", lambda: "")
    info = client.get("/anam", headers=HEADERS).json()
    assert info["configured"] is False and info["default"] == "hana"
    assert [item["key"] for item in info["avatars"]] == list(anam.AVATARS)
    assert warmed == []
    assert client.get("/anam").status_code == 401


def test_with_a_key_the_account_s_own_face_comes_first_and_pictures_are_fetched_once(service, monkeypatch):
    client, *_ , warmed = service
    monkeypatch.setattr(anam, "api_key", lambda: "synthetic-key")
    for _ in range(2):
        info = client.get("/anam", headers=HEADERS).json()
    assert info["configured"] is True and info["avatars"][0]["label"] == "陪伴員"
    assert info["default"] == "11111111-2222-3333-4444-555555555555" and len(info["avatars"]) == 1 + len(anam.AVATARS)
    assert len(warmed) == 1


def test_session_token_and_a_failed_session(service, monkeypatch):
    client, *_ = service
    monkeypatch.setattr(anam, "session_token", lambda key: f"token-for-{key}")
    assert client.post("/anam/session", json={"avatar": "mei"}, headers=HEADERS).json() == {"session_token": "token-for-mei"}
    def fail(key):
        raise anam.AnamError("Anam 沒有開始連線")
    monkeypatch.setattr(anam, "session_token", fail)
    assert client.post("/anam/session", json={"avatar": "mei"}, headers=HEADERS).status_code == 503
    assert client.post("/anam/session", json={"avatar": "../x"}, headers=HEADERS).status_code == 422


def test_the_smiling_face_without_the_wave_is_the_default_when_the_account_has_it(service, monkeypatch):
    client, *_ = service
    monkeypatch.setattr(anam, "api_key", lambda: "synthetic-key")
    own = [{"key": "2b386d7e-7a57-4e85-9d70-7e2f36ff4e4f", "label": "陪伴員・揮手"},
           {"key": anam.PREFERRED_CUSTOM, "label": "陪伴員・微笑"}]
    monkeypatch.setattr(anam, "custom_avatars", lambda: own)
    assert client.get("/anam", headers=HEADERS).json()["default"] == anam.PREFERRED_CUSTOM


def test_poster_of_a_known_face_only(service, monkeypatch):
    client, *_ = service
    monkeypatch.setattr(anam, "poster", lambda key, directory: (b"\\xff\\xd8poster-" + key.encode(), "image/jpeg"))
    response = client.get("/anam/poster/hana", headers=HEADERS)
    assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
    assert response.content.endswith(b"poster-hana")
    assert client.get("/anam/poster/someone-else", headers=HEADERS).status_code == 404


def test_reply_sentences_become_16k_pcm_from_the_stored_reply_only(service):
    client, registry, receipts, _ = service
    identifier = "12345678-1234-4123-8123-123456789012"
    receipts[(3, identifier)] = {"state": "completed", "result": {"reply": "今天天氣很好。我們出去走走吧！", "spoken_text": "今天天氣很好。我們出去走走吧！"}}
    first = client.post("/anam/speech", json={"senior_id": 3, "request_id": identifier, "part": 0}, headers=HEADERS).json()
    assert first["parts"] == 2 and first["text"] == "今天天氣很好。" and first["seconds"] == 0.5
    assert len(base64.b64decode(first["audio"])) == 16000  # 0.5 s of 16 kHz PCM16
    second = client.post("/anam/speech", json={"senior_id": 3, "request_id": identifier, "part": 1}, headers=HEADERS).json()
    assert second["text"] == "我們出去走走吧！"
    assert registry.speech.said == ["今天天氣很好。", "我們出去走走吧！"]
    assert client.post("/anam/speech", json={"senior_id": 3, "request_id": identifier, "part": 2}, headers=HEADERS).status_code == 404
    assert client.post("/anam/speech", json={"senior_id": 4, "request_id": identifier}, headers=HEADERS).status_code == 409


def test_without_an_own_face_the_default_is_a_stock_face(service, monkeypatch):
    client, *_ = service
    monkeypatch.setattr(anam, "api_key", lambda: "synthetic-key")
    monkeypatch.setattr(anam, "custom_avatars", lambda: [])
    info = client.get("/anam", headers=HEADERS).json()
    assert info["default"] == "hana" and [item["key"] for item in info["avatars"]] == list(anam.AVATARS)


def test_the_senior_s_chosen_voice_reads_the_reply_and_unknown_voices_are_refused(service):
    from typing import get_args
    from app.integration.server import ReplyVoice
    from app.tts.registry import REPLY_VOICES
    assert get_args(ReplyVoice) == REPLY_VOICES and REPLY_VOICES[0] == "zf_xiaoxiao"
    client, registry, receipts, _ = service
    identifier = "12345678-1234-4123-8123-123456789012"
    receipts[(3, identifier)] = {"state": "completed", "result": {"reply": "早安。", "spoken_text": "早安。"}}
    assert client.post("/speech", json={"senior_id": 3, "request_id": identifier}, headers=HEADERS).status_code == 200
    assert client.post("/speech", json={"senior_id": 3, "request_id": identifier, "voice": "zm_yunjian"}, headers=HEADERS).status_code == 200
    assert client.post("/anam/speech", json={"senior_id": 3, "request_id": identifier, "voice": "zf_xiaoyi"}, headers=HEADERS).status_code == 200
    assert registry.speech.voices == [None, "zm_yunjian", "zf_xiaoyi"]
    # zf_xiaoni mispronounces 你好 and is not offered; anything outside the list never reaches the reader.
    for voice in ("zf_xiaoni", "en_heart", ""):
        assert client.post("/speech", json={"senior_id": 3, "request_id": identifier, "voice": voice}, headers=HEADERS).status_code == 422
        assert client.post("/anam/speech", json={"senior_id": 3, "request_id": identifier, "voice": voice}, headers=HEADERS).status_code == 422
    assert len(registry.speech.voices) == 3
