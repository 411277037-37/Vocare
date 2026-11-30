"""Fast-path companion: FunASR commit, Groq stream, Kokoro, background Whisper."""

from __future__ import annotations

import asyncio
import inspect
import re
import time
from pathlib import Path

import numpy as np

from app.audio.recorder import TARGET_SAMPLE_RATE
from app.llm.provider import ConversationHistory, LLMChunk, StreamingLLMProvider
from app.memory.runtime import ConversationMemoryRuntime
from app.tts.kokoro_provider import KokoroProvider
from app.tts.kokoro_streaming import KokoroSentenceStream

from .hybrid_listener import HybridMicrophoneListener
from .schemas import RealtimeTurnLatency, RealtimeTurnResult
from .streaming import StreamingConversation


DEFAULT_VERIFICATION_GRACE_MS = 600.0
DEFAULT_PLAYBACK_COOLDOWN_MS = 750.0


def _normalise_transcript(text: str) -> str:
    return re.sub(r"[\s，,。.!！?？、]", "", text).casefold()


class RealtimeConversationPipeline:
    def __init__(
        self,
        *,
        listener: HybridMicrophoneListener,
        llm: StreamingLLMProvider,
        tts: KokoroProvider,
        history: ConversationHistory,
        output_dir: Path = Path("outputs/realtime"),
        verification_grace_ms: float = DEFAULT_VERIFICATION_GRACE_MS,
        playback_cooldown_ms: float = DEFAULT_PLAYBACK_COOLDOWN_MS,
        memory: ConversationMemoryRuntime | None = None,
    ) -> None:
        if verification_grace_ms < 0:
            raise ValueError("verification_grace_ms cannot be negative")
        if playback_cooldown_ms < 0:
            raise ValueError("playback_cooldown_ms cannot be negative")
        self.listener = listener
        self.llm = llm
        self.tts = tts
        self.history = history
        self.output_dir = Path(output_dir)
        self.verification_grace_ms = verification_grace_ms
        self.playback_cooldown_ms = playback_cooldown_ms
        self.memory = memory
        self.turns: list[RealtimeTurnResult] = []

    async def preload(self) -> dict[str, float]:
        timings = await self.listener.load()

        started = time.perf_counter()
        silence = np.zeros(TARGET_SAMPLE_RATE, dtype=np.float32)
        await self.listener.recognizer.final_provider.transcribe_samples(
            silence, sample_rate=TARGET_SAMPLE_RATE
        )
        timings["whisper_warmup_ms"] = (time.perf_counter() - started) * 1000

        started = time.perf_counter()
        await self.tts.preload()
        timings["tts_load_ms"] = (time.perf_counter() - started) * 1000

        self.output_dir.mkdir(parents=True, exist_ok=True)
        previous_output = self.tts.output_path
        try:
            started = time.perf_counter()
            self.tts.output_path = self.output_dir / "_warmup.wav"
            await self.tts.synthesize("你好。")
            timings["tts_warmup_ms"] = (time.perf_counter() - started) * 1000
        finally:
            self.tts.output_path = previous_output
        return timings

    async def run_turn(
        self,
        stop_event: asyncio.Event,
        *,
        on_partial=None,
        on_speech_start=None,
        on_fast_commit=None,
        on_reply_chunk=None,
        on_verification=None,
        on_late_verification=None,
    ) -> RealtimeTurnResult | None:
        utterance = await self.listener.listen(
            stop_event,
            on_partial=on_partial,
            on_speech_start=on_speech_start,
        )
        if utterance is None:
            return None

        # The input stream otherwise keeps buffering the assistant's playback,
        # which VAD would treat as the user's next utterance. start() creates a
        # fresh recorder buffer on the next turn.
        self.listener.stop()

        verification_task: asyncio.Task | None = None
        speech_stream: KokoroSentenceStream | None = None
        user_text = utterance.fast_text.strip()
        verification = None
        try:
            if user_text:
                verification_task = asyncio.create_task(
                    self.listener.recognizer.verify(
                        utterance.samples.copy(),
                        partial_text=user_text,
                        sample_rate=utterance.sample_rate,
                    ),
                    name=f"whisper-verify-{len(self.turns) + 1}",
                )
            else:
                # A blank fast path is not useful to the LLM. This exceptional
                # case waits for Whisper instead of inventing user text.
                verification = await self.listener.recognizer.verify(
                    utterance.samples.copy(),
                    partial_text="",
                    sample_rate=utterance.sample_rate,
                )
                user_text = verification.text.strip()
                if not user_text:
                    return None

            if on_fast_commit:
                on_fast_commit(user_text)

            first_token_at: float | None = None
            if self.memory is not None:
                await asyncio.to_thread(self.memory.refresh_context)
            conversation = StreamingConversation(
                llm=self.llm,
                history=self.history,
            )
            history_length_before_fast_path = len(self.history)
            self.output_dir.mkdir(parents=True, exist_ok=True)
            output_path = self.output_dir / f"turn_{len(self.turns) + 1:02d}.wav"

            def start_attempt(
                text: str, *, trusted: bool
            ) -> tuple[asyncio.Task, KokoroSentenceStream]:
                stream = KokoroSentenceStream(
                    self.tts,
                    output_path,
                    trusted=trusted,
                )

                async def emit_chunk(chunk: LLMChunk) -> None:
                    nonlocal first_token_at
                    if first_token_at is None:
                        first_token_at = time.perf_counter()
                    stream.feed_text(chunk.text)
                    if on_reply_chunk:
                        pending = on_reply_chunk(chunk)
                        if inspect.isawaitable(pending):
                            await pending

                task = asyncio.create_task(
                    conversation.respond(text, on_chunk=emit_chunk),
                    name=f"groq-fast-path-{len(self.turns) + 1}",
                )
                return task, stream

            def roll_back_fast_path() -> None:
                if len(self.history) >= history_length_before_fast_path + 2:
                    self.history.drop_last_exchange()
                elif len(self.history) == history_length_before_fast_path + 1:
                    self.history.drop_last_user()

            llm_started = time.perf_counter()
            llm_task, speech_stream = start_attempt(
                user_text,
                trusted=verification_task is None,
            )

            verified_text = None
            verification_changed = False
            verification_applied = False
            verification_late = False
            verification_error = None
            if verification_task is None:
                reply = await llm_task
            else:
                try:
                    verification = await asyncio.wait_for(
                        asyncio.shield(verification_task),
                        timeout=self.verification_grace_ms / 1000,
                    )
                    verified_text = verification.text.strip() or user_text
                    verification_changed = _normalise_transcript(
                        verified_text
                    ) != _normalise_transcript(user_text)
                except TimeoutError:
                    # Do not let a slow final transcription defeat the fast
                    # path. Once trusted, its audio is never interrupted by a
                    # correction that arrives after this deadline.
                    verification_late = True
                except Exception as exc:
                    verification_error = str(exc)

                if verification_changed:
                    verification_applied = True
                    llm_task.cancel()
                    await asyncio.gather(llm_task, return_exceptions=True)
                    await speech_stream.abort()
                    # Cancellation normally removes its dangling user turn.
                    # Cover the race where the first answer committed just
                    # before cancel() arrived.
                    roll_back_fast_path()
                    if on_verification:
                        on_verification(verification, True, verification_error)
                    llm_task, speech_stream = start_attempt(
                        verified_text, trusted=True
                    )
                else:
                    speech_stream.trust()
                reply = await llm_task

            llm_total_ms = (time.perf_counter() - llm_started) * 1000
            speech_task = asyncio.create_task(
                speech_stream.finish(), name=f"kokoro-playback-{len(self.turns) + 1}"
            )
            if verification_late and verification_task is not None:
                try:
                    verification = await verification_task
                    verified_text = verification.text.strip() or user_text
                    verification_changed = _normalise_transcript(
                        verified_text
                    ) != _normalise_transcript(user_text)
                except Exception as exc:
                    verification_error = str(exc)
                if on_late_verification:
                    on_late_verification(
                        verification, verification_changed, verification_error
                    )
            speech = await speech_task
            first_audio_at = speech.first_audio_at
            tts_ms = speech.generation_ms

            if self.playback_cooldown_ms > 0 and not stop_event.is_set():
                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=self.playback_cooldown_ms / 1000,
                    )
                except TimeoutError:
                    pass

            if on_verification and not verification_changed and not verification_late:
                on_verification(
                    verification, verification_changed, verification_error
                )

            latency = RealtimeTurnLatency(
                fast_stt_ms=utterance.fast_commit_ms,
                llm_first_token_ms=reply.time_to_first_token_ms,
                llm_total_ms=llm_total_ms,
                tts_ms=tts_ms,
                tts_first_audio_ms=speech.time_to_first_audio_ms,
                speech_end_to_first_token_ms=(
                    (first_token_at - utterance.speech_end_at) * 1000
                    if first_token_at is not None
                    else None
                ),
                speech_end_to_first_audio_ms=(
                    first_audio_at - utterance.speech_end_at
                )
                * 1000,
            )
            result = RealtimeTurnResult(
                index=len(self.turns) + 1,
                fast_text=user_text,
                assistant_text=reply.text,
                latency=latency,
                audio_path=speech.audio_path,
                audio_duration_ms=speech.audio_duration_ms,
                verified_text=verified_text,
                verification_changed=verification_changed,
                verification_applied=verification_applied,
                verification_late=verification_late,
                verification_error=verification_error,
                verification=verification,
                tts_sentence_count=speech.sentence_count,
                playback_underrun_count=speech.underrun_count,
                playback_underrun_ms=speech.underrun_ms,
            )
            if self.memory is not None:
                await self.memory.add_turn(
                    (verified_text or user_text).strip(),
                    reply.text,
                )
            self.turns.append(result)
            return result
        finally:
            if speech_stream is not None:
                await speech_stream.abort()
            if verification_task is not None and not verification_task.done():
                await asyncio.gather(verification_task, return_exceptions=True)

    async def close(self) -> None:
        if self.memory is not None:
            await self.memory.shutdown()
        await self.listener.close()
        close = getattr(self.llm, "close", None)
        if close:
            pending = close()
            if inspect.isawaitable(pending):
                await pending
        self.tts.close()
