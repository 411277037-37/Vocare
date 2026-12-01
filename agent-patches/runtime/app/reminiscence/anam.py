"""VoCare 陪伴員: a realistic face rendered by Anam (cloud), mouthing VoCare's own Kokoro speech.

Chosen on 2026-10-22/23 after the local Wav2Lip face and Simli looked too plain to the person. It is
off unless ANAM_API_KEY is in the project's .env and the person turns it on in 使用設定. Anam only
renders the face (audio passthrough): the browser sends it the reply's speech as 16 kHz PCM16. No
text, photo, recording or memory is sent, but the speech is the reply, so the reply's content does
reach Anam. Only Anam's stock faces are offered: the chat says "VoCare 陪伴員 · AI", never a family
member, and no family photo is uploaded.

Anam's endpoints (2026-10-23): POST /v1/auth/session-token, GET /v1/avatars/{id}; the browser SDK
(web/vendor/anam.js) then talks to api.anam.ai and wss://connect-<region>.anam.ai.
"""

from __future__ import annotations

import io
import os
import re
import threading
import time
import wave
from pathlib import Path

import httpx
import numpy as np

API_BASE = os.environ.get("ANAM_API_BASE", "https://api.anam.ai")  # a local fake in tests
PROJECT_ENV = Path(__file__).resolve().parents[2] / ".env"
MODEL = "cara-4.1-express"  # Anam's newest released model; 1152x768
STYLE = "warm"  # Director Notes preset: the tone of the face while it speaks
RATE = 16000  # PCM16 mono, what audio passthrough takes
CSP_ORIGINS = "https://api.anam.ai wss://*.anam.ai"
# Realistic stock faces picked from GET /v1/avatars for a Taiwanese family setting. Labels say what the
# person sees in the picker (更換角色); Anam's English names (Hana, Mei, ...) meant nothing there (2026-11-23).
AVATARS = {
    "hana": ("cc97774e-853d-4ca0-b31c-d1d927251b00", "女生・橘色毛衣"),
    "mei": ("32673c5e-f85f-4a87-a104-b92b7de9cb39", "女生・條紋襯衫"),
    "bella": ("dc9aa3e1-32f2-499e-9921-ecabac1076fc", "女生・坐沙發"),
    "layla": ("ae2ea8c1-db28-47e3-b6ea-493e4ed3c554", "女生・灰色外套"),
    "kevin": ("ccf00c0e-7302-455b-ace2-057e0cf58127", "男生・綠色毛衣"),
    "jun": ("cdd5ceb2-3edc-4d2f-a013-82b885784dfd", "男生・西裝"),
}
# The faces this Anam account made are one VoCare 陪伴員 in different poses; their Anam names
# ("VoCare 陪伴員 11-21", ...) were shown as 「我的形象：…」. Named here by pose instead, without renaming them at Anam.
CUSTOM_LABELS = {
    "17eb41c9-835f-427c-a0d9-46954d6b7196": "陪伴員・微笑",
    "829ecbd8-232f-4d61-b548-e2fa4779c1c9": "陪伴員・溫和",
    "2b386d7e-7a57-4e85-9d70-7e2f36ff4e4f": "陪伴員・揮手",
    "e6b90dae-8130-4b04-83ce-ad538284f010": "陪伴員・揮手（10-23）",
}
DEFAULT_AVATAR = "hana"
# The account's own face shown by default: the smiling pose without the wave (2026-11-30, 「我要用沒有揮手的那張圖」;
# the waving one also left a faint hand shadow at the side). Used only when the account has it.
PREFERRED_CUSTOM = "17eb41c9-835f-427c-a0d9-46954d6b7196"
CUSTOM_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
AVATAR_PAGE_SIZE = 100
MAX_AVATAR_PAGES = 5  # about 120 stock faces today
_custom = {"read": None, "avatars": []}  # None: never read (0.0 looked fresh within 5 min of boot)
_custom_lock = threading.Lock()


class AnamError(RuntimeError):
    """Anam is not set up or did not answer; the chat reads aloud without the face."""


def api_key(path: Path | None = None) -> str:
    """ANAM_API_KEY from the environment or the project's ignored .env; never logged or sent to the page."""
    if os.environ.get("ANAM_API_KEY", "").strip():
        return os.environ["ANAM_API_KEY"].strip()
    try:
        lines = (path or PROJECT_ENV).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return ""
    for line in lines:
        name, _, value = line.strip().partition("=")
        value = value.strip()
        if name.strip() == "ANAM_API_KEY" and value:
            return value[1:-1] if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"" else value
    return ""


def avatar_id(key: str) -> str:
    """A stock key, or the ID of a face this Anam account made (Anam refuses an ID the account cannot use)."""
    if key in AVATARS:
        return AVATARS[key][0]
    if CUSTOM_ID.fullmatch(key):
        return key
    raise ValueError("請選擇一位陪伴員。")


def custom_avatars(max_age: float = 300) -> list[dict]:
    """Faces this Anam account made (in the trial page or Anam Lab, e.g. from an AI-generated photo), read at
    most every five minutes. Every page of the list is read and only faces with an owning organization kept.
    A renderStyle=unknown filter used to find them; on 2026-11-17 Anam listed the account's 10-23 face as
    "realistic" and the filter returned nothing, so the face silently disappeared from the choices.
    Anam's moderation already refused photos that look like a public figure or someone under 18."""
    with _custom_lock:
        if _custom["read"] is not None and time.monotonic() - _custom["read"] < max_age:
            return _custom["avatars"]
        secret, avatars = api_key(), []
        if secret:
            try:
                for page in range(1, MAX_AVATAR_PAGES + 1):
                    response = httpx.get(f"{API_BASE}/v1/avatars", timeout=20, headers={"Authorization": f"Bearer {secret}"},
                                         params={"page": page, "perPage": AVATAR_PAGE_SIZE})
                    response.raise_for_status()
                    rows = response.json().get("data", [])
                    for avatar in rows:
                        if avatar.get("createdByOrganizationId") and CUSTOM_ID.fullmatch(str(avatar.get("id", ""))):
                            name = CUSTOM_LABELS.get(avatar["id"]) or (avatar.get("displayName") or "").strip() or "未命名"
                            avatars.append({"key": avatar["id"], "label": name})
                    if len(rows) < AVATAR_PAGE_SIZE:
                        break
            except (httpx.HTTPError, ValueError):
                return _custom["avatars"]  # keep the last good list; try again next time
        _custom.update(read=time.monotonic(), avatars=avatars)
        return avatars


def session_token(key: str) -> str:
    """A short-lived token for one avatar-only session; the API key stays on this computer."""
    secret = api_key()
    if not secret:
        raise AnamError("這台電腦還沒有設定 Anam 金鑰。")
    persona = {"avatarId": avatar_id(key), "enableAudioPassthrough": True, "avatarModel": MODEL,
               "directorNotes": {"presetStyle": STYLE}}
    try:
        response = httpx.post(f"{API_BASE}/v1/auth/session-token", timeout=20,
                              headers={"Authorization": f"Bearer {secret}"},
                              json={"personaConfig": persona, "sessionOptions": {"videoQuality": "high"}})
    except httpx.HTTPError as exc:
        raise AnamError("連不上 Anam，先用本機朗讀。") from exc
    if response.status_code >= 400:
        raise AnamError(f"Anam 沒有開始連線（{response.status_code}），先用本機朗讀。")
    return response.json()["sessionToken"]


# The landscape still Anam serves is a heavily compressed WebP (about 30–75 KB at 1152x768) that looks blurred when
# the home screen shows it full height (2026-11-30, 「畫面現在糊糊的」). Each avatar also keeps its lossless square
# source; the same frame cut from it is much sharper.
POSTER_MATCH_LIMIT = 6.0  # mean grey-level difference (0–255) for the cut to count as the same frame


def _from_source(still: bytes, source_url: str | None) -> bytes | None:
    """The still's frame cut from the lossless source, as a near-lossless WebP; None when it cannot be matched.

    Anam does not always cut the centre (the 11-21 companion is cut 128 px from the top, not 192), so the crop is
    found by matching the still. Any doubt keeps the still: a wrong crop would show a different framing than the video.
    """
    if not source_url:
        return None
    try:
        from io import BytesIO

        from PIL import Image
        response = httpx.get(source_url, timeout=30, follow_redirects=True)
        response.raise_for_status()
        source = Image.open(BytesIO(response.content)).convert("RGB")
        landscape = Image.open(BytesIO(still)).convert("RGB")
    except (httpx.HTTPError, OSError, ValueError, ImportError):
        return None
    width, height = landscape.size
    if source.width != width or source.height < height:
        return None  # another scale would need resampling, the softening this avoids
    target = np.asarray(landscape.convert("L"), dtype=np.float32)[::4, ::4]
    plane = np.asarray(source.convert("L"), dtype=np.float32)
    errors = [float(np.abs(plane[top:top + height:4, ::4] - target).mean()) for top in range(source.height - height + 1)]
    top = int(np.argmin(errors))
    if errors[top] > POSTER_MATCH_LIMIT:
        return None
    out = BytesIO()
    source.crop((0, top, width, top + height)).save(out, format="WEBP", quality=95, method=6)
    return out.getvalue()


def poster(key: str, cache_dir: Path) -> tuple[bytes, str]:
    """The face's still image (the landscape crop the video uses), kept on this computer after the first read
    so the stage shows it while no session is open."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    for suffix, kind in ((".jpg", "image/jpeg"), (".png", "image/png"), (".webp", "image/webp")):
        cached = cache_dir / f"{key}{suffix}"
        if cached.is_file():
            return cached.read_bytes(), kind
    secret = api_key()
    if not secret:
        raise AnamError("這台電腦還沒有設定 Anam 金鑰。")
    try:
        avatar = httpx.get(f"{API_BASE}/v1/avatars/{avatar_id(key)}", timeout=20,
                           headers={"Authorization": f"Bearer {secret}"})
        avatar.raise_for_status()
        url = avatar.json().get("landscapeImageUrl") or avatar.json().get("imageUrl")
        if not url:
            raise AnamError("Anam 沒有這位陪伴員的照片。")
        image = httpx.get(url, timeout=30, follow_redirects=True)
        image.raise_for_status()
    except httpx.HTTPError as exc:
        raise AnamError("讀不到陪伴員的照片。") from exc
    content = image.content
    kind = image.headers.get("content-type", "").split(";")[0]
    sharper = _from_source(content, avatar.json().get("sourceImageUrl"))
    if sharper is not None:
        content, kind = sharper, "image/webp"
    suffix = {"image/png": ".png", "image/webp": ".webp"}.get(kind, ".jpg")
    kind = {".png": "image/png", ".webp": "image/webp"}.get(suffix, "image/jpeg")
    temporary = cache_dir / f".{key}{suffix}.partial"
    temporary.write_bytes(content)
    temporary.replace(cache_dir / f"{key}{suffix}")
    return content, kind


def warm_posters(cache_dir: Path) -> None:
    """Fetch every stock face's picture once (a background thread); a failure leaves it for the page to retry."""
    for key in AVATARS:
        try:
            poster(key, cache_dir)
        except (AnamError, OSError):
            pass


def pcm16k(wav_bytes: bytes) -> bytes:
    """Kokoro's WAV (24 kHz) as the 16 kHz mono PCM16 that Anam lip-syncs to."""
    with wave.open(io.BytesIO(wav_bytes)) as source:
        rate, channels = source.getframerate(), source.getnchannels()
        samples = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32)
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    if rate != RATE and len(samples):
        target = np.arange(0, len(samples) * RATE / rate) * rate / RATE
        samples = np.interp(target, np.arange(len(samples)), samples)
    return np.clip(np.round(samples), -32768, 32767).astype("<i2").tobytes()
