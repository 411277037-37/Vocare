"""Idle motion for the chat persona's photo (家人聯絡 → 設為聊天畫面的陪伴形象).

The family asks for it explicitly; it is rendered on this computer by app.avatar.idle_portrait,
one photo at a time in a background thread, and kept beside the contact photos as
<data-dir>/contacts/motion/<contact id>-<key>.mp4 with a .jpg poster. The key hashes the exact photo
and the render format, so a replaced photo never shows an old face and an older format is redone;
deleting the contact deletes its videos. With a loop ready, live replies can be lip-synced too (say()):
the reply's speech is mouthed by the same loop, about 0.7–0.8 times the speech after the face cache.

When this computer can read aloud (Kokoro), the same job then makes <contact id>-<key>-greeting.mp4:
the idle loop saying the chat's fixed opening line in VoCare's voice, its mouth redrawn by Wav2Lip
(app.avatar.idle_portrait.render_lipsync). Wav2Lip's face boxes of the loop are cached in
<contact id>-lipsync/, derived from the photo, so they go with the contact like the videos do.
"""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from app.avatar.idle_portrait import environment_problem, lipsync_problem, render_idle_loop, render_lipsync
from app.avatar.provider import FaceDetectionError


logger = logging.getLogger(__name__)
VIDEO_NAME = re.compile(r"[0-9a-f]{32}-[0-9a-f]{16}(-greeting)?\.(mp4|jpg)")
GREETING_TEXT = "今天過得好嗎？有什麼想和我聊的嗎？"  # the chat's fixed opener, also its first caption
# Part of every file's key: bump it when the render changes (v2: face-centred framing and a poster;
# v4: a soft margin from the photo's edge colours against edge stripes, motion at 1.5x;
# v5: framed on the moving region, or the whole photo for a close-up;
# v6: gentle motion, head sway and blinks only, at the recorded strength; v7: a second blink).
RENDER_FORMAT = b"idle-v7-gentle-two-blinks"


class MotionBusyError(RuntimeError):
    pass


class PortraitMotion:
    def __init__(self, contacts_dir: Path, render: Callable[[Path, Path], dict] = render_idle_loop,
                 environment: Callable[[], str] = environment_problem,
                 speak: Callable[[str], bytes] | None = None, talk: Callable[..., dict] = render_lipsync,
                 lipsync: Callable[[], str] = lipsync_problem):
        self.root = Path(contacts_dir) / "motion"
        self.render = render
        self.environment = environment
        self.speak = speak  # text -> WAV bytes in VoCare's voice; None when reading aloud is off
        self.talk = talk
        self.lipsync = lipsync
        self.lock = threading.Lock()
        self.say_lock = threading.Lock()  # one lip-synced reply at a time
        self.jobs: dict[str, dict] = {}
        self.greetings: dict[str, dict] = {}

    def _busy(self) -> bool:
        """Called with the lock held: any render, idle or greeting, already running."""
        return any(job["state"] == "running" for job in (*self.jobs.values(), *self.greetings.values()))

    def _greeting(self, contact_id: str, key: str) -> dict:
        name = f"{contact_id}-{key}-greeting.mp4"
        if (self.root / name).is_file():
            return {"greeting_state": "ready", "greeting": f"/portrait-motion/{name}"}
        with self.lock:
            job = self.greetings.get(contact_id)
        if job and job["key"] == key:
            return {"greeting_state": job["state"], "greeting": "", "greeting_error": job.get("error", "")}
        return {"greeting_state": "unavailable" if self.speak is None else "none", "greeting": ""}

    @staticmethod
    def _key(photo: bytes) -> str:
        return hashlib.sha256(RENDER_FORMAT + photo).hexdigest()[:16]

    def video_path(self, name: str) -> Path:
        if not VIDEO_NAME.fullmatch(name):
            raise KeyError("找不到這段動態照片。")
        return self.root / name

    def status(self, contact_id: str, photo_path: Path | None) -> dict:
        if photo_path is None or not photo_path.is_file():
            return {"state": "no_photo"}
        key = self._key(photo_path.read_bytes())
        name = f"{contact_id}-{key}.mp4"
        if (self.root / name).is_file():
            poster = (self.root / name).with_suffix(".jpg")
            return {"state": "ready", "url": f"/portrait-motion/{name}",
                    "poster": f"/portrait-motion/{poster.name}" if poster.is_file() else "", **self._greeting(contact_id, key),
                    # Replies can be mouthed by this loop when there is a voice and Wav2Lip is installed.
                    "talking": self.speak is not None and not self.lipsync()}
        with self.lock:
            job = self.jobs.get(contact_id)
        if job and job["key"] == key:
            return {"state": job["state"], "error": job.get("error", ""), "started_at": job["started_at"]}
        problem = self.environment()
        return {"state": "unavailable", "error": "這台電腦還沒有安裝動態照片需要的模型。"} if problem else {"state": "none"}

    def start(self, contact_id: str, photo_path: Path | None) -> dict:
        current = self.status(contact_id, photo_path)
        if current["state"] in {"no_photo", "ready", "running", "unavailable"}:
            return current
        photo = photo_path.read_bytes()
        key = self._key(photo)
        with self.lock:
            if self._busy():
                raise MotionBusyError("另一張照片正在產生動態，完成後再試一次。")
            self.jobs[contact_id] = {"state": "running", "key": key, "started_at": time.time()}
            if self.speak is not None:
                self.greetings[contact_id] = {"state": "running", "key": key}
        # Render from a copy so a photo replaced mid-render cannot mix two faces.
        threading.Thread(target=self._run, args=(contact_id, key, photo), name="portrait-motion", daemon=True).start()
        return self.status(contact_id, photo_path)

    def _run(self, contact_id: str, key: str, photo: bytes) -> None:
        try:
            with tempfile.TemporaryDirectory(prefix="vocare-portrait-") as work:
                source = Path(work) / "portrait.jpg"
                source.write_bytes(photo)
                result = self.render(source, self.root / f"{contact_id}-{key}.mp4")
            with self.lock:
                wanted = self.jobs.get(contact_id, {}).get("key") == key
            if not wanted:  # the contact was deleted while rendering
                for made in self.root.glob(f"{contact_id}-{key}.*"):
                    made.unlink(missing_ok=True)
                return
            for old in self.root.glob(f"{contact_id}-*"):
                if not old.name.startswith(f"{contact_id}-{key}"):
                    shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)
            logger.info("Portrait motion ready in %.0fs", float(result.get("total_seconds", 0)))
            with self.lock:
                self.jobs.pop(contact_id, None)
        except FaceDetectionError:
            self._fail(contact_id, "照片裡找不到清楚的臉。請換一張正面、臉部清楚的照片再試。")
            return
        except Exception as exc:
            logger.warning("Portrait motion failed (%s)", type(exc).__name__)
            self._fail(contact_id, "動態照片沒有完成，可能是本機模型無法執行。照片本身沒有改變，可以再試一次。")
            return
        if self.speak is not None:
            self._make_greeting(contact_id, key)

    def start_greeting(self, contact_id: str, photo_path: Path | None) -> dict:
        """For a photo whose idle loop exists but has no greeting yet (made before greetings existed)."""
        current = self.status(contact_id, photo_path)
        if current["state"] != "ready" or current.get("greeting_state") not in {"none", "failed"}:
            return current
        key = self._key(photo_path.read_bytes())
        with self.lock:
            if self._busy():
                raise MotionBusyError("另一張照片正在產生動態，完成後再試一次。")
            self.greetings[contact_id] = {"state": "running", "key": key}
        threading.Thread(target=self._make_greeting, args=(contact_id, key), name="portrait-greeting", daemon=True).start()
        return self.status(contact_id, photo_path)

    def _make_greeting(self, contact_id: str, key: str) -> None:
        target = self.root / f"{contact_id}-{key}-greeting.mp4"
        try:
            wav = self.speak(GREETING_TEXT)
            with tempfile.TemporaryDirectory(prefix="vocare-greeting-") as work:
                audio = Path(work) / "greeting.wav"
                audio.write_bytes(wav)
                self.talk(self.root / f"{contact_id}-{key}.mp4", audio, target, cache_root=self.root / f"{contact_id}-lipsync")
            with self.lock:
                wanted = self.greetings.get(contact_id, {}).get("key") == key
                if wanted:
                    self.greetings.pop(contact_id, None)
            if not wanted:  # the contact was deleted while rendering
                target.unlink(missing_ok=True)
        except FaceDetectionError:
            self._fail_greeting(contact_id, key, "照片裡找不到清楚的臉，做不出開場白。")
        except Exception as exc:
            logger.warning("Portrait greeting failed (%s)", type(exc).__name__)
            self._fail_greeting(contact_id, key, "開場白影片沒有完成；待機的動態照片不受影響，可以再試一次。")

    def warm(self) -> None:
        """Start the lip-sync worker in the background so the first reply does not wait for it."""
        from app.avatar import idle_portrait
        if self.speak is None or self.lipsync() or self.talk is not render_lipsync:
            return
        worker = idle_portrait._LIPSYNC
        if worker.process is None or worker.process.poll() is not None:
            def start():
                with worker.lock:
                    if worker.process is None or worker.process.poll() is not None:
                        try:
                            worker._start()
                        except Exception as exc:
                            logger.warning("Lip-sync worker did not start (%s)", type(exc).__name__)
            threading.Thread(target=start, name="lipsync-warm", daemon=True).start()

    def say(self, contact_id: str, photo_path: Path | None, wav: bytes, start_frame: int = 0) -> tuple[bytes, int]:
        """`wav` mouthed by the contact's idle loop, from `start_frame` on: an MP4 with that sound and the
        number of frames it used, returned and not kept on disk (a reply can mention health).
        Raises KeyError when the loop for this photo is not ready."""
        if photo_path is None or not photo_path.is_file():
            raise KeyError("這位家人還沒有照片。")
        key = self._key(photo_path.read_bytes())
        base = self.root / f"{contact_id}-{key}.mp4"
        if not base.is_file():
            raise KeyError("動態照片還沒做好。")
        with self.say_lock, tempfile.TemporaryDirectory(prefix="vocare-say-") as work:
            audio, out = Path(work) / "reply.wav", Path(work) / "reply.mp4"
            audio.write_bytes(wav)
            result = self.talk(base, audio, out, cache_root=self.root / f"{contact_id}-lipsync", start_frame=start_frame)
            return out.read_bytes(), int((result or {}).get("frames", 0))

    def _fail_greeting(self, contact_id: str, key: str, message: str) -> None:
        with self.lock:
            if self.greetings.get(contact_id, {}).get("key") == key:
                self.greetings[contact_id].update(state="failed", error=message)

    def _fail(self, contact_id: str, message: str) -> None:
        with self.lock:
            if contact_id in self.jobs:
                self.jobs[contact_id].update(state="failed", error=message)
            self.greetings.pop(contact_id, None)  # no idle loop, so no greeting either

    def remove(self, contact_id: str) -> None:
        with self.lock:
            self.jobs.pop(contact_id, None)
            self.greetings.pop(contact_id, None)
        for made in self.root.glob(f"{contact_id}-*"):
            shutil.rmtree(made, ignore_errors=True) if made.is_dir() else made.unlink(missing_ok=True)
        if self.root.is_dir() and not any(self.root.iterdir()):
            shutil.rmtree(self.root, ignore_errors=True)
