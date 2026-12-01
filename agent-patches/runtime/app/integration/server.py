"""Authenticated local model service for the VoCare FastAPI gateway.

Run with the companion Python environment; one worker owns model/session state.
All durable user state and request receipts live in PostgreSQL, not local SQLite.
The health-education retrieval index remains a read-only local reference asset.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import logging
import time
import os
import threading
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field, StrictBool
from psycopg.types.json import Jsonb

from .access import LOCAL_CLIENT, ServiceTokens, database_identity, require_least_privilege
from .photos import PhotoChanged, load_photo, photo_context, photo_unchanged
from app.reminiscence.storage import MAX_IMAGE_BYTES
from app.reminiscence.vision import GroqPhotoDescriber, PhotoDescriptionError, prepare_vision_image
from .postgres import Database, PostgresMemoryStore, PostgresHealthStore, PostgresPersonalizationStore, PostgresTraceStore
from .reminders import PostgresReminderStore


ROOT = Path(__file__).resolve().parents[2]
logger = logging.getLogger(__name__)
# Said, shown and stored when a turn stopped before any tool was reached (for example the planner's
# answer was rejected by the provider): nothing was changed, so repeating the sentence is safe.
NOTHING_DONE_REPLY = '不好意思，我剛剛沒有處理好，這次沒有執行任何操作。請再說一次。'
# Exchanges shown to the reply as earlier conversation: general chat, and one photo (as the old album page did).
GENERAL_HISTORY_EXCHANGES = 20
# Reminder tools that write, asked about first when the sentence was not read by the senior (Turn.confirm_reminders).
# cancel_reminder is not here: it already names the reminder and waits for 「確定」.
ASK_FIRST_TOOLS = {'set_reminder': '設定', 'update_reminder': '修改'}
VOICE_CONFIRMATION = 'voice_confirmation'
# The family view of health observations from conversations.
MAX_HEALTH_DAYS = 90
MAX_HEALTH_ENTRIES = 100
# Still pictures of the VoCare 陪伴員 faces, fetched once from Anam and kept on this computer.
ANAM_POSTERS = ROOT / 'data/integration-anam'
PHOTO_HISTORY_EXCHANGES = 6


class Turn(BaseModel):
    senior_id: int = Field(gt=0)
    message: str = Field(min_length=1, max_length=4000)
    request_id: UUID
    # A 回憶時光 photo the senior is looking at; the turn then becomes a photo chat about it.
    photo_id: int | None = Field(default=None, gt=0)
    # A spoken sentence the page sent without the senior reading it first (the call-style voice chat):
    # setting or moving a reminder then only asks, and the page sends the same sentence again after a yes.
    confirm_reminders: StrictBool = False
    # Apple 健康: VoCare's minimal summary, sent only with the senior's consent. Not part of the fingerprint (a
    # retried request may carry a newer summary), never stored with the turn.
    device_health: dict | None = None
    # VoCare's numeric context signals (Apple 健康 part only with the same consent; 生活回報), 2026-12-01.
    # Like device_health: not part of the fingerprint, never stored with the turn.
    context_signals: dict | None = None

    def fingerprint(self):
        # Unchanged for a general turn, so receipts written before photo chat still match.
        text = self.message if self.photo_id is None else f'photo:{self.photo_id}\n{self.message}'
        if self.confirm_reminders:
            text = 'confirm-reminders\n' + text
        return hashlib.sha256(text.encode()).hexdigest()


# The voices the senior can pick in 設定 (app.tts.registry.REPLY_VOICES); None reads with the default one.
ReplyVoice = Literal['zf_xiaoxiao', 'zf_xiaobei', 'zf_xiaoyi', 'zm_yunjian', 'zm_yunxi', 'zm_yunxia', 'zm_yunyang']


class SpeechRequest(BaseModel):
    senior_id: int = Field(gt=0)
    request_id: UUID
    voice: ReplyVoice | None = None


class AnamSession(BaseModel):
    avatar: str = Field(min_length=1, max_length=64, pattern=r'^[A-Za-z0-9_-]+$')


class AnamSpeech(BaseModel):
    senior_id: int = Field(gt=0)
    request_id: UUID
    part: int = Field(default=0, ge=0, le=60)
    voice: ReplyVoice | None = None


class MemoryChange(BaseModel):
    senior_id: int = Field(gt=0)
    memory_id: int | None = Field(default=None, gt=0)
    expected_updated_at: str = ''
    content: str | None = Field(default=None, max_length=2000)
    delete: StrictBool = False
    pause_after_delete: StrictBool = False
    enabled: bool | None = None
    # Memory-driven care (2026-11-30): the person's own choices; never set by the model.
    care_health: StrictBool | None = None
    care_events: StrictBool | None = None
    care_frequency: Literal['normal', 'low'] | None = None
    care_dismissed: StrictBool | None = None   # with memory_id: 「不要再關心這件事」 / resume


class _OnDeviceSpeech:
    """MLX Whisper and Kokoro on this Mac: the fallback when the cloud voices fail (2026-12-01, Gemini TTS 429).

    The providers are built up front, so the shared runtime code uses them whatever the configured mode says.
    The MLX calls are serialized by `serial`; `audio_lock` is the shared code's own lock, which it takes only in
    local mode. One lock for both deadlocked whenever the mode was local (2026-12-01, found by setup-agent.sh)."""
    def __init__(self):
        self.voice_enabled = True
        self.serial = asyncio.Lock()
        self.audio_lock = asyncio.Lock()
        self.recognizer = self.tts = None

    async def transcribe(self, data, media_type):
        from app.reminiscence.runtime import AlbumRuntime
        async with self.serial:
            if self.recognizer is None:
                self.recognizer = AlbumRuntime._build_recognizer('local')
            return await AlbumRuntime.transcribe(self, data, media_type)

    async def speech_wav(self, text, voice=None, speed=None):
        from app.reminiscence.runtime import AlbumRuntime
        async with self.serial:
            if self.tts is None:
                self.tts = AlbumRuntime._build_tts('local')
            return await AlbumRuntime.speech_wav(self, text, speed=speed, voice=voice)


class Speech:
    """Reuse the web runtime's local (MLX) or cloud (Gemini) STT/TTS without a photo database.

    With the cloud voices configured, a failure that is not about the recording itself (quota 429, network, server)
    is answered on this Mac instead, and the cloud is not tried again for CLOUD_PAUSE seconds, so a demo does not stop
    at a quota limit or wait for the same failure on every sentence."""
    CLOUD_PAUSE = 600

    def __init__(self):
        self.voice_enabled = True
        self.audio_lock = asyncio.Lock()
        self.recognizer = self.tts = None
        self.on_device = None
        self.cloud_paused_until = {'stt': 0.0, 'tts': 0.0}
        self.fallbacks = {'stt': 0, 'tts': 0}   # how often the on-device voices answered instead (logged, no content)

    def _cloud(self, kind):
        from app.reminiscence.runtime import speech_provider_mode
        return speech_provider_mode(kind) == 'gemini'

    async def _fallback(self, kind, error, call):
        self.cloud_paused_until[kind] = time.monotonic() + self.CLOUD_PAUSE
        self.fallbacks[kind] += 1
        if error is not None:
            logger.warning('Cloud %s failed (%s); using the on-device voice for %d s', kind.upper(),
                           type(error).__name__, self.CLOUD_PAUSE)
        self.on_device = self.on_device or _OnDeviceSpeech()
        return await call(self.on_device)

    async def transcribe(self, data, media_type):
        from app.reminiscence.runtime import AlbumRuntime
        cloud = self._cloud('stt')
        if cloud and time.monotonic() < self.cloud_paused_until['stt']:
            return await self._fallback('stt', None, lambda local: local.transcribe(data, media_type))
        try:
            return await AlbumRuntime.transcribe(self, data, media_type)
        except ValueError:
            raise  # about the recording (format, length, nothing heard): another recognizer would not help
        except Exception as exc:
            if not cloud:
                raise
            return await self._fallback('stt', exc, lambda local: local.transcribe(data, media_type))

    async def speech_wav(self, text, voice=None, speed=None):
        from app.reminiscence.runtime import AlbumRuntime
        cloud = self._cloud('tts')
        if cloud and time.monotonic() < self.cloud_paused_until['tts']:
            return await self._fallback('tts', None, lambda local: local.speech_wav(text, voice=voice, speed=speed))
        try:
            return await AlbumRuntime.speech_wav(self, text, speed=speed, voice=voice)
        except ValueError:
            raise
        except Exception as exc:
            if not cloud:
                raise
            return await self._fallback('tts', exc, lambda local: local.speech_wav(text, voice=voice, speed=speed))


def rag_index():
    """The 衛教 index and its label (app/rag/corpus.py): VOCARE_RAG_INDEX if set, else the shipped licensed default."""
    from app.rag.corpus import active_index
    return active_index()


class Registry:
    def __init__(self, database, stack_factory=None, speech=None, photo_describer=None):
        self.database = database
        self.stack_factory = stack_factory
        self.stacks, self.locks = {}, {}
        self.speech = speech or Speech()
        self.photo_describer = photo_describer or GroqPhotoDescriber()
        self.jobs = set()
        self.sync_pending = set()
        self.active_turns = set()
        self.tool_calls = {}
        # Per senior: the device health (Apple 健康) summary attached to the turn being answered.
        self.device_health = {}
        # Per senior: the context signals attached to the turn being answered (wellbeing features for LinUCB's shadow).
        self.context_signals = {}
        # (senior, request id) → what a "playback interrupted" report may take back: the care decision and the
        # strategy selection of a recently delivered reply. Kept briefly in memory only (2026-12-01).
        self.recent_turns = {}
        self._models, self._models_lock = None, threading.Lock()

    async def sync_memory(self, senior_id):
        stack = self.stacks.get(senior_id)
        if stack is not None:
            memory = stack.session.memory
            async with memory._pending_lock:
                current = {row['turn_id'] for row in memory.store.pending_turns()}
                memory._pending = [turn for turn in memory._pending if turn.turn_id in current]
            await asyncio.to_thread(memory.refresh_context)
            await asyncio.to_thread(memory._backfill_embeddings)
        self.sync_pending.discard(senior_id)

    async def manage_memory(self, payload):
        async with self.locks.setdefault(payload.senior_id, asyncio.Lock()):
            store = PostgresMemoryStore(self.database, payload.senior_id)
            store.initialize()
            care_fields = (payload.care_health, payload.care_events, payload.care_frequency)
            if payload.care_dismissed is not None or any(value is not None for value in care_fields):
                from app.care.service import MemoryCareService
                care = MemoryCareService(store)
                if payload.enabled is not None or payload.delete or payload.content is not None:
                    raise ValueError('請指定一種記憶操作')
                if payload.care_dismissed is not None:
                    if payload.memory_id is None or any(value is not None for value in care_fields):
                        raise ValueError('請指定要調整關懷的記憶')
                    state = care.set_memory_care(payload.memory_id, dismissed=payload.care_dismissed)
                    return {'committed': True, 'care_status': state.followup_status}
                if payload.memory_id is not None:
                    raise ValueError('關懷設定不需要指定記憶')
                preferences = care.set_preferences(health=payload.care_health, events=payload.care_events,
                                                   frequency=payload.care_frequency)
                return {'committed': True, 'care_preferences': preferences.to_dict()}
            if payload.memory_id is not None and payload.enabled is None:
                store.manage_memory(payload.memory_id, expected_updated_at=payload.expected_updated_at,
                                    content=payload.content, delete=payload.delete, pause_after_delete=payload.pause_after_delete)
            elif payload.enabled is not None and payload.memory_id is None:
                if payload.pause_after_delete:
                    raise ValueError('只有刪除記憶時可以選擇暫停保存。')
                store.set_memory_enabled(payload.enabled)
            else:
                raise ValueError('請指定一種記憶操作')
            self.sync_pending.add(payload.senior_id)
            try:
                await self.sync_memory(payload.senior_id)
            except Exception:
                pass  # committed; subsequent chat must retry synchronization first
            return {'committed': True, 'memory_sync_pending': payload.senior_id in self.sync_pending,
                    'pause_applied': bool(payload.memory_id is not None and payload.delete and payload.pause_after_delete)}

    RECENT_TURN_SECONDS = 600

    def _remember_turn(self, senior_id, request_id, care, selection_id):
        now = time.monotonic()
        for key in [key for key, value in self.recent_turns.items() if now - value['at'] > self.RECENT_TURN_SECONDS]:
            self.recent_turns.pop(key, None)
        self.recent_turns[(senior_id, request_id)] = {'care': care, 'selection_id': selection_id, 'at': now}

    async def playback_interrupted(self, senior_id, request_id):
        """The page stopped reading this reply because the senior started talking (voice barge-in).

        The care question in it is not counted as asked, and the strategy it carried gets no feedback from what the
        senior says next. Only for a reply delivered in the last few minutes; once an answer was recorded nothing
        is taken back."""
        async with self.locks.setdefault(senior_id, asyncio.Lock()):
            entry = self.recent_turns.pop((senior_id, request_id), None)
            if entry is None:
                return {'care_reverted': False, 'feedback_closed': False, 'reason': 'unknown_or_expired'}
            from app.care.service import MemoryCareService
            care, reverted, closed = entry['care'], False, False
            if care is not None:
                reverted = await asyncio.to_thread(
                    MemoryCareService(PostgresMemoryStore(self.database, senior_id)).revert_delivery, care)
            if entry['selection_id'] is not None:
                closed = await asyncio.to_thread(
                    PostgresPersonalizationStore(self.database, senior_id).close_unheard, entry['selection_id'])
            if reverted or closed:
                await asyncio.to_thread(self._mark_trace_interrupted, senior_id, request_id, reverted, closed)
            logger.info('Agent turn %s: playback interrupted (care reverted=%s, feedback closed=%s)',
                        request_id, reverted, closed)
            return {'care_reverted': reverted, 'feedback_closed': closed}

    def _mark_trace_interrupted(self, senior_id, request_id, reverted, closed):
        traces = PostgresTraceStore(self.database, senior_id)
        for trace in traces.list_by_turn(str(request_id)):
            trace.assistant_turn_cancelled = True
            if reverted and isinstance(trace.memory_care.get('decision'), dict):
                trace.memory_care['decision'].update(delivered=False, interrupted_before_heard=True)
            if closed:
                trace.adaptive['interrupted_before_heard'] = True
            traces.update(trace)

    def _evict_idle_stack(self):
        busy = {sid for sid, _ in self.active_turns}
        for sid in list(self.stacks):
            lock = self.locks.get(sid)
            if sid in busy or (lock is not None and lock.locked()):
                continue
            self.stacks.pop(sid, None)
            self.device_health.pop(sid, None)
            self.context_signals.pop(sid, None)
            return True
        return False

    async def stack(self, senior_id):
        if senior_id in self.stacks:
            # Refresh LRU order so active accounts are not evicted first.
            self.stacks[senior_id] = self.stacks.pop(senior_id)
            return self.stacks[senior_id]
        if senior_id not in self.stacks:
            max_stacks = max(1, int(os.environ.get('VOCARE_MAX_CACHED_STACKS', '16')))
            while len(self.stacks) >= max_stacks:
                if not self._evict_idle_stack():
                    raise RuntimeError('Local session capacity reached')
            memory = PostgresMemoryStore(self.database, senior_id)
            if self.stack_factory:
                stack = await self.stack_factory(senior_id, memory)
            else:
                from app.agent.cli import build_text_stack
                from app.health.device import TurnDeviceHealthProvider
                from app.personalization.wellbeing import TurnContextSignals
                self.device_health[senior_id] = TurnDeviceHealthProvider()
                self.context_signals[senior_id] = TurnContextSignals()
                stack = await build_text_stack(self._arguments(), device_health=self.device_health[senior_id],
                    context_signals=self.context_signals[senior_id],
                    retrieval_models=self.retrieval_models(),
                    memory_store=memory,
                    reminder_store=PostgresReminderStore(self.database, senior_id),
                    health_store=PostgresHealthStore(self.database, senior_id),
                    personalization_store=PostgresPersonalizationStore(self.database, senior_id),
                    trace_store=PostgresTraceStore(self.database, senior_id))
            stack.session.history.turns[:] = self.history(senior_id)
            self._count_tool_calls(senior_id, stack)
            self.stacks[senior_id] = stack
        return self.stacks[senior_id]

    def _arguments(self):
        from app.agent.cli import build_parser
        return build_parser().parse_args([
            '--rag-index', str(rag_index()[0]),  # v8-limited unless VOCARE_RAG_INDEX names another; never v7.1 by default
            '--data-dir', str(ROOT / 'data/integration-unused'),
        ])

    def rag_status(self):
        """The 衛教 index the sessions have actually opened, read from the files, next to the configured one."""
        from app.rag.corpus import DEFAULT_CORPUS, active_index, index_identity
        configured_path, configured_label = active_index()
        opened, sessions = set(), 0
        for stack in list(self.stacks.values()):
            store = getattr(getattr(getattr(getattr(stack, 'session', None), 'executor', None), 'rag_retriever', None), 'store', None)
            if getattr(store, 'path', None) is not None:
                opened.add(Path(store.path))
                sessions += 1
        loaded = [index_identity(path) for path in sorted(opened)]
        configured = index_identity(configured_path)
        from app.rag.evidence import generation_setting
        return {
            'default_corpus': DEFAULT_CORPUS,
            # How health answers are written: the production pipeline, or a v8.2 configuration (VOCARE_RAG_GENERATION).
            'generation': generation_setting() or 'production (GroundingCheck)',
            'configured': dict(configured, label=configured_label),
            'loaded': loaded,
            'sessions_with_index': sessions,
            'loaded_matches_configured': all(item.get('sha256') == configured.get('sha256') for item in loaded) if loaded else None,
            'note': '尚未有對話建立工作階段，索引會在第一次對話時開啟' if not loaded else '已載入的索引由工作階段實際開啟的檔案計算',
        }

    def retrieval_models(self):
        """One embedder and reranker for every account (each session used to load its own copy)."""
        with self._models_lock:
            if self._models is None:
                from app.agent.cli import build_retrieval_models
                self._models = build_retrieval_models(self._arguments())
            return self._models

    def warm_up(self):
        """Load the weights from start-up (about 14 s): the first health question waited 17 s for them (2026-11-17)."""
        try:
            from app.rag.corpus import DEFAULT_CORPUS, active_index, index_identity
            identity = index_identity(active_index()[0])
            logger.info('RAG index configured: %s sha256=%s chunks=%s', identity.get('corpus_version'),
                        str(identity.get('sha256'))[:16], identity.get('chunks'))
            if not identity.get('licensed'):
                logger.warning('RAG index %s is not openly licensed and must not be redistributed (docs/HEALTH_CORPUS_LICENSE.md)',
                               identity.get('corpus_version'))
            elif identity.get('corpus_version') != DEFAULT_CORPUS:
                logger.warning('RAG index in use: %s, not the default %s', identity.get('corpus_version'), DEFAULT_CORPUS)
        except Exception:
            logger.warning('Could not read the configured RAG index', exc_info=True)
        try:
            for model in self.retrieval_models():
                if model is not None:
                    model.load()
        except Exception:
            logger.warning('Retrieval models were not loaded ahead of use; the first search will load them', exc_info=True)

    def history(self, senior_id, photo_id=None):
        """Earlier delivered exchanges of general chat, or of one photo: the two are never mixed."""
        scope, limit = (('photo_id IS NULL', GENERAL_HISTORY_EXCHANGES) if photo_id is None
                        else ('photo_id=%s', PHOTO_HISTORY_EXCHANGES))
        with self.database.transaction(senior_id) as connection:
            rows = connection.raw.execute(
                "SELECT message,result FROM chat_turns WHERE state='completed' "
                "AND result->>'status' NOT IN ('blocked_by_safety','failed','needs_confirmation') AND " + scope +
                " ORDER BY created_at DESC,request_id DESC LIMIT %s",
                ((photo_id, limit) if photo_id is not None else (limit,))).fetchall()
        return [item for row in reversed(rows) for item in (
            {'role': 'user', 'content': row['message']},
            {'role': 'assistant', 'content': row['result']['reply']})]

    def _count_tool_calls(self, senior_id, stack):
        """Count the calls that reach a tool, to tell "nothing was done" from "cannot tell"."""
        executor = getattr(stack.session, 'executor', None)
        tools = getattr(executor, 'tools', None)
        if not isinstance(tools, dict):
            return  # unknown tools: a failed turn stays uncertain

        def counted(handler):
            def call(text):
                self.tool_calls[senior_id] += 1
                return handler(text)
            return call
        self.tool_calls[senior_id] = 0
        executor.tools = {name: counted(handler) for name, handler in tools.items()}

    @staticmethod
    def _ask_before_reminder_changes(stack, message):
        """For this turn only, setting or moving a reminder returns a question instead of writing.

        Nothing is stored: the page shows the sentence it heard and, after a yes, sends it again as an ordinary
        turn, which runs the same planner and tool as a typed sentence. Returns the undo, or None.
        """
        from app.tools.schemas import ToolResult
        executor = getattr(stack.session, 'executor', None)
        tools = getattr(executor, 'tools', None)
        if not isinstance(tools, dict):
            return None
        heard = ' '.join(message.split()).rstrip('。．.！!？?，,、 ')  # the question closes the quote itself

        def ask(name, verb):
            def handler(_text):
                question = f'要幫您{verb}這個提醒嗎？我聽到的是：「{heard}」。對的話請說「好」，不對請說「不要」。'
                return ToolResult(tool=name, success=False, error='confirmation_required', message=question, final=True,
                                  data={'operation': name, 'reason': VOICE_CONFIRMATION})
            return handler

        original = dict(tools)
        executor.tools = {**tools, **{name: ask(name, verb) for name, verb in ASK_FIRST_TOOLS.items() if name in tools}}
        return lambda: setattr(executor, 'tools', original)

    def receipt(self, senior_id, request_id):
        with self.database.transaction(senior_id) as connection:
            row = connection.raw.execute('SELECT state,result FROM chat_turns WHERE request_id=%s', (str(request_id),)).fetchone()
            if row is None:
                return {'state': 'missing', 'request_id': str(request_id)}
            if row['state'] == 'processing' and (senior_id, str(request_id)) not in self.active_turns:
                # A service restart cannot establish whether a tool committed.
                # Expose that uncertainty instead of claiming it is still running.
                row['state'] = 'uncertain'
            return {'state': row['state'], 'request_id': str(request_id), 'result': row['result']}

    async def respond(self, payload):
        senior_id, identifier = payload.senior_id, str(payload.request_id)
        lock = self.locks.setdefault(senior_id, asyncio.Lock())
        async with lock:
            fingerprint = payload.fingerprint()
            with self.database.transaction(senior_id) as connection:
                row = connection.raw.execute('SELECT fingerprint,state,result FROM chat_turns WHERE request_id=%s', (identifier,)).fetchone()
                if row:
                    if row['fingerprint'] != fingerprint:
                        raise HTTPException(409, '這個請求識別碼已用於其他訊息')
                    if row['state'] == 'completed':
                        return row['result']
                    raise HTTPException(409, '這次操作結果尚未確認，請查詢原請求，不要重送')
                context = None
                if payload.photo_id is not None:
                    photo = load_photo(connection.raw, senior_id, payload.photo_id)
                    if photo is None:
                        raise HTTPException(404, '找不到這張照片')
                    context = photo_context(photo)
                connection.raw.execute('INSERT INTO chat_turns (request_id,fingerprint,message,state,photo_id) VALUES (%s,%s,%s,%s,%s)',
                                       (identifier, fingerprint, payload.message, 'processing', payload.photo_id))
            self.active_turns.add((senior_id, identifier))
            stack = tools_before = restore_tools = None
            try:
                stack = await self.stack(senior_id)
                tools_before = self.tool_calls.get(senior_id)
                if payload.confirm_reminders:
                    restore_tools = self._ask_before_reminder_changes(stack, payload.message)
                if senior_id in self.sync_pending:
                    await self.sync_memory(senior_id)
                reminders = PostgresReminderStore(self.database, senior_id)
                retired = stack.session.memory.store.retired_reminder_ids()
                for reminder in reminders.resolved_reminders():
                    if reminder.id not in retired:
                        stack.session.memory.store.retire_reminder(reminder.id)
                        self.sync_pending.add(senior_id)
                if senior_id in self.sync_pending:
                    await self.sync_memory(senior_id)
                stack.session.history.turns[:] = self.history(senior_id, payload.photo_id)
                if senior_id in self.device_health:
                    self.device_health[senior_id].set_turn(payload.device_health)
                if senior_id in self.context_signals:
                    self.context_signals[senior_id].set_turn(payload.context_signals)

                def deliver(result):
                    from app.agent.executor import reminder_memory_link
                    selection = getattr(result, 'personalization_selection', None)
                    self._remember_turn(senior_id, identifier, getattr(result, 'care_decision', None),
                                        selection.selection_id if selection is not None else None)
                    asked = getattr(result, 'tool_result', None)
                    status = ('needs_confirmation' if asked is not None and asked.data.get('reason') == VOICE_CONFIRMATION
                              else result.status)
                    answer = {
                        'request_id': identifier, 'reply': result.text,
                        'spoken_text': result.spoken_text, 'status': status, 'route': result.route,
                        'sources': [{'number': i, 'title': source.chunk.title,
                                     'url': source.chunk.source_url, 'source_id': source.chunk.source_id}
                                    for i, source in enumerate(result.sources, 1)],
                    }
                    # Persist a recoverable receipt and extraction outbox before
                    # acknowledging delivery; a lost HTTP response never replays tools.
                    with self.database.transaction(senior_id) as connection:
                        if (context is not None and result.status == 'completed' and result.route == 'chat'
                                and not photo_unchanged(connection.raw, senior_id, context)):
                            # The reply was written for the old title/description (or a deleted photo).
                            # A reminder confirmation is still delivered: its tool already committed.
                            raise PhotoChanged()
                        connection.raw.execute("UPDATE chat_turns SET state='completed',result=%s WHERE request_id=%s",
                                               (Jsonb(answer), identifier))
                        if result.status == 'completed':
                            stack.session.memory.store.enqueue_turn(payload.message, result.text,
                                turn_id=identifier, connection=connection, **reminder_memory_link(result),
                                **({'photo_id': context.photo_id} if context is not None else {}))

                await stack.session.respond(payload.message, deliver=deliver, memory_turn_id=identifier,
                                            **({'photo_context': context} if context is not None else {}))
            except BaseException as error:
                # No tool was reached (no session yet, or its count is unchanged): the turn is closed with a fixed
                # reply instead of 「結果尚未確認」, which sent the person to check a reminder list for a
                # question that never ran (2026-11-17, planner answer rejected four times).
                nothing_done = isinstance(error, Exception) and (stack is None or (
                    tools_before is not None and self.tool_calls.get(senior_id) == tools_before))
                if isinstance(error, PhotoChanged):
                    logger.info('Agent turn %s: photo %s changed during the reply; not saved', identifier, payload.photo_id)
                else:
                    logger.error('Agent turn %s failed (%s)', identifier,
                                 'no tool reached' if nothing_done else 'outcome uncertain', exc_info=error)
                with self.database.transaction(senior_id) as connection:
                    if nothing_done:
                        reply = getattr(error, 'reply', NOTHING_DONE_REPLY)
                        connection.raw.execute(
                            "UPDATE chat_turns SET state='completed',result=%s WHERE request_id=%s AND state='processing'",
                            (Jsonb({'request_id': identifier, 'reply': reply, 'spoken_text': reply,
                                    'status': 'failed', 'route': None, 'sources': []}), identifier))
                    else:
                        connection.raw.execute("UPDATE chat_turns SET state='uncertain' WHERE request_id=%s AND state='processing'", (identifier,))
                # The delivery callback may already have committed a valid reply.
                receipt = self.receipt(senior_id, identifier)
                if receipt['state'] == 'completed':
                    return receipt['result']
                raise
            finally:
                if restore_tools is not None:
                    restore_tools()
                if senior_id in self.device_health:
                    self.device_health[senior_id].set_turn(None)
                if senior_id in self.context_signals:
                    self.context_signals[senior_id].set_turn(None)  # never reused for another turn or senior
                self.active_turns.discard((senior_id, identifier))
            return self.receipt(senior_id, identifier)['result']

    async def close(self):
        if self.jobs:
            await asyncio.gather(*self.jobs, return_exceptions=True)
        for stack in self.stacks.values():
            try:
                await stack.session.memory.shutdown()
            finally:
                await stack.groq.close()


def create_app(registry=None, token=None):
    secret = token or os.getenv('VOCARE_AGENT_TOKEN', '')
    if len(secret) < 32:
        raise RuntimeError('VOCARE_AGENT_TOKEN must contain at least 32 characters')
    registry = registry or Registry(Database(os.environ['DATABASE_URL']))
    # Remote Agent mode (2026-12-01): named service tokens per backend and a same-database check (access.py).
    tokens = ServiceTokens(secret, os.getenv('VOCARE_AGENT_TOKENS_FILE', ''))
    dsn = getattr(registry.database, 'dsn', None)
    if tokens.shared and dsn:
        require_least_privilege(dsn)
    identity = {}
    from app.rag.corpus import DEFAULT_CORPUS, is_licensed
    corpus = rag_index()[1]
    if not is_licensed(corpus):
        logger.warning('RAG corpus in use: %s, which is not openly licensed and must not be redistributed (docs/HEALTH_CORPUS_LICENSE.md)', corpus)
    elif corpus != DEFAULT_CORPUS:
        logger.warning('RAG corpus in use: %s, not the default %s (see docs/HEALTH_RAG.md)', corpus, DEFAULT_CORPUS)

    def our_database():
        if 'value' not in identity:
            identity['value'] = database_identity(dsn) if dsn else None
        return identity['value']

    def authenticate(request: Request, authorization: str = Header(default=''),
                     x_vocare_database: str = Header(default='')):
        client = tokens.client(authorization)
        if client is None:
            raise HTTPException(401, 'Unauthorized')
        request.state.client = client
        ours = our_database()
        if x_vocare_database:
            if ours and not hmac.compare_digest(x_vocare_database, ours):
                raise HTTPException(412, 'database_mismatch')
            if not ours and client != LOCAL_CLIENT:
                raise HTTPException(412, 'database_identity_unavailable')
        elif client != LOCAL_CLIENT:
            raise HTTPException(412, 'database_identity_required')

    @asynccontextmanager
    async def lifespan(app):
        if registry.stack_factory is None:
            threading.Thread(target=registry.warm_up, name='agent-model-warm-up', daemon=True).start()
        yield
        await registry.close()

    app = FastAPI(title='VoCare local Agent', lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(authenticate)])
    app.state.registry = registry

    @app.get('/health')
    def health(request: Request):
        # The database identity lets a backend confirm it uses the same database (no name or address in it).
        # rag: the index each open session actually loaded (version, SHA-256, counts), not only the configured one.
        return {'status': 'ok', 'storage': 'postgresql', 'database': our_database(), 'client': request.state.client,
                'rag_corpus': rag_index()[1], 'rag': registry.rag_status()}

    @app.post('/respond')
    async def respond(payload: Turn):
        task = asyncio.create_task(registry.respond(payload))
        registry.jobs.add(task)
        task.add_done_callback(registry.jobs.discard)
        try:
            return await asyncio.shield(task)
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, 'Agent 暫時無法完成，請查詢本次結果後再操作') from None

    @app.get('/receipts/{request_id}')
    def receipt(request_id: UUID, senior_id: int):
        if senior_id < 1:
            raise HTTPException(422, 'Invalid senior')
        return registry.receipt(senior_id, request_id)

    @app.post('/transcribe')
    async def transcribe(request: Request):
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > 8 * 1024 * 1024:
                raise HTTPException(413, '錄音超過 8 MB')
        try:
            return {'text': await registry.speech.transcribe(bytes(data), request.headers.get('content-type', ''))}
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        except Exception as exc:
            logger.warning('Speech transcription failed: %s', type(exc).__name__)
            raise HTTPException(503, '語音辨識暫時無法使用') from None

    @app.post('/photo-description')
    async def photo_description(request: Request):
        """An opt-in caption draft for one stored album photo; nothing is saved here.

        The web backend sends the photo only after the person ticked consent. The draft goes back to them to
        read and edit; only a saved draft becomes PhotoContext.visual_description.
        """
        data = bytearray()
        async for chunk in request.stream():
            data.extend(chunk)
            if len(data) > MAX_IMAGE_BYTES:
                raise HTTPException(413, '照片超過 8 MB')
        try:
            image = await asyncio.to_thread(prepare_vision_image, bytes(data))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None
        try:
            return {'description': await registry.photo_describer.describe(image)}
        except PhotoDescriptionError as exc:
            # 422: the model answered but could not describe it reliably; 503: it could not be reached.
            raise HTTPException(422 if str(exc).startswith('這張照片暫時無法可靠描述') else 503, str(exc)) from None

    @app.post('/speech')
    async def speech(payload: SpeechRequest):
        receipt = registry.receipt(payload.senior_id, payload.request_id)
        if receipt['state'] != 'completed':
            raise HTTPException(409, '回覆尚未完成')
        try:
            data = await registry.speech.speech_wav(receipt['result']['spoken_text'], voice=payload.voice)
            return Response(data, media_type='audio/wav', headers={'Cache-Control': 'no-store'})
        except Exception as exc:
            logger.warning('Speech synthesis failed: %s', type(exc).__name__)
            raise HTTPException(503, '朗讀暫時無法使用，仍可閱讀文字回覆') from None

    @app.get('/health-observations')
    def health_observations(senior_id: int, days: int = 30):
        """What the senior's conversations recorded about body and mood, for an authorized family view.

        Only the organised wording, its category, state and time: never the senior's own words (source_text).
        Deleting the memory it came from deletes it too.
        """
        from .conversation_health import conversation_health_summary
        if senior_id < 1 or not 1 <= days <= MAX_HEALTH_DAYS:
            raise HTTPException(422, 'Invalid request')
        now = datetime.now(timezone.utc)
        rows = PostgresHealthStore(registry.database, senior_id).list_recent(days=days, now=now)
        with registry.database.transaction(senior_id) as connection:
            active = {row['id'] for row in connection.execute("SELECT id FROM memories WHERE status='active'").fetchall()}
        # An appointment whose memory expired or was replaced (the reminder was moved or cancelled) is no longer
        # planned: 「明天下午三點去看牙醫（已安排）」 was still listed after the reminder was cancelled (2026-11-17).
        return conversation_health_summary(rows, days=days, active_memory_ids=active,
                                           now=now, entry_limit=MAX_HEALTH_ENTRIES)

    # VoCare 陪伴員 (Anam): a realistic face that mouths VoCare's own Kokoro speech; chosen on the home screen.
    # Anam renders the face only. It gets the reply's speech (16 kHz PCM16), never text, photos or recordings.
    posters_warmed = threading.Event()

    @app.get('/anam')
    def anam_info():
        from app.reminiscence import anam
        ready = bool(anam.api_key())
        if ready and not posters_warmed.is_set():
            posters_warmed.set()  # once: the home screen can show a face before any session
            threading.Thread(target=anam.warm_posters, args=(ANAM_POSTERS,), name='anam-posters', daemon=True).start()
        stock = [{'key': key, 'label': label} for key, (_, label) in anam.AVATARS.items()]
        own = anam.custom_avatars() if ready else []
        # A face the account made for VoCare (10-23, from an AI-generated photo) comes first when there is one;
        # the smiling pose without the wave when the account has it (2026-11-30).
        keys = [item['key'] for item in own]
        default = anam.PREFERRED_CUSTOM if anam.PREFERRED_CUSTOM in keys else keys[0] if keys else anam.DEFAULT_AVATAR
        return {'configured': ready, 'avatars': own + stock, 'default': default}

    @app.post('/anam/session')
    def anam_session(payload: AnamSession):
        from app.reminiscence import anam
        try:
            return {'session_token': anam.session_token(payload.avatar)}
        except (anam.AnamError, KeyError, ValueError):
            raise HTTPException(503, '陪伴員暫時連不上，先用這台電腦朗讀') from None

    @app.get('/anam/poster/{key}')
    def anam_poster(key: str):
        from app.reminiscence import anam
        if key not in anam.AVATARS and not anam.CUSTOM_ID.fullmatch(key):
            raise HTTPException(404, 'Unknown face')
        try:
            data, kind = anam.poster(key, ANAM_POSTERS)
        except (anam.AnamError, OSError):
            raise HTTPException(503, '暫時讀不到陪伴員的照片') from None
        return Response(data, media_type=kind, headers={'Cache-Control': 'private, max-age=86400'})

    @app.post('/anam/speech')
    async def anam_speech(payload: AnamSpeech):
        """One sentence of a delivered reply as Anam's audio; made from the stored reply, never from page text."""
        import base64
        from app.reminiscence import anam
        from app.reminiscence.captions import reply_parts
        receipt = registry.receipt(payload.senior_id, payload.request_id)
        if receipt['state'] != 'completed':
            raise HTTPException(409, '回覆尚未完成')
        parts = reply_parts(receipt['result']['spoken_text'] or receipt['result']['reply'])
        if not parts or payload.part >= len(parts):
            raise HTTPException(404, 'No such sentence')
        try:
            pcm = anam.pcm16k(await registry.speech.speech_wav(parts[payload.part], voice=payload.voice))
        except Exception as exc:
            logger.warning('Anam speech synthesis failed: %s', type(exc).__name__)
            raise HTTPException(503, '朗讀暫時無法使用，仍可閱讀文字回覆') from None
        return {'audio': base64.b64encode(pcm).decode('ascii'), 'seconds': round(len(pcm) / (2 * anam.RATE), 2),
                'part': payload.part, 'parts': len(parts), 'text': parts[payload.part]}

    @app.get('/memories')
    def memories(senior_id: int, offset: int = 0):
        store = PostgresMemoryStore(registry.database, senior_id)
        store.initialize()
        return store.management_page(offset=offset)

    @app.post('/turns/{request_id}/interrupted')
    async def turn_interrupted(request_id: UUID, senior_id: int):
        """Voice barge-in: the page stopped reading this reply before it ended (2026-12-01)."""
        return await registry.playback_interrupted(senior_id, str(request_id))

    @app.get('/adaptive')
    def adaptive(senior_id: int, limit: int = 20):
        """AI 自適應決策分析: this senior's own recorded decisions (owner-only at the web backend); read only."""
        from app.personalization.insights import adaptive_insights
        if not 1 <= limit <= 50:
            raise HTTPException(422, 'limit must be 1-50')
        store = PostgresMemoryStore(registry.database, senior_id)
        store.initialize()
        return adaptive_insights(memory_store=store,
                                 personalization_store=PostgresPersonalizationStore(registry.database, senior_id),
                                 trace_store=PostgresTraceStore(registry.database, senior_id), limit=limit)

    @app.patch('/memories')
    async def change_memory(payload: MemoryChange):
        try:
            return await registry.manage_memory(payload)
        except KeyError:
            raise HTTPException(404, '找不到這筆記憶') from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None

    return app
