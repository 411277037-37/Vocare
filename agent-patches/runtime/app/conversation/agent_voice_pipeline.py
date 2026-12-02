"""Full voice loop backed by the production Safety/Router/Agent stack."""

from __future__ import annotations

import asyncio
import dataclasses
import inspect
import logging
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from app.agent.executor import AgentExecutor, reminder_memory_link
from app.agent.service import build_agent_plan
from app.audio.recorder import TARGET_SAMPLE_RATE
from app.decision_trace import DecisionTraceRecorder
from app.llm.provider import ConversationHistory
from app.memory.runtime import ConversationMemoryRuntime
from app.rag.context import build_spoken_text
from app.stt.realtime_cli import collapse_repeated_text
from app.tts.kokoro_provider import KokoroProvider
from app.tts.kokoro_streaming import KokoroSentenceStream

from .echo_gate import EchoAwareGate
from .hybrid_listener import HybridMicrophoneListener
from .schemas import AgentVoiceTurnLatency, AgentVoiceTurnResult
from .turn_cancellation import (
    COMPLETED,
    PLAYING,
    PROCESSING,
    REASON_BARGE_IN,
    REASON_ERROR,
    REASON_SHUTDOWN,
    STREAMING_LLM,
    SYNTHESIZING,
    VoiceTurnCancellation,
)


logger = logging.getLogger(__name__)

DEFAULT_PLAYBACK_COOLDOWN_MS = 750.0
DEFAULT_BARGE_IN_CONFIRM_MS = 180.0
# How often a gated candidate is re-judged while the speech continues.
ECHO_GATE_RECHECK_S = 0.05
# The level of a window shorter than a few VAD frames is too noisy to judge.
ECHO_GATE_MIN_WINDOW_MS = 120.0
AgentPlanner = Callable[[str], dict[str, Any]]
# Audio kept ahead of the estimated onset when trimming echo off an
# interruption, so the first syllable is never clipped.
ECHO_TRIM_GUARD_S = 0.3


def _log_rewarm_failure(task: asyncio.Task) -> None:
    # A failed re-warm only costs latency; the real render reports real errors.
    if not task.cancelled() and task.exception() is not None:
        logger.warning("TTS re-warm failed: %s", task.exception())


def _trim_echo_lead(utterance, echo_lead_s: float):
    """Drop the echo that preceded the person inside one VAD segment.

    When the segment started on the assistant's own residue and the person
    joined it later, that residue sits at the front of the captured audio and
    Final STT transcribes it together with the interruption ("我到这里啊"
    instead of "等等，我想先問別的事情").
    """
    if utterance is None:
        return None
    drop_s = echo_lead_s - ECHO_TRIM_GUARD_S
    if drop_s <= 0:
        return utterance
    drop = int(drop_s * utterance.sample_rate)
    if drop >= utterance.samples.size:
        return utterance
    return dataclasses.replace(utterance, samples=utterance.samples[drop:].copy())


class AgentVoicePipeline:
    """Listen, verify, execute the complete Agent, then synthesize and play."""

    def __init__(
        self,
        *,
        listener: HybridMicrophoneListener,
        executor: AgentExecutor,
        tts: KokoroProvider,
        history: ConversationHistory,
        memory: ConversationMemoryRuntime | None = None,
        planner: AgentPlanner = build_agent_plan,
        output_dir: Path = Path("outputs/agent_voice"),
        playback_cooldown_ms: float = DEFAULT_PLAYBACK_COOLDOWN_MS,
        barge_in_enabled: bool = False,
        barge_in_confirm_ms: float = DEFAULT_BARGE_IN_CONFIRM_MS,
        player_factory: Any | None = None,
        stream_agent_response: bool = False,
        on_turn_event: Callable[[str], None] | None = None,
        on_turn_start: Callable[[VoiceTurnCancellation], None] | None = None,
        echo_gate: EchoAwareGate | None = None,
        trace_recorder: DecisionTraceRecorder | None = None,
        conversation_id: str | None = None,
    ) -> None:
        if playback_cooldown_ms < 0:
            raise ValueError("playback_cooldown_ms cannot be negative")
        if barge_in_confirm_ms < 0:
            raise ValueError("barge_in_confirm_ms cannot be negative")
        self.listener = listener
        self.executor = executor
        self.tts = tts
        self.history = history
        self.memory = memory
        self.planner = planner
        self.output_dir = Path(output_dir)
        self.playback_cooldown_ms = playback_cooldown_ms
        self.barge_in_enabled = barge_in_enabled
        self.barge_in_confirm_ms = barge_in_confirm_ms
        self.player_factory = player_factory
        self.stream_agent_response = stream_agent_response
        self.on_turn_event = on_turn_event
        # Purely observational: an evaluation harness needs every turn context,
        # including the interrupted ones that `last_turn` would overwrite.
        self.on_turn_start = on_turn_start
        # None keeps the original behaviour (headphones: any sustained speech
        # is the user). Set for loudspeaker use, where it may be echo.
        self.echo_gate = echo_gate
        self.trace_recorder = trace_recorder
        self.conversation_id = conversation_id or str(uuid.uuid4())
        self.turns: list[AgentVoiceTurnResult] = []
        self._turn_counter = 0
        self.last_turn: VoiceTurnCancellation | None = None
        self._tts_rewarm_task: asyncio.Task | None = None

    async def preload(self) -> dict[str, float]:
        timings = await self.listener.load()

        started = time.perf_counter()
        silence = np.zeros(TARGET_SAMPLE_RATE, dtype=np.float32)
        await self.listener.recognizer.final_provider.transcribe_samples(
            silence,
            sample_rate=TARGET_SAMPLE_RATE,
        )
        timings["whisper_warmup_ms"] = (time.perf_counter() - started) * 1000

        started = time.perf_counter()
        await self.tts.preload()
        timings["tts_load_ms"] = (time.perf_counter() - started) * 1000

        started = time.perf_counter()
        await self.tts.render_audio("你好。")
        timings["tts_warmup_ms"] = (time.perf_counter() - started) * 1000
        self.output_dir.mkdir(parents=True, exist_ok=True)
        return timings

    async def run_turn(
        self,
        stop_event: asyncio.Event,
        *,
        on_partial=None,
        on_speech_start=None,
        on_fast_commit=None,
        on_final=None,
        on_plan=None,
        on_agent_result=None,
        on_barge_partial=None,
        on_barge_in=None,
    ) -> AgentVoiceTurnResult | None:
        current_utterance = await self.listener.listen(
            stop_event,
            on_partial=on_partial,
            on_speech_start=on_speech_start,
        )
        if current_utterance is None:
            return None
        barge_in_count = 0

        while current_utterance is not None and not stop_event.is_set():
            utterance = current_utterance
            trace_id = (
                self.trace_recorder.start_turn(
                    conversation_id=self.conversation_id,
                    turn_id=str(uuid.uuid4()),
                )
                if self.trace_recorder is not None
                else None
            )
            # Processing starts from a closed input stream. When barge-in is
            # enabled, a fresh stream opens only while assistant audio plays.
            self.listener.stop()
            if on_fast_commit:
                on_fast_commit(utterance.fast_text)

            stt_started = time.perf_counter()
            try:
                verification = await self.listener.recognizer.verify(
                    utterance.samples.copy(),
                    partial_text=utterance.fast_text,
                    sample_rate=utterance.sample_rate,
                )
            except BaseException:
                self._finalize_trace(
                    trace_id,
                    "internal_error",
                    reason_code="final_stt_error",
                )
                raise
            # Stamped here, not when the turn context is created below: that
            # happens after the planner, and a mark taken there would silently
            # fold Safety, Router and Decision into "STT".
            final_stt_done_at = time.perf_counter()
            self._start_tts_rewarm()
            final_stt_ms = (final_stt_done_at - stt_started) * 1000
            final_text = collapse_repeated_text(verification.text)
            if not final_text:
                self._finalize_trace(
                    trace_id,
                    "internal_error",
                    reason_code="empty_final_transcript",
                )
                return None
            if on_final:
                pending = on_final(final_text, verification)
                if inspect.isawaitable(pending):
                    await pending

            planning_started = time.perf_counter()
            begin_turn = getattr(self.executor, "begin_turn", None)
            if callable(begin_turn):
                begin_turn(final_text)  # the loneliness judgement runs beside the planner
            try:
                try:
                    plan = await asyncio.to_thread(self.planner, final_text)
                finally:
                    self.history.note_user_input(final_text)  # the Safety Gate's next turn reads it, even if this one is stopped
            except BaseException as exc:
                planning_ms = (time.perf_counter() - planning_started) * 1000
                if self.trace_recorder is not None and trace_id is not None:
                    self.trace_recorder.record_planner_failure(
                        trace_id,
                        exc,
                        planning_ms=planning_ms,
                    )
                    validation_failed = bool(
                        getattr(exc, "validation_reason_codes", None)
                    )
                    self.trace_recorder.finalize(
                        trace_id,
                        "validation_failed" if validation_failed else "internal_error",
                        assistant_turn_delivered=False,
                        assistant_turn_cancelled=False,
                    )
                raise
            plan_ready_at = time.perf_counter()
            planning_ms = (plan_ready_at - planning_started) * 1000
            if self.trace_recorder is not None and trace_id is not None:
                self.trace_recorder.record_plan(
                    trace_id,
                    plan,
                    planning_ms=planning_ms,
                )
            if on_plan:
                pending = on_plan(plan)
                if inspect.isawaitable(pending):
                    await pending

            self.output_dir.mkdir(parents=True, exist_ok=True)
            output_path = self.output_dir / f"turn_{len(self.turns) + 1:02d}.wav"
            decision = plan.get("decision") or {}
            can_stream_response = bool(
                self.stream_agent_response
                and plan.get("status") == "ready"
                and plan.get("route") == "chat"
                and not decision.get("use_rag")
                and not decision.get("use_health_state")
                and decision.get("tool") is None
            )
            self._turn_counter += 1
            turn = VoiceTurnCancellation(
                self._turn_counter,
                on_event=self.on_turn_event,
            )
            self.last_turn = turn
            if self.on_turn_start is not None:
                self.on_turn_start(turn)
            turn.mark_at("speech_end", utterance.speech_end_at)
            turn.mark_at("final_stt_done", final_stt_done_at)
            turn.mark_at("plan_ready", plan_ready_at)
            turn.set_state(PROCESSING)

            speech_stream: KokoroSentenceStream | None = None
            agent_result = None
            # The selection is captured as soon as the executor makes it, so a
            # turn cancelled mid-stream can still abandon it from a live task.
            selections: list[Any] = []
            agent_results: list[Any] = []
            try:
                if can_stream_response:
                    speech_stream = KokoroSentenceStream(
                        self.tts,
                        output_path,
                        trusted=True,
                        player_factory=self.player_factory,
                        cancellation=turn,
                        # Raw deltas still carry markdown that the complete
                        # path strips via spoken_text; speak the same words.
                        clause_filter=build_spoken_text,
                    )
                    turn.set_state(STREAMING_LLM)
                    turn.mark("llm_stream_start")

                def feed_agent_text(text: str) -> None:
                    assert speech_stream is not None
                    if turn.cancelled:
                        # A token already in flight when the barge-in was
                        # confirmed must not reach the sentence buffer.
                        return
                    turn.mark("first_llm_token")
                    speech_stream.feed_text(text)

                execution_started = time.perf_counter()
                turn.mark("agent_started")
                if self.trace_recorder is not None and trace_id is not None:
                    self.trace_recorder.record_executor_started(trace_id)
                if can_stream_response and self.barge_in_enabled:
                    # Streaming and barge-in run concurrently: the agent task
                    # produces tokens while the monitor listens, so a confirmed
                    # interruption can cancel generation that has not finished.
                    agent_task = asyncio.create_task(
                        self.executor.execute(
                            final_text,
                            plan,
                            defer_personalization_delivery=True,
                            on_text_chunk=feed_agent_text,
                            should_stop=lambda: turn.cancelled,
                            on_selection=selections.append,
                            on_llm_start=lambda: turn.mark("decision_done"),
                            on_llm_done=lambda: turn.mark("llm_done"),
                        ),
                        name=f"agent-turn-{turn.turn_id}",
                    )
                    turn.register_task(agent_task)
                    turn.register_closer(
                        "llm_stream",
                        lambda: turn.mark("llm_stream_closed"),
                    )
                    turn.register_closer("speech_stream", speech_stream.abort)
                    turn.register_closer(
                        "playback",
                        lambda: turn.mark("playback_stopped"),
                    )
                    speech_task = asyncio.create_task(
                        self._stream_and_speak(
                            agent_task,
                            speech_stream,
                            turn,
                            agent_results,
                        ),
                        name=f"agent-voice-turn-{turn.turn_id}",
                    )
                    outcome, interrupted_utterance = await self._play_interruptibly(
                        speech_stream,
                        stop_event,
                        turn=turn,
                        speech_task=speech_task,
                        on_barge_partial=on_barge_partial,
                    )
                    agent_execution_ms = (
                        time.perf_counter() - execution_started
                    ) * 1000
                    agent_result = (
                        outcome[0] if outcome is not None
                        else (agent_results[0] if agent_results else None)
                    )
                    speech = outcome[1] if outcome is not None else None
                    if agent_result is not None:
                        self._record_executor_trace(
                            trace_id,
                            agent_result,
                            turn=turn,
                            fallback_ms=agent_execution_ms,
                        )
                    if agent_result is not None and on_agent_result:
                        pending = on_agent_result(agent_result)
                        if inspect.isawaitable(pending):
                            await pending
                else:
                    agent_result = await self.executor.execute(
                        final_text,
                        plan,
                        defer_personalization_delivery=True,
                        on_text_chunk=feed_agent_text if can_stream_response else None,
                        should_stop=lambda: turn.cancelled,
                        on_selection=selections.append,
                        on_llm_start=lambda: turn.mark("decision_done"),
                        on_llm_done=lambda: turn.mark("llm_done"),
                    )
                    agent_results.append(agent_result)
                    agent_execution_ms = (
                        time.perf_counter() - execution_started
                    ) * 1000
                    self._record_executor_trace(
                        trace_id,
                        agent_result,
                        turn=turn,
                        fallback_ms=agent_execution_ms,
                    )
                    if on_agent_result:
                        pending = on_agent_result(agent_result)
                        if inspect.isawaitable(pending):
                            await pending

                    if speech_stream is None:
                        speech_stream = KokoroSentenceStream(
                            self.tts,
                            output_path,
                            trusted=True,
                            player_factory=self.player_factory,
                            cancellation=turn,
                        )
                        speech_stream.feed_text(agent_result.spoken_text)
                    turn.set_state(SYNTHESIZING)
                    if self.barge_in_enabled:
                        turn.register_closer("speech_stream", speech_stream.abort)
                        turn.register_closer(
                            "playback",
                            lambda: turn.mark("playback_stopped"),
                        )
                        speech_task = asyncio.create_task(
                            self._speak_only(speech_stream, turn, agent_result),
                            name=f"agent-voice-playback-{turn.turn_id}",
                        )
                        outcome, interrupted_utterance = (
                            await self._play_interruptibly(
                                speech_stream,
                                stop_event,
                                turn=turn,
                                speech_task=speech_task,
                                on_barge_partial=on_barge_partial,
                            )
                        )
                        speech = outcome[1] if outcome is not None else None
                    else:
                        turn.set_state(PLAYING)
                        speech = await speech_stream.finish()
                        interrupted_utterance = None
            except BaseException:
                await turn.cancel(REASON_ERROR)
                if speech_stream is not None:
                    await speech_stream.abort()
                await self._abandon_turn_personalization(
                    agent_result or (agent_results[0] if agent_results else None),
                    selections,
                )
                self._finalize_trace(
                    trace_id,
                    "internal_error",
                    reason_code="executor_or_voice_error",
                    cancelled=True,
                )
                raise

            if interrupted_utterance is not None:
                await self._abandon_turn_personalization(agent_result, selections)
                if self.trace_recorder is not None and trace_id is not None:
                    if agent_result is not None:
                        self._record_executor_trace(
                            trace_id,
                            agent_result,
                            turn=turn,
                            fallback_ms=agent_execution_ms,
                        )
                    self.trace_recorder.record_barge_in(trace_id)
                    self.trace_recorder.finalize(
                        trace_id,
                        "cancelled_by_barge_in",
                        assistant_turn_delivered=False,
                        assistant_turn_cancelled=True,
                    )
                barge_in_count += 1
                if on_barge_in:
                    pending = on_barge_in(agent_result, interrupted_utterance)
                    if inspect.isawaitable(pending):
                        await pending
                current_utterance = interrupted_utterance
                continue
            if speech is None or agent_result is None:
                self._finalize_trace(
                    trace_id,
                    "internal_error",
                    reason_code="assistant_turn_incomplete",
                    cancelled=turn.cancelled,
                )
                return None
            # The stream records callback-level playback boundaries. Replaying
            # the exact stamps here is harmless because the first mark wins.
            turn.mark_at("first_audio_playback", speech.first_audio_at)
            turn.mark_at("playback_done", speech.playback_done_at)

            await self.executor.finalize_personalization(
                agent_result.personalization_selection,
                agent_result.text,
                delivered=True,
            )
            finalize_care = getattr(self.executor, "finalize_care", None)
            if callable(finalize_care):
                await finalize_care(agent_result, delivered=True)  # played in full: the care question was heard

            if self.playback_cooldown_ms > 0 and not stop_event.is_set():
                try:
                    await asyncio.wait_for(
                        stop_event.wait(),
                        timeout=self.playback_cooldown_ms / 1000,
                    )
                except TimeoutError:
                    pass

            # Match text sessions: a safety-stopped input must not be replayed
            # into a later cloud request as ordinary conversation context.
            if agent_result.status != "blocked_by_safety":
                self.history.add_user(final_text)
                self.history.add_assistant(agent_result.text)
                if (self.memory is not None and agent_result.status == "completed"
                        and not getattr(agent_result, "exclude_from_memory", False)):
                    await self.memory.add_turn(final_text, agent_result.text, **reminder_memory_link(agent_result))

            latency = AgentVoiceTurnLatency(
                final_stt_ms=final_stt_ms,
                planning_ms=planning_ms,
                agent_execution_ms=agent_execution_ms,
                retrieval_ms=agent_result.retrieval_ms,
                llm_generation_ms=agent_result.generation_ms,
                tts_generation_ms=speech.generation_ms,
                tts_first_audio_ms=speech.time_to_first_audio_ms,
                speech_end_to_first_audio_ms=(
                    speech.first_audio_at - utterance.speech_end_at
                )
                * 1000,
            )
            result = AgentVoiceTurnResult(
                index=len(self.turns) + 1,
                fast_text=utterance.fast_text,
                final_text=final_text,
                stt_source=verification.source,
                agent=agent_result,
                latency=latency,
                audio_path=speech.audio_path,
                audio_duration_ms=speech.audio_duration_ms,
                tts_sentence_count=speech.sentence_count,
                barge_in_count=barge_in_count,
                playback_underrun_count=speech.underrun_count,
                playback_underrun_ms=speech.underrun_ms,
            )
            turn.mark("assistant_complete")
            turn.mark("delivery_committed")
            turn.complete()
            trace_status = (
                "blocked_by_safety"
                if agent_result.status == "blocked_by_safety"
                else "tool_failed"
                if agent_result.status == "tool_failed"
                else "completed"
            )
            if self.trace_recorder is not None and trace_id is not None:
                self.trace_recorder.finalize(
                    trace_id,
                    trace_status,
                    assistant_turn_delivered=True,
                    assistant_turn_cancelled=False,
                )
            self.turns.append(result)
            return result
        return None

    def _record_executor_trace(
        self,
        trace_id: str | None,
        agent_result: Any,
        *,
        turn: VoiceTurnCancellation,
        fallback_ms: float,
    ) -> None:
        if self.trace_recorder is None or trace_id is None:
            return
        executor_ms = turn.elapsed_ms("agent_started", "llm_done")
        self.trace_recorder.record_executor_result(
            trace_id,
            agent_result,
            executor_ms=fallback_ms if executor_ms is None else executor_ms,
        )

    def _finalize_trace(
        self,
        trace_id: str | None,
        status: str,
        *,
        reason_code: str | None = None,
        cancelled: bool = False,
    ) -> None:
        if self.trace_recorder is None or trace_id is None:
            return
        if reason_code is not None:
            self.trace_recorder.record_error(trace_id, reason_code)
        self.trace_recorder.finalize(
            trace_id,
            status,
            assistant_turn_delivered=False,
            assistant_turn_cancelled=cancelled,
        )

    def _start_tts_rewarm(self) -> None:
        """Re-warm TTS in the background while planning and the LLM run.

        Whisper has just used the GPU, which makes the next Kokoro render
        several times slower; paying that on a throw-away clause now keeps it
        off the first audio. Nothing is played or saved. Providers without
        ``rewarm`` (test doubles, other engines) are left alone.
        """
        rewarm = getattr(self.tts, "rewarm", None)
        if rewarm is None:
            return
        if self._tts_rewarm_task is not None and not self._tts_rewarm_task.done():
            return
        task = asyncio.create_task(rewarm(), name="tts-rewarm")
        task.add_done_callback(_log_rewarm_failure)
        self._tts_rewarm_task = task

    async def _stream_and_speak(
        self,
        agent_task: asyncio.Task,
        speech_stream: KokoroSentenceStream,
        turn: VoiceTurnCancellation,
        agent_results: list[Any],
    ):
        """Wait for generation to end, then for the audio it produced to finish.

        Synthesis and playback are already running inside the sentence stream's
        own worker, so this only serializes *completion*: `finish()` may not
        close the queue while the LLM can still append to it.
        """
        agent_result = await agent_task
        agent_results.append(agent_result)
        turn.set_state(SYNTHESIZING)
        speech = await speech_stream.finish()
        return agent_result, speech

    async def _speak_only(
        self,
        speech_stream: KokoroSentenceStream,
        turn: VoiceTurnCancellation,
        agent_result: Any,
    ):
        turn.set_state(PLAYING)
        speech = await speech_stream.finish()
        return agent_result, speech

    async def _abandon_turn_personalization(
        self,
        agent_result: Any,
        selections: list[Any],
    ) -> None:
        """Mark this turn's strategy abandoned, with or without a full result.

        A turn cancelled mid-stream never produces an `AgentExecutionResult`, so
        the selection captured during execution is the only handle left. The
        store's abandon is a no-op once a row has left `selected`, which makes a
        second call from the executor's own cleanup harmless.
        """
        selection = None
        response_text = ""
        if agent_result is not None:
            selection = agent_result.personalization_selection
            response_text = agent_result.text
        if selection is None and selections:
            selection = selections[0]
        finalize_care = getattr(self.executor, "finalize_care", None)
        if callable(finalize_care) and agent_result is not None:
            await finalize_care(agent_result, delivered=False)  # interrupted: the care question may come again
        if selection is None:
            return
        await self.executor.finalize_personalization(
            selection,
            response_text,
            delivered=False,
        )

    def _recorded_samples(self) -> int | None:
        """Current length of the microphone buffer, or None if not observable."""
        if self.echo_gate is None:
            return None
        recorder = getattr(self.listener, "recorder", None)
        if recorder is None:
            return None
        try:
            return int(recorder.snapshot().size)
        except Exception:
            return None

    def _echo_gate_allows(
        self,
        turn: VoiceTurnCancellation,
        speech_start_index: int | None,
    ) -> bool:
        """True when detected speech is loud enough, relative to the echo, to be a person."""
        if self.echo_gate is None:
            return True
        recorder = getattr(self.listener, "recorder", None)
        if recorder is None or speech_start_index is None:
            # Nothing to judge against: never block a user the gate cannot see.
            return True
        try:
            audio = recorder.snapshot()
        except Exception:
            return True
        decision = self.echo_gate.evaluate(
            audio,
            speech_start_index=speech_start_index,
            speech_window_ms=max(self.barge_in_confirm_ms, ECHO_GATE_MIN_WINDOW_MS),
        )
        turn.note_gate_decision(
            passed=decision.passed,
            speech_db=decision.speech_db,
            floor_db=decision.floor_db,
            margin_db=decision.margin_db,
        )
        return decision.passed

    async def _play_interruptibly(
        self,
        speech_stream: KokoroSentenceStream,
        stop_event: asyncio.Event,
        *,
        turn: VoiceTurnCancellation,
        speech_task: asyncio.Task,
        on_barge_partial=None,
    ):
        """Play while listening; return the captured interruption if one wins."""

        monitor_stop = asyncio.Event()
        interruption_confirmed = asyncio.Event()
        confirmation_task: asyncio.Task | None = None
        abandoned_confirmations: list[asyncio.Task] = []
        # Seconds of leading audio in the captured interruption that belong to
        # echo the gate rejected before the person started speaking.
        echo_lead_s = 0.0

        async def confirm_interruption(
            started_at: float,
            start_index: int | None,
        ) -> None:
            nonlocal echo_lead_s
            # Speech shorter than the confirmation window is not an
            # interruption, so this sleep is cancelled by `speech_ended()`.
            if self.barge_in_confirm_ms:
                await asyncio.sleep(self.barge_in_confirm_ms / 1000)
            # On a loudspeaker, sustained speech may be the assistant's own
            # echo. Keep re-judging while the speech lasts: a real talker who
            # starts softly can still pass later, and `speech_ended()` cancels
            # this task if the speech stops without ever clearing the gate.
            rejected = False
            while not self._echo_gate_allows(turn, start_index):
                rejected = True
                await asyncio.sleep(ECHO_GATE_RECHECK_S)
            onset = started_at
            if rejected:
                # The VAD segment began on echo and the person joined it later.
                # The segment start is therefore not when they started talking;
                # the passing window is the earliest audio known to be theirs.
                window_s = max(self.barge_in_confirm_ms, ECHO_GATE_MIN_WINDOW_MS) / 1000
                onset = max(started_at, time.perf_counter() - window_s)
                echo_lead_s = onset - started_at
                turn.note_estimated_onset(echo_lead_s)
            # Marked here, for the candidate that was actually confirmed:
            # marking on the first VAD start let a rejected echo seconds
            # earlier define "user speech start" and inflate the latency.
            turn.mark_at("user_speech_start", onset)
            turn.mark("barge_in_confirmed")
            interruption_confirmed.set()

        def speech_started() -> None:
            nonlocal confirmation_task
            if confirmation_task is None or confirmation_task.done():
                confirmation_task = asyncio.create_task(
                    confirm_interruption(time.perf_counter(), self._recorded_samples()),
                    name="barge-in-confirmation",
                )

        def speech_ended() -> None:
            nonlocal confirmation_task
            if (
                confirmation_task is not None
                and not confirmation_task.done()
                and not interruption_confirmed.is_set()
            ):
                confirmation_task.cancel()
                # `cancel()` only requests cancellation; the task is not done
                # until the loop runs it again. Forget it now, so speech that
                # starts immediately afterwards still gets its own confirmation
                # instead of being ignored as "already being confirmed".
                abandoned_confirmations.append(confirmation_task)
                confirmation_task = None

        async def monitor():
            # `listen()` returns at the end of every VAD utterance. One that was
            # never confirmed — a blip under the confirmation window, or echo the
            # gate rejected — must not end monitoring, or a real interruption
            # later in the same reply would go unheard.
            listen = getattr(self.listener, "listen_for_barge_in", self.listener.listen)
            while True:
                utterance = await listen(
                    monitor_stop,
                    on_partial=on_barge_partial,
                    on_speech_start=speech_started,
                    on_speech_end=speech_ended,
                )
                if (
                    utterance is None
                    or interruption_confirmed.is_set()
                    or monitor_stop.is_set()
                ):
                    return utterance

        monitor_task = asyncio.create_task(monitor(), name="barge-in-listener")
        interrupt_task = asyncio.create_task(
            interruption_confirmed.wait(),
            name="barge-in-wait",
        )
        stop_task = asyncio.create_task(stop_event.wait(), name="voice-stop-wait")
        try:
            done, _ = await asyncio.wait(
                {speech_task, interrupt_task, stop_task, monitor_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if stop_task in done and stop_event.is_set():
                await turn.cancel(REASON_SHUTDOWN)
                await asyncio.gather(speech_task, return_exceptions=True)
                monitor_stop.set()
                await asyncio.gather(monitor_task, return_exceptions=True)
                return None, None

            if interruption_confirmed.is_set():
                # One idempotent teardown: stop consuming LLM tokens, close the
                # stream, drop queued and completed-but-unplayed TTS, stop the
                # output stream, clear its queue and remove the partial WAV. The
                # running MLX kernel may still finish; its output is discarded.
                await turn.cancel(REASON_BARGE_IN)
                await asyncio.gather(speech_task, return_exceptions=True)
                capture_done, _ = await asyncio.wait(
                    {monitor_task, stop_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if stop_task in capture_done and stop_event.is_set():
                    monitor_stop.set()
                    await asyncio.gather(monitor_task, return_exceptions=True)
                    return None, None
                interrupted = await monitor_task
                return None, _trim_echo_lead(interrupted, echo_lead_s)

            if monitor_task in done:
                # Propagate microphone/STT errors immediately instead of
                # ignoring a dead monitor until all assistant audio finishes.
                await monitor_task
                if not speech_task.done():
                    raise RuntimeError("Barge-in monitor ended unexpectedly")
            turn.set_state(PLAYING)
            outcome = await speech_task
            monitor_stop.set()
            await monitor_task
            return outcome, None
        finally:
            monitor_stop.set()
            for task in (interrupt_task, stop_task):
                if not task.done():
                    task.cancel()
            if confirmation_task is not None and not confirmation_task.done():
                confirmation_task.cancel()
            cleanup_tasks = [interrupt_task, stop_task, *abandoned_confirmations]
            if confirmation_task is not None:
                cleanup_tasks.append(confirmation_task)
            await asyncio.gather(*cleanup_tasks, return_exceptions=True)
            if not speech_task.done():
                await turn.cancel(REASON_ERROR)
                await asyncio.gather(speech_task, return_exceptions=True)
            await asyncio.gather(monitor_task, return_exceptions=True)
            try:
                self.listener.stop()
            except Exception:
                logger.warning("Could not stop barge-in input during teardown", exc_info=True)

    async def close(self) -> None:
        if self._tts_rewarm_task is not None:
            self._tts_rewarm_task.cancel()
            await asyncio.gather(self._tts_rewarm_task, return_exceptions=True)
        resources = []
        if self.last_turn is not None and self.last_turn.state != COMPLETED:
            resources.append(("active turn", lambda: self.last_turn.cancel(REASON_SHUTDOWN)))
        if self.memory is not None:
            resources.append(("memory", self.memory.shutdown))
        resources.append(("listener", self.listener.close))
        close = getattr(self.executor.llm, "close", None)
        if close is not None:
            resources.append(("LLM", close))
        resources.append(("TTS", self.tts.close))
        failure = None
        for name, close_resource in resources:
            try:
                pending = close_resource()
                if inspect.isawaitable(pending):
                    await pending
            except (Exception, asyncio.CancelledError) as exc:
                if failure is None:
                    failure = exc
                logger.warning("Voice %s cleanup failed", name, exc_info=True)
        if failure is not None:
            raise failure
