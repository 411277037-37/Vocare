"""Loopback-only voice/text companion and album. Run: python -m app.reminiscence.server."""

from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
import hashlib
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import math
import os
from pathlib import Path
import re
import secrets
import signal
import sqlite3
import threading
from urllib.parse import urlsplit, parse_qs

from . import anam
from .captions import reply_parts
from .contacts import ContactStore, remembered_family
from .portrait_motion import MotionBusyError, PortraitMotion
from .backup import BackupError, data_lease, restore_needs_review
from .runtime import AlbumRuntime
from .storage import PhotoStore
from .setup import CLOUD_CONSENT_VERSION
from .vision import PHOTO_VISION_CONSENT_VERSION, PhotoDescriptionConflict, PhotoDescriptionError
from app.reminders.storage import ReminderConflictError, ReminderDeliveryBusyError


WEB_DIR = Path(__file__).with_name("web")
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DECORATIVE_ASSETS = (
    "scrapbook-background.png", "scrapbook-heading.png", "story-paper.png", "film-frame.png",
    "room-light.jpg", "ribbon.svg",
    # 思源宋體 TW for page titles, subset and renamed by scripts/build_heading_font.py (SIL OFL 1.1).
    "vocare-title-bold.woff", "vocare-title-regular.woff",
    # 思源黑體 TW for all other text: Adobe's variable WOFF2, unmodified (SIL OFL 1.1).
    "SourceHanSansTW-VF.otf.woff2",
)
ASSET_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml", ".woff": "font/woff", ".woff2": "font/woff2"}
UI_ICONS = (
    "history", "message-circle", "book", "shield-check", "plus", "arrow-left",
    "arrow-right", "send", "microphone", "microphone-off", "volume", "x",
    "calendar-time", "point", "heart", "arrows-exchange", "adjustments-horizontal",
    "player-pause", "player-play", "home", "sparkles", "phone", "notebook", "bell", "pill",
    "chevron-right", "voice", "users", "video", "message", "pencil",
    "robot", "radar-2", "ear", "steering-wheel", "player-stop", "activity", "rotate", "rotate-clockwise",
    "info-circle", "check",
    "cpu", "cpu-2", "grid-dots", "plug-connected", "wave-sine", "ruler-measure", "clock", "database",
    "microphone", "arrow-up", "arrow-down", "user", "focus-2", "map-pin", "alert-triangle", "device-gamepad-2",
    "battery", "route",
    # 和 VoCare 聊天: stage tools, topic list, input bar and the end button.
    "keyboard", "bulb", "refresh", "settings", "arrows-maximize", "arrows-minimize", "photo", "phone-hangup",
)
MAX_BODY_BYTES = 12 * 1024 * 1024
logger = logging.getLogger(__name__)
ROBOT_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?")
ROBOT_TOPIC = re.compile(r"/[A-Za-z0-9_]+(?:/[A-Za-z0-9_]+)*")


def robot_scan_config(bridge: str | None, topic: str = "/scan", yaw_deg: float = 0.0) -> dict | None:
    """The robot's Foxglove Bridge as the page may use it: one ws(s) origin, one LaserScan topic and
    how far the LiDAR's forward axis is turned (degrees, counterclockwise) from the robot's front."""
    if not bridge:
        return None
    parts = urlsplit(bridge)
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("--robot-bridge has an invalid port") from exc
    host = parts.hostname or ""
    if (parts.scheme not in {"ws", "wss"} or not ROBOT_HOST.fullmatch(host) or parts.username or parts.password
            or parts.path not in {"", "/"} or parts.query or parts.fragment):
        raise ValueError("--robot-bridge must look like ws://HOST:PORT")
    if not ROBOT_TOPIC.fullmatch(topic):
        raise ValueError("--robot-scan-topic must look like /scan")
    if not math.isfinite(yaw_deg) or not -360 <= yaw_deg <= 360:
        raise ValueError("--robot-scan-yaw must be between -360 and 360 degrees")
    return {"url": f"{parts.scheme}://{host}" + (f":{port}" if port else ""), "topic": topic, "yaw_deg": yaw_deg}


def content_security_policy(robot_scan: dict | None = None, anam_ready: bool = False) -> str:
    # The page may open one WebSocket besides its own origin: the configured robot bridge. With an Anam
    # key, also Anam's API and signalling (the VoCare 陪伴員 face; its video arrives over WebRTC).
    connect = "'self'" + (f" {robot_scan['url']}" if robot_scan else "") + (f" {anam.CSP_ORIGINS}" if anam_ready else "")
    return ("default-src 'self'; img-src 'self' blob:; media-src 'self' blob:; script-src 'self'; style-src 'self'; "
            f"connect-src {connect}; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def uploaded_image(values: dict, *, required: bool = True) -> bytes | None:
    encoded = values.get("image_base64")
    if encoded is None and not required:
        return None
    if not isinstance(encoded, str):
        raise ValueError("請選擇一張照片。")
    try:
        return base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("照片資料不完整。") from exc


class AlbumServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port: int, runtime: AlbumRuntime, loop: asyncio.AbstractEventLoop, robot_scan: dict | None = None):
        self.runtime = runtime
        self.loop = loop
        self.robot_scan = robot_scan
        self.token = secrets.token_urlsafe(32)
        self._portrait_motion = None
        self._portrait_motion_lock = threading.Lock()
        # Lip-synced replies, in memory only like the reply audio: the newest few, then dropped.
        self.talk_clips: dict[str, bytes] = {}
        # A reply read sentence by sentence: its parts and the frame each part starts at, so the clips join.
        self.talk_parts: dict[tuple[str, str], dict] = {}
        super().__init__(("127.0.0.1", port), AlbumHandler)
        self.allowed_hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}
        # Read once: the CSP and 使用設定 follow it, so adding the key to .env needs a restart.
        self.anam_ready = bool(anam.api_key())
        self.anam_posters_warmed = not self.anam_ready

    @property
    def portrait_motion(self) -> PortraitMotion:
        # One job list for every request thread: only one photo renders at a time.
        with self._portrait_motion_lock:
            if self._portrait_motion is None:
                # The greeting is said in VoCare's own voice, so only when reading aloud is on.
                speak = (lambda text: self.execute(self.runtime.speech_wav(text))) if self.runtime.voice_enabled else None
                self._portrait_motion = PortraitMotion(ContactStore(self.runtime.store).media_dir, speak=speak)
            return self._portrait_motion

    def execute(self, coroutine):
        # Request disconnection never cancels a committing memory worker. A
        # response is pinned to its photo and request ID; retries are idempotent.
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result()


class AlbumHandler(BaseHTTPRequestHandler):
    server: AlbumServer

    def log_message(self, *_args):
        pass  # Do not log photo IDs, transcripts, cookies, or request bodies.

    def _guard(self, *, mutation: bool = False, bootstrap: bool = False) -> bool:
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        if host not in self.server.allowed_hosts or self.headers.get("Sec-Fetch-Site") == "cross-site":
            self._json(403, {"error": "只允許從本機相簿介面操作。"})
            return False
        if origin is not None and origin != f"http://{host}":
            self._json(403, {"error": "請從同一個相簿頁面操作。"})
            return False
        if not bootstrap:
            cookie = SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
                value = cookie.get("AlbumSession")
                valid = value is not None and secrets.compare_digest(value.value, self.server.token)
            except Exception:
                valid = False
            if not valid or (mutation and not secrets.compare_digest(self.headers.get("X-Album-Token", ""), self.server.token)):
                self._json(403, {"error": "頁面連線已失效，請重新連線；目前草稿仍保留。", "code":"session_expired"})
                return False
        return True

    def _send(self, status: int, content: bytes, media_type: str, *, cookie: bool = False, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", content_security_policy(
            getattr(self.server, "robot_scan", None), getattr(self.server, "anam_ready", False)))
        if cookie:
            self.send_header("Set-Cookie", f"AlbumSession={self.server.token}; HttpOnly; SameSite=Strict; Path=/")
        self.end_headers()
        try:
            self.wfile.write(content)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _motion(self) -> PortraitMotion:
        # The server's shared job list; without one (a bare test server) deleting files still works.
        motion = getattr(self.server, "portrait_motion", None)
        return motion if motion is not None else PortraitMotion(ContactStore(self.server.runtime.store).media_dir)

    def _send_ranged(self, content: bytes, media_type: str):
        # Safari plays <video> only from servers that answer byte ranges.
        size = len(content)
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range", "").strip())
        if not match or not (match.group(1) or match.group(2)):
            self._send(200, content, media_type, headers={"Accept-Ranges": "bytes"})
            return
        if match.group(1):
            start, end = int(match.group(1)), min(int(match.group(2)) if match.group(2) else size - 1, size - 1)
        else:
            start, end = max(0, size - int(match.group(2))), size - 1
        if start > end or start >= size:
            self._send(416, b"", media_type, headers={"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"})
            return
        self._send(206, content[start:end + 1], media_type,
                   headers={"Content-Range": f"bytes {start}-{end}/{size}", "Accept-Ranges": "bytes"})

    def _json(self, status: int, data: dict, *, cookie: bool = False):
        self._send(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", cookie=cookie)

    def _body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("請求大小不正確。") from exc
        if not 0 < length <= MAX_BODY_BYTES:
            raise ValueError("檔案或訊息過大。")
        self.connection.settimeout(30)
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError("資料未完整送達，請重新送出。")
        return body

    def do_GET(self):
        path = urlsplit(self.path).path
        def conversation_page(photo_id=None):
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            if set(query) - {"before", "after", "until"} or any(len(values) != 1 or not values[0] for values in query.values()):
                raise ValueError("對話分頁參數不正確。")
            return self.server.runtime.store.conversation_page(photo_id, **{key: values[0] for key, values in query.items()})
        static = {
            "/": (WEB_DIR / "index.html", "text/html; charset=utf-8"),
            "/backup-help": (PROJECT_ROOT / "docs/BACKUP_RESTORE.md", "text/plain; charset=utf-8"),
            "/app.js": (WEB_DIR / "app.js", "text/javascript; charset=utf-8"),
            "/style.css": (WEB_DIR / "style.css", "text/css; charset=utf-8"),
            "/brand.png": (PROJECT_ROOT / "scripts/ui_showcase/assets/vocare-logo-transparent.png", "image/png"),
            # Swiper 14.3.0 (MIT) for the 回憶時光 coverflow; the CSP allows same-origin scripts only.
            "/vendor/swiper-bundle.min.js": (WEB_DIR / "vendor/swiper-bundle.min.js", "text/javascript; charset=utf-8"),
            "/vendor/swiper-bundle.min.css": (WEB_DIR / "vendor/swiper-bundle.min.css", "text/css; charset=utf-8"),
            # @anam-ai/js-sdk 4.27.1 (MIT) for the optional VoCare 陪伴員 face; see vendor/anam.SOURCE.txt.
            "/vendor/anam.js": (WEB_DIR / "vendor/anam.js", "text/javascript; charset=utf-8"),
        }
        # Only explicitly public decoration/icon files are exposed, never a
        # directory route or a caller-controlled filesystem path.
        static.update({f"/assets/{name}": (WEB_DIR / "assets" / name, ASSET_TYPES[Path(name).suffix]) for name in DECORATIVE_ASSETS})
        static.update({f"/icons/{name}.svg": (
            PROJECT_ROOT / "scripts/ui_showcase/assets/icons" / f"{name}.svg", "image/svg+xml",
        ) for name in UI_ICONS})
        if not self._guard(bootstrap=path in static or path == "/api/bootstrap"):
            return
        try:
            if path in static:
                file, media_type = static[path]
                self._send(200, file.read_bytes(), media_type)
            elif path == "/api/bootstrap":
                self._json(200, {
                    "token": self.server.token, "photos": self.server.runtime.store.list(),
                    "voice_enabled": self.server.runtime.voice_enabled,
                    "cloud_consent_version": CLOUD_CONSENT_VERSION,
                    "photo_vision_consent_version": PHOTO_VISION_CONSENT_VERSION,
                    "notifications": self.server.runtime.notification_state(),
                    "robot_scan": getattr(self.server, "robot_scan", None),
                }, cookie=True)
            elif path == "/api/photos":
                self._json(200, {"photos": self.server.runtime.store.list()})
            elif path == "/api/anam":
                ready = getattr(self.server, "anam_ready", False)
                if ready and not getattr(self.server, "anam_posters_warmed", True):
                    self.server.anam_posters_warmed = True  # once: the stage shows a face before any session
                    threading.Thread(target=anam.warm_posters, args=(self.server.runtime.store.data_dir / "anam",),
                                     name="anam-posters", daemon=True).start()
                stock = [{"key": key, "label": label} for key, (_, label) in anam.AVATARS.items()]
                self._json(200, {"configured": ready and self.server.runtime.voice_enabled,
                                 "voice_enabled": self.server.runtime.voice_enabled,
                                 "avatars": stock + (anam.custom_avatars() if ready else []),
                                 "default": anam.DEFAULT_AVATAR})
            elif path.startswith("/anam/poster/") and (path.removeprefix("/anam/poster/") in anam.AVATARS
                                                       or anam.CUSTOM_ID.fullmatch(path.removeprefix("/anam/poster/"))):
                if not getattr(self.server, "anam_ready", False):
                    raise KeyError(path)
                image, kind = anam.poster(path.removeprefix("/anam/poster/"), self.server.runtime.store.data_dir / "anam")
                self._send(200, image, kind)
            elif path == "/api/stories":
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                if set(query) - {"cursor"} or any(len(values) != 1 or not values[0] for values in query.values()):
                    raise ValueError("故事分頁參數不正確。")
                self._json(200, self.server.runtime.store.story_library(cursor=query.get("cursor", [""])[0]))
            elif path == "/api/readiness":
                from .setup import readiness
                self._json(200, readiness(self.server.runtime))
            elif path == "/api/setup-tone.wav":
                from .setup import setup_tone
                self._send(200, setup_tone(), "audio/wav")
            elif path == "/api/conversation":
                self._json(200, conversation_page())
            elif path == "/api/chat-status":
                # A missing receipt is unconfirmed, never proof a request did
                # not run. This read neither waits for nor replays any model/tool.
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                if set(query) - {"request_id", "photo_id"} or any(len(items) != 1 or not items[0] for items in query.values()):
                    raise ValueError("對話結果查詢參數不正確。")
                request_id = query.get("request_id", [""])[0]
                photo_id = query.get("photo_id", [None])[0]
                if not 8 <= len(request_id) <= 100:
                    raise ValueError("對話識別碼不正確。")
                if photo_id is not None:
                    self.server.runtime.store.get(photo_id)
                exchange = self.server.runtime.store.cached(request_id)
                if exchange is not None and exchange["photo_id"] != photo_id:
                    raise KeyError("對話範圍不相符。")
                self._json(200, {"request_id":request_id, "photo_id":photo_id,
                    "state":"completed" if exchange else "unconfirmed", "exchange":exchange})
            elif path == "/api/today":
                from .overview import today_overview
                data = today_overview(self.server.runtime.store)
                data["notifications"] = self.server.runtime.notification_state()
                self._json(200, data)
            elif path == "/api/health":
                from .health import health_history
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                if set(query) - {"from", "to", "category", "cursor"} or any(len(values) != 1 for values in query.values()):
                    raise ValueError("健康紀錄查詢參數不正確。")
                self._json(200, health_history(self.server.runtime.store,
                    start=query.get("from", [""])[0], end=query.get("to", [""])[0],
                    category=query.get("category", [""])[0], cursor=query.get("cursor", [""])[0]))
            elif path == "/api/reminders":
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                if set(query) - {"scope", "offset", "cursor"} or any(len(values) != 1 or not values[0] for values in query.values()):
                    raise ValueError("提醒分頁參數不正確。")
                self._json(200, self.server.runtime.reminder_state(
                    scope=query.get("scope", ["pending"])[0], offset=int(query.get("offset", ["0"])[0]), cursor=query.get("cursor", [""])[0],
                ))
            elif path.startswith("/api/reminders/") and len(path.split("/")) == 4:
                from app.reminders.storage import ReminderStore
                from .reminders import reminder_details
                database = self.server.runtime.store.data_dir / "reminders.db"
                reminder = ReminderStore(database).get(int(path.split("/")[3])) if database.exists() else None
                if reminder is None:
                    raise KeyError("找不到這個提醒。")
                self._json(200, {"reminder": reminder_details(reminder)})
            elif path == "/api/memories":
                query = parse_qs(urlsplit(self.path).query)
                offset = int(query.get("offset", ["0"])[0])
                self._json(200, self.server.runtime.memory_state(offset))
            elif path == "/api/contacts":
                store = self.server.runtime.store
                self._json(200, {"contacts": ContactStore(store).list(), "remembered": remembered_family(store)})
            elif path.startswith("/api/photos/") and len(path.split("/")) == 4:
                self._json(200, conversation_page(path.split("/")[3]))
            elif path.startswith("/photos/") and path.endswith(".jpg"):
                photo_id = path.removeprefix("/photos/").removesuffix(".jpg")
                self._send(200, self.server.runtime.store.image_path(photo_id).read_bytes(), "image/jpeg")
            elif path.startswith("/thumbs/") and path.endswith(".jpg"):
                photo_id = path.removeprefix("/thumbs/").removesuffix(".jpg")
                self._send(200, self.server.runtime.store.thumb_path(photo_id).read_bytes(), "image/jpeg")
            elif path.startswith("/display/") and path.endswith(".jpg"):
                photo_id = path.removeprefix("/display/").removesuffix(".jpg")
                self._send(200, self.server.runtime.store.display_path(photo_id).read_bytes(), "image/jpeg")
            elif path.startswith("/contacts/") and path.endswith(".jpg"):
                contact_id = path.removeprefix("/contacts/").removesuffix(".jpg")
                self._send(200, ContactStore(self.server.runtime.store).photo_path(contact_id).read_bytes(), "image/jpeg")
            elif path.startswith("/api/portrait-motion/") and len(path.split("/")) == 4:
                contact_id = path.split("/")[3]
                contacts = ContactStore(self.server.runtime.store)
                contact = contacts.get(contact_id)
                photo = contacts.photo_path(contact_id) if contact["photo_url"] else None
                status = self._motion().status(contact_id, photo)
                if status.get("talking"):
                    self._motion().warm()  # the chat is about to show this photo: have lip-sync ready
                self._json(200, status)
            elif path.startswith("/talking/") and path.endswith(".mp4"):
                clip = self.server.talk_clips.get(path.removeprefix("/talking/").removesuffix(".mp4"))
                if clip is None:
                    raise KeyError("這段對嘴影片已到期，請重新按朗讀。")
                self._send_ranged(clip, "video/mp4")
            elif path.startswith("/portrait-motion/"):
                made = self._motion().video_path(path.removeprefix("/portrait-motion/"))
                if made.suffix == ".jpg":
                    self._send(200, made.read_bytes(), "image/jpeg")
                else:
                    self._send_ranged(made.read_bytes(), "video/mp4")
            elif path.startswith("/audio/") and path.endswith(".wav"):
                audio_id = path.removeprefix("/audio/").removesuffix(".wav")
                content = self.server.runtime.audio.get(audio_id)
                if content is None:
                    raise KeyError("這段朗讀已到期，請重新按朗讀。")
                # Byte ranges, as for the motion videos: Safari plays media only from a server that answers
                # them, and seeking or resuming a long reply in the player asks for a range too.
                self._send_ranged(content, "audio/wav")
            else:
                self._json(404, {"error": "找不到這個頁面。"})
        except (KeyError, FileNotFoundError):
            self._json(404, {"error": "找不到這個提醒，請重新讀取清單。" if path.startswith("/api/reminders/") else "找不到這張照片或這段聲音。"})
        except ValueError as exc:
            self._json(400, {"error":str(exc) if path == "/api/health" else "讀取參數不正確。"})
        except anam.AnamError as exc:
            self._json(503, {"error": str(exc), "code": "anam_unavailable"})
        except sqlite3.Error:
            logger.warning("Local album data read unavailable")
            self._json(503, {"error":"暫時無法讀取資料，請稍後重新整理。"})

    def do_POST(self):
        if not self._guard(mutation=True):
            return
        path = urlsplit(self.path).path
        try:
            raw = self._body()
            if path == "/api/transcribe":
                text = self.server.execute(self.server.runtime.transcribe(raw, self.headers.get("Content-Type", "")))
                self._json(200, {"text": text})
                return
            if self.headers.get_content_type() != "application/json":
                raise ValueError("請使用正確的訊息格式。")
            values = json.loads(raw)
            if not isinstance(values, dict):
                raise ValueError("訊息格式不正確。")
            parts = path.strip("/").split("/")
            is_chat = path == "/api/chat" or (len(parts) == 4 and parts[:2] == ["api", "photos"] and parts[3] == "chat")
            if is_chat and self.headers.get("X-VoCare-Cloud-Consent") != CLOUD_CONSENT_VERSION:
                text, request_id = values.get("text"), values.get("request_id")
                if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                    raise ValueError("請輸入 1 至 4000 字的訊息。")
                cached = self.server.runtime.store.cached(request_id) if isinstance(request_id, str) else None
                photo_id = parts[2] if path != "/api/chat" else None
                if cached and (cached["photo_id"] != photo_id or cached["input_hash"] != hashlib.sha256(text.strip().encode()).hexdigest()):
                    raise ValueError("這個對話識別碼已用於其他訊息。")
                from app.agent.safety import check_urgent_rules
                # Cached acknowledgments and deterministic urgent safety do not
                # make a cloud request. Never block them on the cloud choice.
                if cached is None and not check_urgent_rules(text.strip()).triggered:
                    self._json(428, {"error":"這次聊天尚未傳給雲端 AI。請先在使用設定確認雲端聊天選擇，文字草稿仍保留。",
                        "code":"cloud_consent_required", "consent_version":CLOUD_CONSENT_VERSION})
                    return
            if path == "/api/photo-description":
                if values.get("consent_version") != PHOTO_VISION_CONSENT_VERSION:
                    self._json(428, {"error":"照片尚未傳送。請先勾選這次照片分析的資料傳送選擇；文字聊天同意不能代替。",
                        "code":"photo_consent_required"})
                    return
                self._json(200, self.server.execute(self.server.runtime.describe_photo(values)))
            elif path == "/api/reminders":
                self._json(201, self.server.execute(self.server.runtime.schedule_reminder("create", values)))
            elif len(parts) == 4 and parts[:2] == ["api", "reminders"] and parts[3] in {"edit", "snooze", "stop_series"}:
                if "id" in values:
                    raise ValueError("提醒識別碼請使用網址中的值。")
                self._json(200, self.server.execute(self.server.runtime.schedule_reminder(parts[3], {**values,"id":int(parts[2])})))
            elif len(parts) == 3 and parts[:2] == ["api", "reminders"]:
                if values.get("confirm") is not True:
                    raise ValueError("請先確認提醒操作。")
                self._json(200, self.server.execute(self.server.runtime.manage_reminder(
                    int(parts[2]), values.get("operation"), expected_remind_at=values.get("expected_remind_at"),
                    expected_status=values.get("expected_status"), expected_title=values.get("expected_title"),
                    expected_revision=values.get("expected_revision"),
                )))
            elif path == "/api/memory-settings":
                if values.get("confirm") is not True:
                    raise ValueError("請先確認記憶保存設定。")
                if type(values.get("enabled")) is not bool:
                    raise ValueError("請提供正確的保存設定。")
                self._json(200, self.server.execute(self.server.runtime.manage_memory(enabled=values["enabled"])))
            elif len(parts) == 3 and parts[:2] == ["api","memories"]:
                memory_id = int(parts[2])
                delete = values.get("operation") == "delete"
                if values.get("operation") not in {"edit","delete"} or values.get("confirm") is not True:
                    raise ValueError("請先確認記憶操作。")
                self._json(200,self.server.execute(self.server.runtime.manage_memory(memory_id=memory_id,
                    expected_updated_at=values.get("expected_updated_at"),content=values.get("content"),delete=delete,
                    pause_after_delete=values.get("pause_after_delete",False))))
            elif path == "/api/chat":
                exchange = self.server.execute(self.server.runtime.general_chat(values.get("text"), values.get("request_id")))
                self._json(200, {"exchange": exchange})
            elif path == "/api/photos":
                photo = self.server.runtime.store.add(uploaded_image(values), values, request_id=values.get("request_id"))
                self._json(201, {"photo": photo})
            elif path == "/api/contacts":
                contact = ContactStore(self.server.runtime.store).add(
                    values, uploaded_image(values, required=False), request_id=values.get("request_id"))
                self._json(201, {"contact": contact})
            elif len(parts) == 3 and parts[:2] == ["api", "contacts"]:
                contact = ContactStore(self.server.runtime.store).update(
                    parts[2], values, uploaded_image(values, required=False), remove_photo=values.get("remove_photo", False))
                self._json(200, {"contact": contact})
            elif len(parts) == 4 and parts[:2] == ["api", "contacts"] and parts[3] == "delete":
                if values.get("confirm") is not True:
                    raise ValueError("請先確認要刪除這位家人。")
                ContactStore(self.server.runtime.store).delete(parts[2])
                self._motion().remove(parts[2])
                self._json(200, {"deleted": parts[2]})
            elif len(parts) == 3 and parts[:2] == ["api", "portrait-motion"]:
                # Rendered only when the family asks; this computer, no upload.
                if values.get("confirm") is not True:
                    raise ValueError("請先確認要讓這張照片動起來。")
                contacts = ContactStore(self.server.runtime.store)
                contacts.get(parts[2])
                self._json(202, self._motion().start(parts[2], contacts.photo_path(parts[2])))
            elif len(parts) == 4 and parts[:2] == ["api", "portrait-motion"] and parts[3] == "say":
                # A reply read aloud by the persona's moving photo, mouth following the speech.
                exchange_id = values.get("exchange_id")
                if not isinstance(exchange_id, str):
                    raise ValueError("請選擇要朗讀的回覆。")
                contacts = ContactStore(self.server.runtime.store)
                contact = contacts.get(parts[2])
                spoken = self.server.runtime.store.exchange(exchange_id)["spoken_text"]
                # Sentence by sentence: part n starts at the frame where part n-1 stopped.
                state = self.server.talk_parts.setdefault((parts[2], exchange_id), {"parts": reply_parts(spoken), "starts": {0: 0}})
                index = values.get("part", 0)
                if not isinstance(index, int) or not 0 <= index < len(state["parts"]):
                    raise ValueError("這則回覆沒有這一段。")
                if index not in state["starts"]:
                    raise ValueError("請依序朗讀這則回覆的段落。")
                wav = self.server.execute(self.server.runtime.speech_wav(state["parts"][index]))
                clip, frames = self._motion().say(parts[2], contacts.photo_path(parts[2]) if contact["photo_url"] else None,
                                                  wav, start_frame=state["starts"][index])
                state["starts"][index + 1] = state["starts"][index] + frames
                clip_id = secrets.token_hex(16)
                self.server.talk_clips[clip_id] = clip
                while len(self.server.talk_clips) > 24:
                    self.server.talk_clips.pop(next(iter(self.server.talk_clips)))
                while len(self.server.talk_parts) > 12:
                    self.server.talk_parts.pop(next(iter(self.server.talk_parts)))
                self._json(200, {"video_url": f"/talking/{clip_id}.mp4", "part": index, "parts": len(state["parts"]),
                                 "text": state["parts"][index]})
            elif len(parts) == 4 and parts[:2] == ["api", "portrait-motion"] and parts[3] == "greeting":
                if values.get("confirm") is not True:
                    raise ValueError("請先確認要做開場白影片。")
                contacts = ContactStore(self.server.runtime.store)
                contacts.get(parts[2])
                self._json(202, self._motion().start_greeting(parts[2], contacts.photo_path(parts[2])))
            elif len(parts) == 4 and parts[:2] == ["api", "portrait-motion"] and parts[3] == "delete":
                if values.get("confirm") is not True:
                    raise ValueError("請先確認要刪除動態照片。")
                contacts = ContactStore(self.server.runtime.store)
                contact = contacts.get(parts[2])
                self._motion().remove(parts[2])
                self._json(200, self._motion().status(parts[2], contacts.photo_path(parts[2]) if contact["photo_url"] else None))
            elif len(parts) == 4 and parts[:2] == ["api", "photos"] and parts[3] == "delete":
                if values.get("confirm") is not True:
                    raise ValueError("請先確認要刪除這張照片。")
                self._json(200, self.server.execute(self.server.runtime.delete_photo(parts[2])))
            elif len(parts) == 6 and parts[:2] == ["api", "photos"] and parts[3] == "stories" and parts[5] == "delete":
                if values.get("confirm") is not True:
                    raise ValueError("請先確認要刪除這段故事。")
                self._json(200, self.server.execute(self.server.runtime.delete_story(parts[2], parts[4])))
            elif len(parts) == 3 and parts[:2] == ["api", "photos"]:
                self._json(200, {"photo": self.server.runtime.store.update(parts[2], values)})
            elif len(parts) == 4 and parts[:2] == ["api", "photos"] and parts[3] == "chat":
                exchange = self.server.execute(self.server.runtime.chat(parts[2], values.get("text"), values.get("request_id")))
                self._json(200, {"exchange": exchange})
            elif len(parts) == 4 and parts[:2] == ["api", "photos"] and parts[3] == "stories":
                story = self.server.runtime.store.save_story(parts[2], values.get("turn_ids"), values.get("title", ""))
                self._json(201, {"story": story})
            elif path == "/api/anam/session":
                if not getattr(self.server, "anam_ready", False):
                    raise anam.AnamError("這台電腦還沒有設定 Anam 金鑰。")
                self._json(200, {"session_token": anam.session_token(str(values.get("avatar", "")))})
            elif path == "/api/anam/speech":
                # One sentence of a reply as 16 kHz PCM16 for the VoCare 陪伴員 face; like /api/speech it is
                # made from the stored reply, never from text the page sends, and not kept.
                exchange_id = values.get("exchange_id")
                index, speed = values.get("part", 0), values.get("speed", 1)
                if not isinstance(exchange_id, str):
                    raise ValueError("請選擇要朗讀的回覆。")
                if speed not in (0.8, 1, 1.2):
                    raise ValueError("朗讀速度不正確。")
                pieces = reply_parts(self.server.runtime.store.exchange(exchange_id)["spoken_text"])
                if not isinstance(index, int) or not 0 <= index < len(pieces):
                    raise ValueError("這則回覆沒有這一段。")
                pcm = anam.pcm16k(self.server.execute(self.server.runtime.speech_wav(pieces[index], speed=float(speed))))
                self._json(200, {"audio": base64.b64encode(pcm).decode("ascii"), "seconds": round(len(pcm) / (2 * anam.RATE), 2),
                                 "part": index, "parts": len(pieces), "text": pieces[index]})
            elif path == "/api/speech":
                exchange_id = values.get("exchange_id")
                if not isinstance(exchange_id, str):
                    raise ValueError("請選擇要朗讀的回覆。")
                url, segments = self.server.execute(self.server.runtime.speech_with_captions(exchange_id))
                self._json(200, {"audio_url": url, "segments": segments})
            else:
                self._json(404, {"error": "找不到這個功能。"})
        except KeyError:
            self._json(404, {"error": "找不到這筆記憶，請重新整理清單。" if path.startswith("/api/memories/")
                             else "找不到這位家人，請重新整理。" if path.startswith(("/api/contacts/", "/api/portrait-motion/"))
                             else "找不到這張照片或這段對話。"})
        except MotionBusyError as exc:
            self._json(409, {"error": str(exc), "code":"portrait_motion_busy"})
        except anam.AnamError as exc:
            self._json(503, {"error": str(exc), "code":"anam_unavailable"})
        except PhotoDescriptionConflict as exc:
            self._json(409, {"error": str(exc), "code":"photo_description_conflict"})
        except PhotoDescriptionError as exc:
            self._json(503, {"error": str(exc), "code":"photo_description_unavailable"})
        except (ReminderConflictError, ReminderDeliveryBusyError) as exc:
            self._json(409, {"error": str(exc), "code":"delivery_busy" if isinstance(exc, ReminderDeliveryBusyError) else "reminder_conflict"})
        except (ValueError, UnicodeError) as exc:
            self._json(400, {"error": str(exc)})
        except Exception as exc:
            # Exception messages from SDKs may contain payloads/credentials.
            logger.error("Album request failed (%s)", type(exc).__name__)
            self._json(503, {"error": "這次沒有完成。請確認 API 金鑰、網路與本機模型已準備好，再重試；已完成的對話仍保留。"})


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5186)
    parser.add_argument("--data-dir", type=Path, default=Path("data/reminiscence"))
    parser.add_argument("--no-voice", action="store_true", help="text-only local album")
    parser.add_argument("--no-notifications", action="store_true", help="record reminders without showing native notifications")
    parser.add_argument("--online", action="store_true", help="allow downloading uncached local model files")
    parser.add_argument("--robot-bridge", help="robot Foxglove Bridge for live LiDAR on 機器人狀態, e.g. ws://100.64.58.56:8765")
    parser.add_argument("--robot-scan-topic", default="/scan", help="sensor_msgs/msg/LaserScan topic (default /scan)")
    parser.add_argument("--robot-scan-yaw", type=float, default=0.0,
                        help="degrees the LiDAR's forward axis is turned counterclockwise from the robot's front (default 0)")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        robot_scan = robot_scan_config(args.robot_bridge, args.robot_scan_topic, args.robot_scan_yaw)
    except ValueError as exc:
        parser.error(str(exc))
    try:
        with data_lease(args.data_dir,create=True):
            _serve(args,robot_scan)
    except BackupError as exc:
        parser.error(str(exc))


def _serve(args, robot_scan):
    if not args.online:
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
    store = PhotoStore(args.data_dir)
    store.initialize()
    loop = asyncio.new_event_loop()

    def run_loop():
        asyncio.set_event_loop(loop)
        loop.run_forever()

    worker = threading.Thread(target=run_loop, name="album-agent", daemon=True)
    worker.start()
    runtime = AlbumRuntime(store, voice_enabled=not args.no_voice, notifications_enabled=not args.no_notifications)
    server = AlbumServer(args.port, runtime, loop, robot_scan)

    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    print(f"VoCare 陪伴介面：http://127.0.0.1:{server.server_port}/", flush=True)
    print("預設 AI 陪聊，不必準備照片；對話使用現有 Groq Agent。按 Ctrl+C 關閉。", flush=True)
    if restore_needs_review(args.data_dir):
        print("這是待核對的還原副本：背景整理、雲端 AI 及提醒通知暫停。請先查看備份／還原說明。",flush=True)
    if robot_scan:
        print(f"機器人狀態的 LiDAR：{robot_scan['url']} 的 {robot_scan['topic']}（由瀏覽器訂閱）", flush=True)
    try:
        server.execute(runtime.start_reminders())
        asyncio.run_coroutine_threadsafe(runtime.recover_pending(), loop)
        server.serve_forever()
    finally:
        server.server_close()
        try:
            server.execute(runtime.close())
        finally:
            loop.call_soon_threadsafe(loop.stop)
            worker.join()
            loop.close()


if __name__ == "__main__":
    main()
