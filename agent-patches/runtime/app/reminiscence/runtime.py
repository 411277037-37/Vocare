"""Own one Agent on a persistent asyncio loop, with photo-scoped history."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextlib import nullcontext
import hashlib
import io
import logging
import os
from types import SimpleNamespace
from pathlib import Path
import shutil
import tempfile
import uuid
import wave
from datetime import datetime

from .storage import PhotoStore
from .backup import restore_needs_review

logger = logging.getLogger(__name__)
VALID_SPEECH_PROVIDERS = {"local", "gemini"}


def speech_provider_mode(kind: str) -> str:
    """Return 'local' or 'gemini' for kind ('stt' or 'tts')."""
    from app.stt.gemini_stt_provider import read_env_setting

    specific = read_env_setting(f"VOCARE_{kind.upper()}_PROVIDER")
    shared = read_env_setting("VOCARE_SPEECH_PROVIDER")
    mode = (specific or shared or "local").lower()
    if mode not in VALID_SPEECH_PROVIDERS:
        raise ValueError(f"Unsupported {kind} speech provider: {mode!r}; choose 'local' or 'gemini'")
    return mode


class AlbumRuntime:
    def __init__(self, store: PhotoStore, *, stack_factory=None, voice_enabled: bool = True,
                 notifications_enabled: bool = False, reminder_notifier=None, photo_describer=None):
        self.store = store
        self.stack_factory = stack_factory
        self.voice_enabled = voice_enabled
        self.stack = None
        self.lock = asyncio.Lock()
        self.audio_lock = asyncio.Lock()
        self.vision_lock = asyncio.Lock()
        self.photo_describer = photo_describer
        self.recognizer = None
        self.tts = None
        self.audio: OrderedDict[str, bytes] = OrderedDict()
        self.recovery_error = False
        self.memory_sync_pending = False
        self.notifications_enabled = notifications_enabled
        self.reminder_notifier = reminder_notifier
        self.reminder_scheduler = None
        self.reminder_task = None
        self._reminder_start_lock = asyncio.Lock()
        self._close_task = None
        self._closed = False

    def notification_state(self) -> dict:
        result = {"enabled": self.notifications_enabled,
                  "running": bool(self.reminder_task and not self.reminder_task.done())}
        if restore_needs_review(self.store.data_dir):
            result["restore_review_required"] = True
        return result

    async def _sync_resolved_reminders(self) -> None:
        from app.memory.storage import MemoryStore
        from app.reminders.storage import ReminderStore
        path = self.store.data_dir / "reminders.db"
        if path.exists():
            rows = await asyncio.to_thread(ReminderStore(path).resolved_reminders)
            memory = MemoryStore(self.store.db_path)
            retired = await asyncio.to_thread(memory.retired_reminder_ids)
            for reminder in rows:
                if reminder.id in retired:
                    continue
                await asyncio.to_thread(memory.retire_reminder, reminder.id,
                                        now=datetime.fromisoformat(reminder.resolved_at))
                if self.stack is not None:
                    self.memory_sync_pending = True
            schedules = await asyncio.to_thread(ReminderStore(path).pending_schedule_sync)
            for request_id, affected in schedules:
                for reminder_id in affected:
                    await asyncio.to_thread(memory.retire_reminder, reminder_id)
                self.memory_sync_pending = self.memory_sync_pending or bool(affected)
                await asyncio.to_thread(ReminderStore(path).mark_schedule_synced, request_id)

    async def start_reminders(self) -> None:
        """Server-owned scheduler; no browser permission or cloud API needed."""
        async with self._reminder_start_lock:
            if self._closed or restore_needs_review(self.store.data_dir):
                return
            await self._start_reminders_owned()

    async def _start_reminders_owned(self) -> None:
        await self._sync_resolved_reminders()
        if not self.notifications_enabled or self.reminder_task is not None:
            return
        from app.reminders.notifier import MacOSNotificationNotifier
        from app.reminders.scheduler import ReminderScheduler
        from app.reminders.storage import ReminderStore
        store = ReminderStore(self.store.data_dir / "reminders.db")
        await asyncio.to_thread(store.initialize)
        self.reminder_scheduler = ReminderScheduler(
            store, self.reminder_notifier if self.reminder_notifier is not None else MacOSNotificationNotifier(title="VoCare 提醒"),
        )
        self.reminder_task = asyncio.create_task(self.reminder_scheduler.run_forever(), name="web-reminder-scheduler")

    def reminder_state(self, *, scope: str = "pending", offset: int = 0, cursor: str = "") -> dict:
        from app.reminders.storage import ReminderStore
        from .reminders import reminder_details
        # Validate even when no reminder DB has been created yet.
        if scope not in {"pending", "history"} or type(offset) is not int or offset != 0 or not isinstance(cursor, str):
            raise ValueError("提醒分頁不正確。")
        path = self.store.data_dir / "reminders.db"
        if cursor and not path.exists():
            raise ValueError("提醒分頁已失效，請重新整理提醒清單。")
        result = ReminderStore(path).management_cursor_page(scope=scope, cursor=cursor) if path.exists() else {
            "rows": [], "scope": scope, "limit": 50, "total": 0, "next_cursor": None,
        }
        return {**result, "rows": [reminder_details(row) for row in result["rows"]],
                "notifications": self.notification_state()}

    async def manage_reminder(self, reminder_id: int, operation: str, *, expected_remind_at: str,
                              expected_status: str, expected_title: str, expected_revision: int | None = None) -> dict:
        from app.memory.storage import MemoryStore
        from app.reminders.storage import ReminderStore
        from .reminders import reminder_details
        # A long cloud conversation must not delay cancellation of a reminder.
        # The store owns delivery exclusion and schedule-version validation.
        reminder = await asyncio.to_thread(
            ReminderStore(self.store.data_dir / "reminders.db").resolve, reminder_id, operation,
            expected_remind_at=expected_remind_at, expected_status=expected_status, expected_title=expected_title,
            expected_revision=expected_revision,
        )
        memory_sync_pending = False
        if reminder.resolved_at is not None:
            try:
                await asyncio.to_thread(MemoryStore(self.store.db_path).retire_reminder, reminder.id)
                if self.stack is not None:
                    await asyncio.to_thread(self.stack.session.memory.refresh_context)
            except Exception:
                # Resolution already committed. Reconcile before the next chat
                # and at startup rather than reporting a successful cancel as a
                # failed write that the person must repeat.
                memory_sync_pending = True
                self.memory_sync_pending = True
                logger.warning("Reminder resolved; linked memory synchronization deferred")
        return {"reminder": reminder_details(reminder), "memory_sync_pending": memory_sync_pending}

    async def schedule_reminder(self, operation: str, values: dict) -> dict:
        from app.reminders.storage import ReminderStore
        from app.reminders.schemas import Reminder
        from app.memory.storage import MemoryStore
        from .reminders import reminder_details
        result = await asyncio.to_thread(ReminderStore(self.store.data_dir / "reminders.db").manage_schedule, operation, values)
        pending = False
        try:
            for reminder_id in result["affected_ids"]:
                await asyncio.to_thread(MemoryStore(self.store.db_path).retire_reminder, reminder_id)
            if result["affected_ids"] and self.stack is not None:
                await asyncio.to_thread(self.stack.session.memory.refresh_context)
            await asyncio.to_thread(ReminderStore(self.store.data_dir / "reminders.db").mark_schedule_synced, values["request_id"])
        except Exception:
            pending = True
            self.memory_sync_pending = True
            logger.warning("Reminder schedule committed; memory synchronization deferred")
        return {"reminder": reminder_details(Reminder.from_row(result["reminder"])), "affected_ids": result["affected_ids"], "memory_sync_pending": pending}

    async def _ensure_stack(self):
        if restore_needs_review(self.store.data_dir):
            raise ValueError("還原副本尚待核對；雲端聊天與背景整理暫停。請先核對資料與提醒，關閉服務後明確確認恢復背景工作。")
        if self._closed:
            raise RuntimeError("陪聊服務已關閉。")
        if self.stack is None:
            if self.stack_factory is not None:
                self.stack = await self.stack_factory()
            else:
                from app.agent.cli import build_parser, build_text_stack
                args = build_parser().parse_args(["--data-dir", str(self.store.data_dir)])
                self.stack = await build_text_stack(args)
        return self.stack

    async def recover_pending(self) -> None:
        if restore_needs_review(self.store.data_dir):
            return
        from app.memory.storage import MemoryStore
        await self._sync_resolved_reminders()
        if not MemoryStore(self.store.db_path).pending_turns():
            return
        try:
            async with self.lock:
                await self._ensure_stack()
            self.recovery_error = False
        except Exception:
            self.recovery_error = True
            logger.warning("Pending memory recovery deferred; durable jobs retained")

    def memory_state(self, offset: int = 0) -> dict:
        from app.memory.storage import MemoryStore
        result = MemoryStore(self.store.db_path).management_page(offset=offset)
        result["processing"] = bool(self.stack and self.stack.session.memory._background_tasks)
        result["recovery_deferred"] = self.recovery_error
        result["memory_sync_pending"] = self.memory_sync_pending
        return result

    async def _sync_managed_memory(self) -> None:
        """Refresh derived state after a committed user correction, before reuse."""
        from app.memory.storage import MemoryStore
        if self.stack is not None:
            memory = self.stack.session.memory
            async with memory._pending_lock:
                current = {row["turn_id"] for row in MemoryStore(self.store.db_path).pending_turns()}
                memory._pending = [turn for turn in memory._pending if turn.turn_id in current]
            memory.refresh_context()
            # A correction drops the row's old vector. Re-embed now: life stories
            # are not in the per-turn context, so semantic search is their only
            # recall path. Best effort; a failure is reported and retried lazily.
            await asyncio.to_thread(memory._backfill_embeddings)
        self.memory_sync_pending = False

    async def manage_memory(self, *, enabled: bool | None = None, memory_id: int | None = None,
                            expected_updated_at: str = "", content: str | None = None, delete: bool = False,
                            pause_after_delete: bool = False) -> dict:
        from app.memory.storage import MemoryStore
        async with self.lock:
            store = MemoryStore(self.store.db_path)
            if memory_id is not None:
                store.manage_memory(memory_id, expected_updated_at=expected_updated_at, content=content,
                    delete=delete, pause_after_delete=pause_after_delete)
            elif enabled is not None:
                if pause_after_delete:
                    raise ValueError("只有刪除記憶時可以選擇暫停保存。")
                store.set_memory_enabled(enabled)
            else:
                raise ValueError("請指定記憶操作。")
            self.memory_sync_pending = True
            try:
                await self._sync_managed_memory()
            except Exception:
                logger.warning("Memory management committed; context synchronization deferred")
            try:
                result = self.memory_state()
            except Exception:
                # The mutation already committed. A failed derived read must
                # not invite the person to repeat a successful deletion/edit.
                result = {"refresh_deferred": True}
            return {**result, "committed": True, "memory_sync_pending": self.memory_sync_pending}

    async def delete_photo(self, photo_id: str) -> dict:
        # Under the chat lock: a reply being written about this photo finishes first.
        async with self.lock:
            return self.store.delete(photo_id)

    async def delete_story(self, photo_id: str, story_id: str) -> dict:
        async with self.lock:
            return self.store.delete_story(photo_id, story_id)

    async def chat(self, photo_id: str, text: str, request_id: str) -> dict:
        return await self._respond(text, request_id, photo_id=photo_id)

    async def general_chat(self, text: str, request_id: str) -> dict:
        return await self._respond(text, request_id)

    async def _respond(self, text: str, request_id: str, *, photo_id: str | None = None) -> dict:
        if not isinstance(text, str) or not text.strip() or len(text) > 4000:
            raise ValueError("請輸入 1 至 4000 字的訊息。")
        if not isinstance(request_id, str) or not 8 <= len(request_id) <= 100:
            raise ValueError("對話識別碼不正確，請重新送出。")
        text = text.strip()
        # Do not queue a local safety hit behind another cloud request.
        from app.agent.safety import check_urgent_rules
        safety = check_urgent_rules(text)
        if safety.triggered:
            if photo_id is not None:
                self.store.get(photo_id)
            cached = self.store.cached(request_id)
            if cached is not None:
                if cached["photo_id"] != photo_id or cached["input_hash"] != hashlib.sha256(text.encode()).hexdigest():
                    raise ValueError("這個對話識別碼已經用於其他訊息。")
                return cached
            reply = SimpleNamespace(status="blocked_by_safety",route=None,text=safety.user_message,spoken_text=safety.user_message,sources=())
            exchange = self.store.record(photo_id,text,request_id,reply)
            try:
                from app.decision_trace import DecisionTraceRecorder, DecisionTraceStore
                from app.agent.service import build_agent_plan
                trace = DecisionTraceRecorder(DecisionTraceStore(self.store.data_dir / "decision_traces.db"))
                trace_id = trace.start_turn(conversation_id="web-local-safety")
                trace.record_plan(trace_id,build_agent_plan(text,safety_checker=lambda _: safety),planning_ms=0)
                trace.finalize(trace_id,"blocked_by_safety",assistant_turn_delivered=True)
            except Exception:
                logger.warning("Local safety trace could not be recorded")
            return exchange
        # One shared model/session. The photo is pinned before any awaited work,
        # and the next request restores ONLY its own delivered history.
        async with self.lock:
            await self._sync_resolved_reminders()
            if photo_id is not None:
                self.store.get(photo_id)
            cached = self.store.cached(request_id)
            if cached is not None:
                if cached["photo_id"] != photo_id or cached["input_hash"] != hashlib.sha256(text.encode()).hexdigest():
                    raise ValueError("這個對話識別碼已經用於其他訊息。")
                return cached
            stack = await self._ensure_stack()
            if self.memory_sync_pending:
                # Fail closed if synchronization is still unavailable: never
                # reuse the stale derived memory context in another chat.
                await self._sync_managed_memory()
            # Startup can yield while another request edits the caption. Read
            # the snapshot after preparation, then guard its revision at commit.
            context = self.store.context(photo_id) if photo_id is not None else None
            stack.session.history.turns[:] = self.store.history(photo_id) if photo_id is not None else self.store.general_history()
            delivered = []

            def deliver(result):
                version = (
                    context.updated_at if context is not None and result.status == "completed"
                    and result.route == "chat" else None
                )
                # Action confirmations remain deliverable: an edit must not
                # hide a reminder that the tool already committed.
                delivered.append(self.store.record(photo_id, text, request_id, result, enqueue_memory=True,
                    **({"expected_photo_updated_at": version} if version is not None else {})))

            await stack.session.respond(text, deliver=deliver, photo_context=context, memory_turn_id=request_id)
            return delivered[0]

    async def describe_photo(self, values: dict) -> dict:
        if restore_needs_review(self.store.data_dir):
            raise ValueError("還原副本尚待核對，雲端照片描述暫停。")
        from .vision import (PHOTO_VISION_CONSENT_VERSION, GroqPhotoDescriber,
                             PhotoDescriptionConflict, description_text, prepare_vision_image)
        if values.get("consent_version") != PHOTO_VISION_CONSENT_VERSION:
            raise ValueError("請先確認這次照片傳送至 Groq 的選擇。")
        if self._closed:
            raise ValueError("陪聊服務已關閉。")
        if self.vision_lock.locked():
            raise PhotoDescriptionConflict("另一張照片仍在分析，請稍後自行再試；沒有排入新的分析。")
        if set(values) - {"consent_version", "image_base64", "photo_id", "rotation", "expected_updated_at"}:
            raise ValueError("照片分析參數不正確。")
        photo_id = values.get("photo_id")
        if ("photo_id" in values) == ("image_base64" in values):
            raise ValueError("請只提供一張新照片或一張既有照片。")
        if photo_id is not None and (not isinstance(photo_id, str) or not photo_id):
            raise ValueError("照片識別碼不正確。")
        async with self.vision_lock:
            stamp = None
            if photo_id is not None:
                photo = self.store.get(photo_id)
                stamp = photo["updated_at"]
                if values.get("expected_updated_at") != stamp:
                    raise PhotoDescriptionConflict("照片資訊已變更，請重新開啟編輯再分析；照片尚未傳送。")
                data = self.store.image_path(photo_id).read_bytes()
                rotation = values.get("rotation", photo.get("rotation") or 0)
            else:
                import base64
                import binascii
                encoded = values.get("image_base64")
                if not isinstance(encoded, str):
                    raise ValueError("請選擇一張照片。")
                try:
                    data = base64.b64decode(encoded, validate=True)
                except (ValueError, binascii.Error):
                    raise ValueError("照片資料不完整。") from None
                rotation = values.get("rotation", 0)
            prepared = await asyncio.to_thread(prepare_vision_image, data, rotation)
            if self._closed:
                raise ValueError("陪聊服務已關閉，照片未送出。")
            # Preparing a large copy yields to other operations. Do not hand a
            # deleted or superseded photo to the cloud provider just because
            # its old bytes were already read before preparation began.
            if photo_id is not None and self.store.get(photo_id)["updated_at"] != stamp:
                raise PhotoDescriptionConflict("準備期間照片資訊已變更，照片尚未傳送；請重新開啟編輯再確認。")
            provider = self.photo_describer or GroqPhotoDescriber()
            from .vision import PhotoDescriptionError
            try:
                async with asyncio.timeout(45):
                    description = description_text(await provider.describe(prepared))
            except TimeoutError:
                raise PhotoDescriptionError("照片描述逾時，沒有保存草稿；不會自動重試，仍可手動填寫背景。") from None
            if photo_id is not None and self.store.get(photo_id)["updated_at"] != stamp:
                raise PhotoDescriptionConflict("分析期間照片資訊已變更，未套用舊描述；請重新開啟編輯。")
            return {"description": description, "source": "ai_draft", "review_required": True,
                    "photo_id": photo_id, "photo_updated_at": stamp}

    @staticmethod
    def _audio_lock_for(mode: str, lock: asyncio.Lock):
        return lock if mode == "local" else nullcontext()

    @staticmethod
    def _build_recognizer(mode: str):
        if mode == "gemini":
            from app.stt.gemini_stt_provider import GeminiSTTProvider
            return GeminiSTTProvider()
        from app.stt.hybrid_streaming import TRADITIONAL_CHINESE_PROMPT
        from app.stt.mlx_whisper_provider import MLXWhisperProvider
        # Same final-pass options as the native voice pipeline;
        # without the prompt Whisper often answered in Simplified.
        return MLXWhisperProvider(
            language="zh", initial_prompt=TRADITIONAL_CHINESE_PROMPT,
            condition_on_previous_text=False,
            hallucination_silence_threshold=1.0,
        )

    @staticmethod
    def _build_tts(mode: str):
        if mode == "gemini":
            from app.tts.gemini_tts_provider import GeminiTTSProvider
            return GeminiTTSProvider()
        from app.tts.kokoro_provider import KokoroProvider
        return KokoroProvider()

    @staticmethod
    async def _convert_to_wav_with_ffmpeg(data: bytes, suffix: str) -> bytes:
        with tempfile.TemporaryDirectory(prefix="companion-album-audio-") as directory:
            source = Path(directory) / ("recording" + suffix)
            destination = Path(directory) / "recording.wav"
            source.write_bytes(data)
            process = await asyncio.create_subprocess_exec(
                "ffmpeg", "-nostdin", "-loglevel", "error", "-i", str(source),
                "-t", "91", "-ac", "1", "-ar", "16000", str(destination),
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            try:
                await asyncio.wait_for(process.wait(), timeout=30)
            except BaseException:
                if process.returncode is None:
                    process.kill()
                await process.wait()
                raise
            if process.returncode != 0 or not destination.is_file():
                raise ValueError("無法讀取錄音，請重新錄製。")
            return destination.read_bytes()

    async def transcribe(self, data: bytes, media_type: str) -> str:
        if not self.voice_enabled:
            raise ValueError("目前未啟用語音，仍可用文字聊天。")
        suffixes = {"audio/webm": ".webm", "audio/mp4": ".m4a", "audio/ogg": ".ogg", "audio/wav": ".wav"}
        clean_mime = media_type.split(";")[0].strip().lower()
        suffix = suffixes.get(clean_mime)
        if suffix is None or not data or len(data) > 8 * 1024 * 1024:
            raise ValueError("錄音格式不支援或超過 8 MB。")
        mode = speech_provider_mode("stt")
        has_ffmpeg = bool(shutil.which("ffmpeg"))
        if mode == "local" and not has_ffmpeg:
            raise ValueError("找不到 ffmpeg，請先安裝後再使用錄音。")
        async with AlbumRuntime._audio_lock_for(mode, self.audio_lock):
            if self.recognizer is None:
                self.recognizer = AlbumRuntime._build_recognizer(mode)
            recognizer = self.recognizer
            audio_bytes = data
            audio_mime = clean_mime
            if has_ffmpeg:
                audio_bytes = await AlbumRuntime._convert_to_wav_with_ffmpeg(data, suffix)
                audio_mime = "audio/wav"
                suffix = ".wav"
            if audio_mime == "audio/wav":
                with wave.open(io.BytesIO(audio_bytes)) as wav:
                    duration = wav.getnframes() / wav.getframerate()
                if duration <= 0 or duration > 90:
                    raise ValueError("每段錄音請控制在 90 秒內。")
            if mode == "gemini" and hasattr(recognizer, "transcribe_bytes"):
                result = await recognizer.transcribe_bytes(audio_bytes, audio_mime)
            else:
                with tempfile.TemporaryDirectory(prefix="companion-album-stt-") as directory:
                    source = Path(directory) / ("recording" + suffix)
                    source.write_bytes(audio_bytes)
                    result = await recognizer.transcribe(str(source))
            if not result.text.strip():
                raise ValueError("這次沒有聽清楚，請再說一次或輸入文字。")
            return result.text.strip()

    async def speech_wav(self, text: str, speed: float | None = None, voice: str | None = None) -> bytes:
        """`text` read aloud by the configured TTS voice, as a WAV. Local Kokoro serializes via audio_lock;
        cloud Gemini runs concurrently. `speed` (0.5-2) is for Kokoro / Anam; `voice` maps cleanly across both."""
        if not self.voice_enabled:
            raise ValueError("目前未啟用回覆朗讀。")
        mode = speech_provider_mode("tts")
        async with AlbumRuntime._audio_lock_for(mode, self.audio_lock):
            if self.tts is None:
                self.tts = AlbumRuntime._build_tts(mode)
            if hasattr(self.tts, "synthesize_wav_bytes"):
                wav_bytes, _ = await self.tts.synthesize_wav_bytes(text, voice=voice, speed=speed)
                return wav_bytes
            rendered = await self.tts.render_audio(text, voice=voice, speed=speed)
            import numpy as np
            output = io.BytesIO()
            with wave.open(output, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(rendered.sample_rate)
                wav.writeframes((np.clip(rendered.samples, -1, 1) * 32767).astype("<i2").tobytes())
            return output.getvalue()

    async def speech(self, exchange_id: str) -> str:
        return (await self.speech_with_captions(exchange_id))[0]

    async def speech_with_captions(self, exchange_id: str) -> tuple[str, list[dict]]:
        """The reply read aloud as one WAV, made caption line by caption line (captions.reply_parts) with a
        short pause between, and where each line sits in it: [{text, start, end}] in seconds of the audio,
        so the stage's caption can follow the player's own clock (pause, seek and speed included)."""
        if not self.voice_enabled:
            raise ValueError("目前未啟用回覆朗讀。")
        from .captions import reply_parts
        import numpy as np
        exchange = self.store.exchange(exchange_id)
        lines = reply_parts(exchange["spoken_text"])
        mode = speech_provider_mode("tts")
        async with AlbumRuntime._audio_lock_for(mode, self.audio_lock):
            if self.tts is None:
                self.tts = AlbumRuntime._build_tts(mode)
            pieces, segments, rate, position = [], [], None, 0
            for line in lines:
                rendered = await self.tts.render_audio(line)
                rate = rate or rendered.sample_rate
                samples = np.clip(np.asarray(rendered.samples, dtype=np.float32).reshape(-1), -1, 1)
                if pieces:  # a breath between lines
                    pause_frames = round(rate * 0.12)
                    pieces.append(np.zeros(pause_frames, dtype=np.float32))
                    position += pause_frames
                segments.append({"text": line, "start": round(position / rate, 3), "end": round((position + len(samples)) / rate, 3)})
                pieces.append(samples)
                position += len(samples)
            output = io.BytesIO()
            with wave.open(output, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(rate or 24000)
                wav.writeframes((np.concatenate(pieces) * 32767).astype("<i2").tobytes() if pieces else b"")
            audio_id = uuid.uuid4().hex
            self.audio[audio_id] = output.getvalue()
            while len(self.audio) > 8:
                self.audio.popitem(last=False)
            return f"/audio/{audio_id}.wav", segments

    async def close(self) -> None:
        if self._close_task is None:
            self._closed = True
            self._close_task = asyncio.create_task(self._close_owned(), name="web-runtime-close")
        cancellation = None
        while True:
            try:
                await asyncio.shield(self._close_task)
                break
            except asyncio.CancelledError as exc:
                if self._close_task.cancelled():
                    raise
                cancellation = cancellation or exc
        if cancellation is not None:
            raise cancellation

    async def _close_owned(self) -> None:
        # The image provider owns a bounded, short-lived HTTP client. Drain it
        # before stopping the event loop, without loading any Agent/audio model.
        async with self.vision_lock:
            pass
        async with self._reminder_start_lock:
            if self.reminder_scheduler is not None:
                self.reminder_scheduler.stop()
        if self.reminder_scheduler is not None:
            await self.reminder_task
        async with self.lock:
            if self.stack is not None:
                try:
                    await self.stack.session.memory.shutdown()
                finally:
                    await self.stack.groq.close()
        async with self.audio_lock:
            if self.tts is not None:
                await asyncio.to_thread(self.tts.close)
            self.audio.clear()
