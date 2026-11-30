"""Setup privacy, local diagnostics and synthetic tone. No cloud or real devices."""

import asyncio
import http.client
import io
import json
import os
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
import wave

import pytest

from app.reminiscence import setup
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.server import AlbumServer
from app.reminiscence.setup import CLOUD_CONSENT_VERSION, cloud_key_state, readiness, setup_tone
from app.reminiscence.storage import PhotoStore
from tests.old_web import needs_old_web
from tests.test_reminiscence import add_photo, result
from tests.test_web_reminder_flow import request


@needs_old_web
def test_frontend_and_backend_use_the_same_cloud_choice_version():
    source = (Path(__file__).resolve().parents[1] / "app/reminiscence/web/app.js").read_text()
    assert f'const CLOUD_CONSENT_VERSION = "{CLOUD_CONSENT_VERSION}";' in source


@pytest.mark.parametrize("content,expected", [
    ("", "missing"), ("# GROQ_API_KEY=synthetic-not-active", "missing"),
    ("GROQ_API_KEY=", "missing"), ("GROQ_API_KEY=''", "missing"),
    ("GROQ_API_KEY=\"\"", "missing"), ("OTHER_KEY=synthetic", "missing"),
    (" GROQ_API_KEY = synthetic-secret ", "configured"),
    ("GROQ_API_KEY='synthetic-secret'", "configured"),
    ("GROQ_API_KEY=\"synthetic-secret\"", "configured"),
    ("GROQ_API_KEY=\nGROQ_API_KEY=synthetic-secret", "configured"),
])
def test_key_diagnostic_matches_runtime_syntax_without_exporting_values(tmp_path, content, expected):
    path=tmp_path/"synthetic.env"; path.write_text(content)
    environment={}
    assert cloud_key_state(path,environment) == expected
    assert environment == {}


@pytest.mark.parametrize("kind", ["missing","oversized","invalid_utf8","unreadable"])
def test_key_diagnostic_handles_unavailable_files(tmp_path, monkeypatch, kind):
    path=tmp_path/"synthetic.env"
    if kind == "oversized": path.write_text("x"*65537)
    if kind == "invalid_utf8": path.write_bytes(b"\xff")
    if kind == "unreadable": monkeypatch.setattr(Path,"stat",lambda *a,**k: (_ for _ in ()).throw(PermissionError("synthetic private error")))
    assert cloud_key_state(path,{}) == ("missing" if kind == "missing" else "unknown")
    assert cloud_key_state(path,{"GROQ_API_KEY":"synthetic-environment-secret"}) == "configured"


@pytest.mark.parametrize("voice", [False,True])
@pytest.mark.parametrize("loaded", [False,True])
def test_readiness_is_sanitized_and_does_not_initialize_anything(tmp_path, monkeypatch, voice, loaded):
    store=PhotoStore(tmp_path/"not-created")
    runtime=AlbumRuntime(store,voice_enabled=voice)
    if loaded:
        runtime.recognizer=SimpleNamespace(is_loaded=True)
        runtime.tts=SimpleNamespace(_model=object())
    monkeypatch.setattr(setup.shutil,"which",lambda name: None)
    before=dict(os.environ)
    data=readiness(runtime,env_path=tmp_path/"absent.env",rag_path=tmp_path/"absent-index",environ={"GROQ_API_KEY":"synthetic-secret-never-return"})
    assert data["cloud_key_state"] == "configured"
    assert data["voice_enabled"] == voice and data["recognizer_loaded"] == loaded and data["speech_loaded"] == loaded
    assert not data["ffmpeg_available"] and not data["health_index_present"]
    assert data["notifications"] == {"enabled":False,"running":False}
    assert "synthetic-secret-never-return" not in json.dumps(data)
    assert str(tmp_path) not in json.dumps(data)
    assert dict(os.environ) == before and runtime.stack is None and runtime.reminder_scheduler is None
    assert not store.data_dir.exists()


def test_file_presence_and_ffmpeg_do_not_claim_model_readiness(tmp_path, monkeypatch):
    index=tmp_path/"synthetic-index"; index.touch()
    monkeypatch.setattr(setup.shutil,"which",lambda name:"/synthetic/path/ffmpeg")
    data=readiness(AlbumRuntime(PhotoStore(tmp_path)),env_path=tmp_path/"none",rag_path=index,environ={})
    assert data["health_index_present"] and data["ffmpeg_available"]
    assert not data["recognizer_loaded"] and not data["speech_loaded"]
    assert "/synthetic/path" not in json.dumps(data)


@pytest.fixture
def app(tmp_path,monkeypatch):
    monkeypatch.setattr(setup,"PROJECT_ROOT",tmp_path)
    monkeypatch.delenv("GROQ_API_KEY",raising=False)
    store=PhotoStore(tmp_path/"local-data"); store.initialize()
    return AlbumRuntime(store,voice_enabled=False)


def chat(app, photo, *, consent=None, text="合成的一般對話", request_id="setup-chat-request", session=True):
    path=f"/api/photos/{photo}/chat" if photo else "/api/chat"
    value=request(app,path,{"text":text,"request_id":request_id},session=session)
    if consent is not None: value.headers["X-VoCare-Cloud-Consent"]=consent
    value.do_POST()
    return value.errors[0]


@pytest.mark.parametrize("photo",[False,True])
@pytest.mark.parametrize("consent",[None,"","old-version","true"])
def test_new_chat_without_current_choice_never_reaches_runtime_or_persists_text(app,photo,consent):
    photo_id=add_photo(app.store)["id"] if photo else None
    code,data=chat(app,photo_id,consent=consent)
    assert code == 428 and data["code"] == "cloud_consent_required"
    assert data["consent_version"] == CLOUD_CONSENT_VERSION
    assert app.stack is None
    assert app.store.general_detail()["exchanges"] == []
    if photo_id: assert app.store.detail(photo_id)["exchanges"] == []


@pytest.mark.parametrize("photo",[False,True])
def test_current_choice_reaches_the_scoped_chat_only_after_authentication(app,photo):
    photo_id=add_photo(app.store)["id"] if photo else None
    calls=[]
    async def respond(text,request_id):
        calls.append((text,request_id))
        return app.store.record(photo_id,text,request_id,result())
    if photo_id:
        async def scoped(id,text,request_id):
            assert id == photo_id
            return await respond(text,request_id)
        app.chat=scoped
    else: app.general_chat=respond
    assert chat(app,photo_id,consent=CLOUD_CONSENT_VERSION,session=False)[0] == 403
    assert not calls
    assert chat(app,photo_id,consent=CLOUD_CONSENT_VERSION)[0] == 200
    assert len(calls) == 1 and app.stack is None


@pytest.mark.parametrize("photo",[False,True])
def test_cached_ack_can_be_recovered_after_revoking_cloud_choice(app,photo):
    photo_id=add_photo(app.store)["id"] if photo else None
    saved=app.store.record(photo_id,"合成的一般對話","setup-chat-request",result())
    code,data=chat(app,photo_id)
    assert code == 200 and data["exchange"]["id"] == saved["id"]
    assert app.stack is None
    assert chat(app,photo_id,text="不同的新內容")[0] == 400


@pytest.mark.parametrize("photo",[False,True])
def test_deterministic_urgent_safety_stays_local_without_cloud_choice(app,photo):
    photo_id=add_photo(app.store)["id"] if photo else None
    code,data=chat(app,photo_id,text="我現在胸痛")
    assert code == 200 and data["exchange"]["status"] == "blocked_by_safety"
    assert data["exchange"]["user_text"] == "" and app.stack is None


def test_cached_id_is_not_reusable_across_scopes_without_consent(app):
    app.store.record(None,"合成的一般對話","setup-chat-request",result())
    photo=add_photo(app.store)["id"]
    assert chat(app,photo)[0] == 400


@pytest.mark.parametrize("route",["/api/readiness","/api/setup-tone.wav"])
@pytest.mark.parametrize("session",[False,True])
def test_local_setup_endpoints_are_session_guarded_and_do_not_create_model_clients(app,route,session):
    value=request(app,route,session=session)
    sent=[]; value._send=lambda *args,**kwargs: sent.append(args)
    value.do_GET()
    if not session: assert value.errors[0][0] == 403
    elif route.endswith(".wav"):
        assert sent[0][0] == 200 and sent[0][2] == "audio/wav"
    else:
        assert value.errors[0][0] == 200 and value.errors[0][1]["cloud_key_state"] == "missing"
    assert app.stack is None and app.recognizer is None and app.tts is None


def test_tone_is_short_low_amplitude_mono_pcm_and_never_synthesized():
    import array
    content=setup_tone()
    assert content is setup_tone()
    with wave.open(io.BytesIO(content),"rb") as wav:
        assert wav.getnchannels() == 1 and wav.getsampwidth() == 2 and wav.getframerate() == 16000
        assert wav.getnframes() == 6400
        samples=array.array("h",wav.readframes(wav.getnframes()))
    assert 0 < max(abs(value) for value in samples) < 3000


def test_local_reminder_and_memory_reads_do_not_require_cloud_choice(app):
    for path in ("/api/reminders","/api/memories","/api/conversation"):
        value=request(app,path); value.do_GET()
        assert value.errors[0][0] == 200
    assert app.stack is None


def test_real_http_setup_and_cloud_choice_handshake(app):
    async def synthetic(text,request_id): return app.store.record(None,text,request_id,result())
    app.general_chat=synthetic
    loop=asyncio.new_event_loop(); server=AlbumServer(0,app,loop)
    worker=Thread(target=loop.run_forever); web=Thread(target=server.serve_forever)
    worker.start(); web.start()
    connection=http.client.HTTPConnection("127.0.0.1",server.server_port,timeout=5)
    cookie=token=""
    def api(method,path,body=None,consent=None):
        headers={"Cookie":cookie,"X-Album-Token":token,"Content-Type":"application/json"}
        if consent is not None: headers["X-VoCare-Cloud-Consent"]=consent
        connection.request(method,path,body=json.dumps(body) if body is not None else None,headers=headers)
        response=connection.getresponse(); content=response.read()
        return response.status,json.loads(content) if "json" in response.getheader("Content-Type","") else content,response.getheader("Set-Cookie")
    try:
        _,boot,cookies=api("GET","/api/bootstrap"); cookie,token=cookies.split(";",1)[0],boot["token"]
        assert boot["cloud_consent_version"] == CLOUD_CONSENT_VERSION
        assert api("GET","/api/readiness")[1]["cloud_key_state"] == "missing"
        assert api("GET","/api/setup-tone.wav")[1][:4] == b"RIFF"
        body={"text":"合成的授權測試","request_id":"http-setup-request"}
        assert api("POST","/api/chat",body)[0] == 428
        code,saved,_=api("POST","/api/chat",body,consent=CLOUD_CONSENT_VERSION)
        assert code == 200
        assert api("POST","/api/chat",body)[1] == saved
        assert app.stack is None and app.reminder_scheduler is None
    finally:
        connection.close(); server.shutdown(); web.join(3)
        server.server_close(); server.execute(app.close())
        loop.call_soon_threadsafe(loop.stop); worker.join(3); loop.close()
