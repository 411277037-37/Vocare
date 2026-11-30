"""LiveAvatar (HeyGen) free trial: can VoCare's own Mandarin speech drive a cloud avatar's lips?

A standalone page, separate from the VoCare app; nothing in the app changes. It uses LiveAvatar's
Avatar Only (LITE) mode: VoCare's text-to-speech (Kokoro, on this computer) makes the audio and
LiveAvatar only renders a face that speaks it. By default it runs in the free Sandbox: LiveAvatar's
stock avatar "Wayne", about one minute per session, no credits used.

What leaves the computer: the test sentence you type, as synthesised audio, and the API key in the
request headers. No family photo, conversation, memory or recording is sent.

    1. Put LIVEAVATAR_API_KEY=... in the project's .env (from https://app.liveavatar.com).
    2. .venv-companion/bin/python scripts/liveavatar_trial/trial.py
    3. Open http://127.0.0.1:5210/

livekit-client.umd.js is livekit-client 2.22.3 (Apache-2.0, LIVEKIT-LICENSE.txt), used by the page
to receive the avatar's video and sound.

The page can also turn your own photo into a Simli face (SIMLI_API_KEY in .env), in two steps so a
badly framed photo does not use up the plan's face slot (Hobby: one a month):
    1. Frame: the photo is uploaded to Simli and framed there (POST /faces/trinity/preprocess). Simli's
       API reference says this only checks that a slot is left; the page shows the framed picture.
       "Frame again at higher quality" re-runs it with retry=true (about 160 s instead of 25 s).
    2. Create, only after you confirm that picture: POST /faces/trinity with it and its target-ratio,
       which takes the slot, then GET /faces/trinity/generation_status until it is done.
The new face's ID is kept in data/avatar/simli_face.json. Only that one photo is sent, after you tick
that it is yours.

Anam (ANAM_API_KEY in .env; https://lab.anam.ai → Settings → API Keys) is the realistic option the
person chose on 2026-10-22. Its free plan makes unlimited avatars from one photo (POST /v1/avatars,
model cara-4). A session uses audio passthrough: Anam only renders the face (cara-4.1-express,
1152x768) and lip-syncs to the same 16 kHz PCM16 Kokoro speech this page makes for Simli, sent by the
browser through the Anam JavaScript SDK (vendor/anam, @anam-ai/js-sdk 4.27.1, MIT). Avatar IDs are kept
in data/avatar/anam_avatars.json.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import json
import re
import secrets
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import numpy as np
import websockets

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

API = __import__("os").environ.get("LIVEAVATAR_API_BASE", "https://api.liveavatar.com")  # a local fake in tests
SANDBOX_AVATAR = "dd73ea75-1218-4ef3-92ce-606d5f7fbc0a"  # "Wayne", the only avatar the Sandbox allows
SAMPLE_RATE = 24000  # LITE mode audio: PCM 16-bit, 24 kHz, mono, Base64, about 1-second chunks


SIMLI_API = __import__("os").environ.get("SIMLI_API_BASE", "https://api.simli.ai")
# SIMLI_FACE_FILE: tests with fake_simli.py point it elsewhere so a fake face never looks like yours
SIMLI_FACE_FILE = Path(__import__("os").environ.get("SIMLI_FACE_FILE") or PROJECT_ROOT / "data" / "avatar" / "simli_face.json")
SIMLI_PRESET_FACE = "tmp9i8bbq7c"  # the face in Simli's own examples: a legacy (oldest generation) face
# Trinity-2 (Simli's newest generation: waist-up, hands, 768 px by default) preset faces from
# https://docs.simli.com/api-reference/preset-faces (2026-10-22). Free to try, like the legacy one.
SIMLI_TRINITY2_PRESETS = {
    "asian-woman": "66d1f5af-9b9b-49e2-a97f-6f5f3d59a2d5",
    "asian-man": "03ce3ee8-db97-4150-a333-8f643d48fee9",
    "older-woman": "1d032d8b-0cff-4156-9f0d-f001f0738d9c",
}
SIMLI_RATE = 16000  # Simli lip-syncs to PCM 16-bit, 16 kHz, mono, sent as binary on its WebSocket
SIMLI_VERSIONS = {"GSA_2.0": "新一代 Trinity-2（半身）", "GSA_1.0": "Trinity-1（頭像，512×512）"}
FRAMED: collections.OrderedDict[str, dict] = collections.OrderedDict()  # framed photos waiting for "create"
FRAMED_LOCK = threading.Lock()


def env_value(name: str) -> str:
    """A value from the environment or the project's ignored .env; never printed."""
    import os
    if os.environ.get(name, "").strip():
        return os.environ[name].strip()
    try:
        for line in (PROJECT_ROOT / ".env").read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == name and value.strip():
                return value.strip().strip("'\"")
    except FileNotFoundError:
        pass
    return ""


def simli_frame(image: bytes, kind: str, retry: bool = False, version: str = "GSA_2.0") -> dict:
    """Step 1: Simli frames the photo the way the face will look. Uses no face slot. Tries the chosen
    generation first (Trinity-2 by default, the one the presets show); if the account has none of it
    left (403) it tries the other, and the page names the one used before anything is created."""
    key = env_value("SIMLI_API_KEY")
    if not key:
        raise RuntimeError("找不到 SIMLI_API_KEY，請先加到專案的 .env。")
    suffix = {"image/png": "png", "image/webp": "webp"}.get(kind, "jpg")
    refused = []
    with httpx.Client(base_url=SIMLI_API, timeout=300) as client:
        for version in sorted(SIMLI_VERSIONS, key=lambda name: name != version):
            label = SIMLI_VERSIONS[version]
            params = {"gsVersion": version, **({"retry": "true"} if retry else {})}
            framed = client.post("/faces/trinity/preprocess", params=params, headers={"x-simli-api-key": key},
                                 files={"image": (f"photo.{suffix}", image, kind)})
            if framed.status_code == 403:
                refused.append(label)
                continue
            if framed.status_code >= 400:
                raise RuntimeError(f"Simli 沒有接受這張照片（{framed.status_code}）：{framed.text[:300]}")
            break
        else:
            raise RuntimeError(f"Simli 說這個帳號目前沒有形象名額（{'、'.join(refused)} 都被拒絕）。"
                               "免費方案不含自訂形象；如果已經升級，可能是這個月的名額已經用掉。")
    content_type = framed.headers.get("content-type", "image/png").split(";")[0]
    draft = secrets.token_urlsafe(12)
    with FRAMED_LOCK:
        FRAMED[draft] = {"image": framed.content, "type": content_type, "version": version, "label": label,
                         "ratio": framed.headers.get("TARGET-RATIO", "")}
        while len(FRAMED) > 3:
            FRAMED.popitem(last=False)
    note = [f"{'、'.join(refused)} 沒有名額，改用 {label}"] if refused else []
    saved = json.loads(SIMLI_FACE_FILE.read_text()) if SIMLI_FACE_FILE.is_file() else {}
    return {"draft": draft, "label": label, "retry": retry, "existing_face": saved.get("face_id"),
            "warnings": note + [f"Simli 提醒：{text}" for text in json.loads(framed.headers.get("warnings") or "[]")],
            "preview": f"data:{content_type};base64," + base64.b64encode(framed.content).decode()}


def simli_face_create(draft: str) -> dict:
    """Step 2, after the person has looked at the framed picture: create the face from exactly that
    picture. This is the call that takes one of the plan's face slots."""
    key = env_value("SIMLI_API_KEY")
    if not key:
        raise RuntimeError("找不到 SIMLI_API_KEY，請先加到專案的 .env。")
    with FRAMED_LOCK:
        framed = FRAMED.pop(draft, None)
    if framed is None:
        raise ValueError("找不到這次裁好的照片（可能已過期或試用頁重開過），請再按一次「先裁切看看」。")
    suffix = {"image/jpeg": "jpg", "image/webp": "webp"}.get(framed["type"], "png")
    headers = {"x-simli-api-key": key, **({"target-ratio": framed["ratio"]} if framed["ratio"] else {})}
    with httpx.Client(base_url=SIMLI_API, timeout=120) as client:
        made = client.post("/faces/trinity", params={"gsVersion": framed["version"]}, headers=headers,
                           files={"image": (f"framed.{suffix}", framed["image"], framed["type"])})
    if made.status_code >= 400:
        with FRAMED_LOCK:  # nothing was created: keep the picture so the person can try again
            FRAMED[draft] = framed
        if made.status_code == 403:
            raise RuntimeError("Simli 說這個帳號目前沒有形象名額，形象沒有建立。")
        raise RuntimeError(f"Simli 沒有建立形象（{made.status_code}）：{made.text[:300]}")
    result = made.json()
    SIMLI_FACE_FILE.parent.mkdir(parents=True, exist_ok=True)
    SIMLI_FACE_FILE.write_text(json.dumps({"face_id": result["face_id"], "version": framed["version"],
                                           "created": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False))
    return {"face_id": result["face_id"], "message": result.get("message", ""),
            "warnings": list(result.get("warnings") or [])}


def simli_face_status() -> dict:
    key = env_value("SIMLI_API_KEY")
    saved = json.loads(SIMLI_FACE_FILE.read_text()) if SIMLI_FACE_FILE.is_file() else {}
    if not key:
        return {"has_key": False, "face_id": saved.get("face_id")}
    with httpx.Client(base_url=SIMLI_API, timeout=30) as client:
        params = {"face_id": saved["face_id"]} if saved.get("face_id") else {}
        status = client.get("/faces/trinity/generation_status", params=params, headers={"x-simli-api-key": key}).json()
    return {"has_key": True, "face_id": saved.get("face_id"), "status": status.get("status"),
            "queue_position": status.get("queue_position")}


def simli_session(face: str) -> dict:
    """A short-lived Simli session token (the API key stays here) and the WebSocket the page opens."""
    key = env_value("SIMLI_API_KEY")
    if not key:
        raise RuntimeError("找不到 SIMLI_API_KEY，請先加到專案的 .env。")
    if face == "mine":
        status = simli_face_status()
        if not status.get("face_id"):
            raise RuntimeError("還沒有你的形象，請先在上面上傳照片。")
        if status.get("status") != "completed":
            raise RuntimeError(f"你的形象還沒做好（目前：{status.get('status')}），可以先用 Simli 預設形象試。")
        face_id = status["face_id"]
    elif face in SIMLI_TRINITY2_PRESETS:
        face_id = SIMLI_TRINITY2_PRESETS[face]
    else:
        face_id = SIMLI_PRESET_FACE
    config = {"faceId": face_id, "apiVersion": "v2", "handleSilence": True, "maxSessionLength": 300,
              "maxIdleTime": 90, "audioInputFormat": "pcm16"}
    with httpx.Client(base_url=SIMLI_API, timeout=30) as client:
        response = client.post("/compose/token", json=config, headers={"x-simli-api-key": key})
    if response.status_code >= 400:
        raise RuntimeError(f"Simli 沒有開始（{response.status_code}）：{response.text[:300]}")
    token = response.json()["session_token"]
    base = SIMLI_API.replace("https://", "wss://").replace("http://", "ws://").rstrip("/")
    return {"face_id": face_id, "ws_url": f"{base}/compose/webrtc/livekit?session_token={token}",
            "max_seconds": config["maxSessionLength"]}


ANAM_API = __import__("os").environ.get("ANAM_API_BASE", "https://api.anam.ai")  # a local fake in tests
# ANAM_AVATAR_FILE: tests point it elsewhere so a fake avatar never looks like yours
ANAM_AVATAR_FILE = Path(__import__("os").environ.get("ANAM_AVATAR_FILE") or PROJECT_ROOT / "data" / "avatar" / "anam_avatars.json")
ANAM_STOCK_AVATAR = "30fa96d0-26c4-4e55-94a0-517025942e18"  # "Cara", the example in Anam's avatar gallery docs
# Realistic stock avatars picked from GET /v1/avatars (120 on 2026-10-23) for a Taiwanese family setting.
# Using them needs no photo, so no portrait-consent or age check is involved.
ANAM_STOCK = {
    "hana": ("cc97774e-853d-4ca0-b31c-d1d927251b00", "Hana（女性、白底）"),
    "mei": ("32673c5e-f85f-4a87-a104-b92b7de9cb39", "Mei（女性）"),
    "bella": ("dc9aa3e1-32f2-499e-9921-ecabac1076fc", "Bella（女性、客廳）"),
    "layla": ("ae2ea8c1-db28-47e3-b6ea-493e4ed3c554", "Layla（女性、家中）"),
    "kevin": ("ccf00c0e-7302-455b-ace2-057e0cf58127", "Kevin（男性、家中）"),
    "jun": ("cdd5ceb2-3edc-4d2f-a013-82b885784dfd", "Jun（男性、西裝）"),
    "stock": (ANAM_STOCK_AVATAR, "Cara（第一次試的那位）"),
}
ANAM_MODEL = "cara-4.1-express"  # Anam's newest released model (docs, 2026-10-22); avatars are created as cara-4
ANAM_STYLES = {"warm", "supportive", "neutral", "happy"}  # Director Notes preset styles


def anam_headers() -> dict:
    key = env_value("ANAM_API_KEY")
    if not key:
        raise RuntimeError("找不到 ANAM_API_KEY：到 lab.anam.ai → Settings → API Keys 建立金鑰，加到專案的 .env，再重開試用頁。")
    return {"Authorization": f"Bearer {key}"}


def anam_saved() -> list[dict]:
    return json.loads(ANAM_AVATAR_FILE.read_text()) if ANAM_AVATAR_FILE.is_file() else []


def anam_avatar_info(client: httpx.Client, avatar_id: str) -> dict:
    response = client.get(f"/v1/avatars/{avatar_id}", headers=anam_headers())
    if response.status_code >= 400:
        return {"id": avatar_id, "error": f"{response.status_code}"}
    avatar = response.json()
    # videoUrl (the idle preview) is null while Anam is still preparing the avatar
    return {"id": avatar_id, "name": avatar.get("displayName", ""), "image": avatar.get("imageUrl") or "",
            "ready": avatar.get("videoUrl") is not None}


def anam_status(quick: bool = False) -> dict:
    """quick: only what needs no request to Anam (the stock list), so the page can show it at once."""
    stock = [{"key": key, "label": label} for key, (_, label) in ANAM_STOCK.items()]
    if not env_value("ANAM_API_KEY"):
        return {"has_key": False, "stock": stock, "mine": []}
    if quick:
        return {"has_key": True, "stock": stock, "mine": None}
    with httpx.Client(base_url=ANAM_API, timeout=30) as client:
        # Everything this account made, here or in Anam Lab (uploads, AI images, variants of stock avatars).
        # renderStyle=unknown covers all custom avatars (Anam API reference), so the 120 stock ones are skipped.
        mine, page = [], 1
        while page <= 5:
            response = client.get("/v1/avatars", params={"page": page, "perPage": 100, "renderStyle": "unknown"},
                                  headers=anam_headers())
            if response.status_code >= 400:
                break
            data = response.json()
            for avatar in data.get("data", []):
                if avatar.get("createdByOrganizationId"):
                    name = " ".join(filter(None, (avatar.get("displayName"), avatar.get("variantName"))))
                    mine.append({"id": avatar["id"], "name": name, "image": avatar.get("imageUrl") or "",
                                 "ready": avatar.get("videoUrl") is not None})
            if not data.get("meta", {}).get("next"):
                break
            page += 1
        listed = {avatar["id"] for avatar in mine}
        mine += [anam_avatar_info(client, saved["id"]) for saved in anam_saved() if saved["id"] not in listed]
    return {"has_key": True, "stock": stock, "mine": mine}


def anam_create_avatar(image: bytes, kind: str) -> dict:
    """Upload one photo to Anam and make a one-shot avatar. The free plan allows unlimited avatars."""
    suffix = {"image/png": "png", "image/webp": "webp"}.get(kind, "jpg")
    name = "VoCare " + time.strftime("%m-%d %H:%M")  # 3-50 characters
    with httpx.Client(base_url=ANAM_API, timeout=180) as client:
        made = client.post("/v1/avatars", headers=anam_headers(), data={"displayName": name, "avatarModel": "cara-4"},
                           files={"imageFile": (f"photo.{suffix}", image, kind)})
        if made.status_code == 422 and "celebrity" in made.text.lower():
            # Anam's moderation refuses faces it takes for public figures; this is not to be worked around.
            raise RuntimeError("Anam 判斷照片裡的人像名人或公眾人物，所以不做形象。請改用你自己、或家人（本人同意）"
                               "的日常照片：正面、背景單純、頭和肩膀入鏡。如果真的是本人卻一直被拒絕，可以寫信給 Anam 客服。")
        if made.status_code == 422 and "adult" in made.text.lower():
            # Anam only makes avatars of people who clearly appear to be over 18; not to be worked around.
            raise RuntimeError("Anam 無法確定照片裡的人已成年，所以不做形象（只接受明顯 18 歲以上的人）。"
                               "如果是成年人，請改用沒有美顏、沒有貼圖的原始照片：正面、表情自然、手不入鏡、"
                               "頭肩入鏡、背景單純。未滿 18 歲的人不能用。")
        if made.status_code >= 400:
            raise RuntimeError(f"Anam 沒有建立形象（{made.status_code}）：{made.text[:300]}")
        avatar_id = made.json()["id"]
        info = anam_avatar_info(client, avatar_id)
    saved = [entry for entry in anam_saved() if entry["id"] != avatar_id]
    saved.append({"id": avatar_id, "name": name, "created": time.strftime("%Y-%m-%d %H:%M:%S")})
    ANAM_AVATAR_FILE.parent.mkdir(parents=True, exist_ok=True)
    ANAM_AVATAR_FILE.write_text(json.dumps(saved, ensure_ascii=False))
    return info


def anam_session(avatar: str, style: str) -> dict:
    """A short-lived Anam session token (the API key stays here) for an avatar-only, audio-passthrough
    session: no Anam voice, language model or microphone; the page sends VoCare's own speech."""
    avatar_id = ANAM_STOCK[avatar][0] if avatar in ANAM_STOCK else avatar
    if avatar not in ANAM_STOCK and not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", avatar_id):
        raise ValueError("找不到這個形象，請重新選擇。")
    persona = {"avatarId": avatar_id, "enableAudioPassthrough": True, "avatarModel": ANAM_MODEL,
               "directorNotes": {"presetStyle": style if style in ANAM_STYLES else "warm"}}
    body = {"personaConfig": persona, "sessionOptions": {"videoQuality": "high"}}
    with httpx.Client(base_url=ANAM_API, timeout=30) as client:
        response = client.post("/v1/auth/session-token", json=body, headers=anam_headers())
        if response.status_code in (400, 422):  # e.g. an avatar that cannot use this model: let Anam choose
            persona.pop("avatarModel")
            persona.pop("directorNotes")
            response = client.post("/v1/auth/session-token", json=body, headers=anam_headers())
    if response.status_code >= 400:
        raise RuntimeError(f"Anam 沒有開始（{response.status_code}）：{response.text[:300]}")
    return {"session_token": response.json()["sessionToken"], "avatar_id": avatar_id,
            "model": persona.get("avatarModel", "Anam 自動選擇")}


def api_key() -> str:
    """LIVEAVATAR_API_KEY from the environment or the project's ignored .env; never printed."""
    import os
    if os.environ.get("LIVEAVATAR_API_KEY", "").strip():
        return os.environ["LIVEAVATAR_API_KEY"].strip()
    try:
        for line in (PROJECT_ROOT / ".env").read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == "LIVEAVATAR_API_KEY" and value.strip():
                return value.strip().strip("'\"")
    except FileNotFoundError:
        pass
    return ""


def pcm16(samples: np.ndarray, rate: int) -> bytes:
    samples = np.asarray(samples, dtype=np.float32).reshape(-1)
    if rate != SAMPLE_RATE:  # linear resampling is enough for a lip-sync test
        target = np.arange(0, len(samples) * SAMPLE_RATE / rate) * rate / SAMPLE_RATE
        samples = np.interp(target, np.arange(len(samples)), samples)
    return (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()


class Trial:
    def __init__(self, avatar_id: str, sandbox: bool):
        self.avatar_id, self.sandbox = avatar_id, sandbox
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, name="liveavatar-loop", daemon=True).start()
        self.session: dict | None = None
        self.ws = None
        self.events: collections.deque = collections.deque(maxlen=60)
        self.tts = None

    def run(self, coroutine, timeout=120):
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)

    def note(self, kind: str, detail) -> None:
        self.events.append({"at": time.strftime("%H:%M:%S"), "kind": kind, "detail": detail})

    async def start(self) -> dict:
        key = api_key()
        if not key:
            raise RuntimeError("找不到 LIVEAVATAR_API_KEY。請先在專案的 .env 加上金鑰，再重新啟動這個試用程式。")
        await self.stop()
        body = {"mode": "LITE", "avatar_id": self.avatar_id, "is_sandbox": self.sandbox,
                "video_settings": {"quality": "medium", "encoding": "H264"}}
        async with httpx.AsyncClient(timeout=30) as client:
            token = await client.post(f"{API}/v1/sessions/token", headers={"X-API-KEY": key}, json=body)
            self.note("token", {"status": token.status_code, "message": token.json().get("message") if token.headers.get("content-type", "").startswith("application/json") else token.text[:300]})
            token.raise_for_status()
            session_token = token.json()["data"]["session_token"]
            started = await client.post(f"{API}/v1/sessions/start", headers={"Authorization": f"Bearer {session_token}"})
            self.note("start", {"status": started.status_code, "message": started.json().get("message") if started.headers.get("content-type", "").startswith("application/json") else started.text[:300]})
            started.raise_for_status()
            data = started.json()["data"]
        self.session = {"id": data["session_id"], "livekit_url": data["livekit_url"],
                        "livekit_client_token": data["livekit_client_token"], "ws_url": data.get("ws_url"),
                        "max_seconds": data.get("max_session_duration")}
        connected = False
        if self.session["ws_url"]:
            self.ws = await websockets.connect(self.session["ws_url"], max_size=2**22)
            self.loop.create_task(self._read(self.ws))
            self.loop.create_task(self._keep_alive(self.ws))
            deadline = time.time() + 20
            while time.time() < deadline and not connected:
                connected = any(e["kind"] == "event" and e["detail"].get("type") == "session.state_updated"
                                and e["detail"].get("state") == "connected" for e in self.events)
                await asyncio.sleep(0.2)
        else:
            self.note("warning", "開始連線的回應沒有 ws_url，沒辦法送聲音")
        return {"session_id": self.session["id"], "livekit_url": self.session["livekit_url"],
                "livekit_client_token": self.session["livekit_client_token"], "events_connected": connected,
                "max_seconds": self.session["max_seconds"]}

    async def _read(self, ws) -> None:
        try:
            async for raw in ws:
                try:
                    event = json.loads(raw)
                except ValueError:
                    event = {"raw": str(raw)[:200]}
                event.pop("audio", None)
                self.note("event", event)
        except Exception as exc:
            self.note("ws_closed", type(exc).__name__)
        else:
            self.note("ws_closed", "closed")

    async def _keep_alive(self, ws) -> None:
        while self.ws is ws:
            await asyncio.sleep(15)
            try:
                await ws.send(json.dumps({"type": "session.keep_alive"}))
            except Exception:
                return

    async def say(self, text: str) -> dict:
        if not self.ws:
            raise RuntimeError("還沒有連線，請先按「開始試用」。")
        if self.tts is None:
            from app.tts.kokoro_provider import KokoroProvider
            self.tts = KokoroProvider()
        began = time.perf_counter()
        rendered = await self.tts.render_audio(text)
        audio = pcm16(rendered.samples, rendered.sample_rate)
        tts_seconds = time.perf_counter() - began
        utterance = uuid.uuid4().hex
        chunk = SAMPLE_RATE * 2  # one second of 16-bit samples
        for index in range(0, len(audio), chunk):
            message = {"type": "agent.speak", "audio": base64.b64encode(audio[index:index + chunk]).decode()}
            if index == 0:
                message["event_id"] = utterance
            await self.ws.send(json.dumps(message))
        await self.ws.send(json.dumps({"type": "agent.speak_end"}))
        self.note("sent", {"utterance": utterance, "audio_seconds": round(len(audio) / chunk, 1), "tts_seconds": round(tts_seconds, 1)})
        return {"utterance": utterance, "audio_seconds": round(len(audio) / chunk, 1), "tts_seconds": round(tts_seconds, 1)}

    async def speech_pcm(self, text: str, rate: int) -> dict:
        """Kokoro on this computer reads `text`; returned as base64 PCM16 mono at `rate`."""
        if self.tts is None:
            from app.tts.kokoro_provider import KokoroProvider
            self.tts = KokoroProvider()
        began = time.perf_counter()
        rendered = await self.tts.render_audio(text)
        samples = np.asarray(rendered.samples, dtype=np.float32).reshape(-1)
        if rendered.sample_rate != rate:
            target = np.arange(0, len(samples) * rate / rendered.sample_rate) * rendered.sample_rate / rate
            samples = np.interp(target, np.arange(len(samples)), samples)
        audio = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
        return {"audio": base64.b64encode(audio).decode(), "audio_seconds": round(len(audio) / (2 * rate), 1),
                "tts_seconds": round(time.perf_counter() - began, 1)}

    async def interrupt(self) -> dict:
        if self.ws:
            await self.ws.send(json.dumps({"type": "agent.interrupt"}))
        return {"ok": True}

    async def stop(self) -> dict:
        session, ws = self.session, self.ws
        self.session = self.ws = None
        if ws:
            await ws.close()
        if session:
            async with httpx.AsyncClient(timeout=15) as client:
                stopped = await client.post(f"{API}/v1/sessions/stop", headers={"X-API-KEY": api_key()},
                                            json={"session_id": session["id"], "reason": "USER_CLOSED"})
                self.note("stop", {"status": stopped.status_code})
        return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    trial: Trial

    def log_message(self, *_args):
        pass

    def _send(self, status: int, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        if self.path == "/":
            self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif self.path == "/anam.js":
            self._send(200, (HERE / "vendor" / "anam" / "anam.js").read_bytes(), "text/javascript; charset=utf-8")
        elif self.path in ("/api/anam/status", "/api/anam/status?quick=1"):
            try:
                self._json(200, anam_status(quick=self.path.endswith("quick=1")))
            except Exception as exc:
                self._json(502, {"error": f"讀不到 Anam 的形象：{type(exc).__name__}"})
        elif self.path == "/livekit-client.umd.js":
            self._send(200, (HERE / "livekit-client.umd.js").read_bytes(), "text/javascript; charset=utf-8")
        elif self.path == "/api/simli/status":
            try:
                self._json(200, simli_face_status())
            except Exception as exc:
                self._json(502, {"error": f"讀不到 Simli 的進度：{type(exc).__name__}"})
        elif self.path == "/api/events":
            self._json(200, {"events": list(self.trial.events), "has_key": bool(api_key()),
                             "sandbox": self.trial.sandbox})
        else:
            self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.headers.get("Origin") not in (None, f"http://{self.headers.get('Host')}"):
            self._json(403, {"error": "只接受本機頁面的請求"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        values = json.loads(self.rfile.read(length) or b"{}") if length else {}
        try:
            if self.path == "/api/start":
                self._json(200, self.trial.run(self.trial.start()))
            elif self.path == "/api/say":
                text = str(values.get("text", "")).strip()
                if not text or len(text) > 300:
                    raise ValueError("請輸入 1 到 300 字的句子。")
                self._json(200, self.trial.run(self.trial.say(text), timeout=300))
            elif self.path == "/api/simli/frame":
                if values.get("mine") is not True:
                    raise ValueError("請先勾選「這是我自己的照片，同意上傳到 Simli」。")
                kind = str(values.get("type", ""))
                if kind not in {"image/jpeg", "image/png", "image/webp"}:
                    raise ValueError("請選 JPG、PNG 或 WebP 照片。")
                image = base64.b64decode(str(values.get("image", "")), validate=True)
                if not image or len(image) > 5 * 1024 * 1024:
                    raise ValueError("照片要小於 5 MB。")
                version = "GSA_1.0" if values.get("version") == "GSA_1.0" else "GSA_2.0"
                self._json(200, simli_frame(image, kind, retry=values.get("retry") is True, version=version))
            elif self.path == "/api/simli/face":
                if values.get("confirm") is not True:
                    raise ValueError("請先看過裁好的照片，再按「確認，建立形象」。")
                self._json(200, simli_face_create(str(values.get("draft", ""))))
            elif self.path == "/api/simli/session":
                face = str(values.get("face", ""))
                self._json(200, simli_session(face if face == "mine" or face in SIMLI_TRINITY2_PRESETS else "preset"))
            elif self.path == "/api/anam/avatar":
                if values.get("mine") is not True:
                    raise ValueError("請先勾選同意上傳到 Anam。")
                kind = str(values.get("type", ""))
                if kind not in {"image/jpeg", "image/png", "image/webp"}:
                    raise ValueError("請選 JPG、PNG 或 WebP 照片。")
                image = base64.b64decode(str(values.get("image", "")), validate=True)
                if not image or len(image) > 4_500_000:
                    raise ValueError("照片要小於 4.5 MB。")
                self._json(200, anam_create_avatar(image, kind))
            elif self.path == "/api/anam/session":
                self._json(200, anam_session(str(values.get("avatar", "stock")), str(values.get("style", "warm"))))
            elif self.path in ("/api/simli/speech", "/api/speech"):  # 16 kHz PCM16: Simli and Anam both take it
                text = str(values.get("text", "")).strip()
                if not text or len(text) > 300:
                    raise ValueError("請輸入 1 到 300 字的句子。")
                self._json(200, self.trial.run(self.trial.speech_pcm(text, SIMLI_RATE), timeout=300))
            elif self.path == "/api/interrupt":
                self._json(200, self.trial.run(self.trial.interrupt()))
            elif self.path == "/api/stop":
                self._json(200, self.trial.run(self.trial.stop()))
            else:
                self._json(404, {"error": "not found"})
        except httpx.HTTPStatusError as exc:
            self._json(502, {"error": f"LiveAvatar 回應 {exc.response.status_code}：{exc.response.text[:400]}"})
        except Exception as exc:
            self._json(400, {"error": str(exc) or type(exc).__name__})


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=5210)
    parser.add_argument("--avatar-id", default="", help="a paid-plan avatar; leave empty for the free Sandbox")
    args = parser.parse_args()
    Handler.trial = Trial(args.avatar_id or SANDBOX_AVATAR, sandbox=not args.avatar_id)
    print(f"LiveAvatar 試用頁：http://127.0.0.1:{args.port}/（{'Sandbox，免費' if not args.avatar_id else '使用指定形象，會扣點'}）", flush=True)
    print("金鑰：" + ("已找到" if api_key() else "找不到 LIVEAVATAR_API_KEY，請加到 .env"), flush=True)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
