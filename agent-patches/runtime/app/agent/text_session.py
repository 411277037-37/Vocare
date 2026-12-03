"""Deliver full Agent replies as text, without importing microphone/TTS code."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace

from app.decision_trace import DecisionTraceRecorder
from app.llm.provider import (
    ConversationHistory, EmptyReplyError, LLMProvider, LLMReply,
    LLMRequestError, StreamingLLMProvider,
)
from app.memory.runtime import ConversationMemoryRuntime
from app.reminiscence.context import PhotoContext, enable_photo_memory

from .executor import AgentExecutionError, AgentExecutionResult, AgentExecutor, reminder_memory_link


logger = logging.getLogger(__name__)


def _connection_broke(error: BaseException) -> bool:
    """The connection failed while the reply was streaming in.

    Only a bare httpx transport error counts: the SDK raises those from inside the stream. A failure when the
    request is first sent arrives as groq.APIConnectionError after the SDK's own retries, so it is not retried
    again here.
    """
    try:
        import httpx
    except ImportError:  # pragma: no cover - httpx ships with the groq SDK
        return False
    return isinstance(error.__cause__, httpx.TransportError)


class CompleteTextReplyProvider(LLMProvider):
    """Buffer the provider stream and reject an explicitly incomplete answer.

    Nothing is displayed until the terminal metadata confirms normal completion.
    This adapter is text-only; the voice streaming path is left unchanged.
    """

    def __init__(self, provider: StreamingLLMProvider) -> None:
        self.provider = provider

    async def generate(self, messages: list[dict[str, str]]) -> LLMReply:
        try:
            return await self._generate_once(messages)
        except LLMRequestError as error:
            if not _connection_broke(error):
                raise
            # Nothing has been shown yet, so one fresh attempt is safe. On 2026-11-23 about 1 in 160 photo-chat
            # replies lost the Groq connection mid-stream (httpx.ReadError) and the whole turn failed.
            logger.warning("Text reply stream broke (%s); retrying once", type(error.__cause__).__name__)
            return await self._generate_once(messages)

    async def _generate_once(self, messages: list[dict[str, str]]) -> LLMReply:
        parts = []
        final = None
        async with contextlib.aclosing(self.provider.stream_generate(messages)) as stream:
            async for chunk in stream:
                if final is not None:
                    raise LLMRequestError("Text stream continued after its final chunk; reply was not displayed.")
                parts.append(chunk.text)
                if chunk.is_final:
                    final = chunk
        if final is None or final.finish_reason != "stop":
            raise LLMRequestError(
                "Text reply did not complete normally; nothing was displayed or memorized. "
                "If the token limit was reached, increase --max-tokens and retry."
            )
        text = "".join(parts).strip()
        if not text:
            raise EmptyReplyError("Completed text reply was empty")
        return LLMReply(
            text=text, model=final.model, processing_ms=final.processing_ms,
            prompt_tokens=final.prompt_tokens, completion_tokens=final.completion_tokens,
            time_to_first_token_ms=final.time_to_first_token_ms,
            generation_tps=final.generation_tps,
        )


class AgentTextSession:
    def __init__(
        self, *, executor: AgentExecutor, planner: Callable[[str], dict],
        history: ConversationHistory, memory: ConversationMemoryRuntime,
        trace_recorder: DecisionTraceRecorder | None = None,
    ) -> None:
        self.executor = executor
        self.planner = planner
        self.history = history
        self.memory = memory
        self.trace_recorder = trace_recorder or DecisionTraceRecorder(None, enabled=False)
        self.conversation_id = str(uuid.uuid4())
        self._turn_lock = asyncio.Lock()

    async def _plan(self, text: str) -> dict:
        """Drain an admitted synchronous planner before releasing its client.

        Cancelling to_thread's waiter cannot stop the HTTP worker. Keep its
        future owned until it returns; a cancelled request never executes the
        resulting plan, even if the planner succeeded in the meantime.
        """
        operation = asyncio.create_task(asyncio.to_thread(self.planner, text), name="text-agent-planner")
        cancellation = None
        while True:
            try:
                plan = await asyncio.shield(operation)
                break
            except asyncio.CancelledError as exc:
                if operation.cancelled():
                    raise
                cancellation = cancellation or exc
            except Exception:
                if cancellation is not None:
                    raise cancellation
                raise
        if cancellation is not None:
            raise cancellation
        return plan

    async def respond(
        self, text: str, *, deliver: Callable[[AgentExecutionResult], Awaitable[None] | None],
        photo_context: PhotoContext | None = None,
        memory_turn_id: str | None = None,
    ) -> AgentExecutionResult:
        """Plan, execute, display, then commit delivery/history in that order.

        The caller must finish displaying the result before a strategy becomes
        reward-eligible; an awaitable returned by deliver is awaited first.
        Failed/cancelled generation or display never enters
        pending memories.
        A committed reminder is not undone by a later display failure.
        """
        text = text.strip()
        if not text:
            raise ValueError("text cannot be blank")
        if self.memory.is_closed:
            raise RuntimeError("Text session memory runtime is closed")
        async with self._turn_lock:
            # A queued turn may have waited while the runtime was shut down.
            if self.memory.is_closed:
                raise RuntimeError("Text session memory runtime is closed")
            trace = self.trace_recorder
            # The web request id names the trace's turn, so a later "playback interrupted" report finds it.
            trace_id = trace.start_turn(conversation_id=self.conversation_id, turn_id=memory_turn_id)
            result = None
            selections = []
            delivered = False
            stage = "planning"
            started = time.perf_counter()
            try:
                begin_turn = getattr(self.executor, "begin_turn", None)
                if photo_context is None and callable(begin_turn):
                    begin_turn(text)  # the loneliness judgement runs beside the planner
                try:
                    plan = await self._plan(text)
                finally:
                    self.history.note_user_input(text)  # read by the Safety Gate's next turn, even if this one is stopped
                if photo_context is not None:
                    plan = enable_photo_memory(plan)
                trace.record_plan(trace_id, plan, planning_ms=(time.perf_counter() - started) * 1000)
                stage = "execution"
                if self.memory.is_closed:
                    raise RuntimeError("Text session memory runtime is closed")
                trace.record_executor_started(trace_id)
                started = time.perf_counter()
                result = await self.executor.execute(
                    text, plan, defer_personalization_delivery=True,
                    on_selection=selections.append,
                    **({"photo_context": photo_context} if photo_context is not None else {}),
                )
                trace.record_executor_result(trace_id, result, executor_ms=(time.perf_counter() - started) * 1000)
                stage = "delivery"
                delivery = deliver(result)
                if inspect.isawaitable(delivery):
                    await delivery
                delivered = True
                finalize_care = getattr(self.executor, "finalize_care", None)
                if callable(finalize_care):
                    await finalize_care(result, delivered=True)
                tracking_error = await self.executor.finalize_personalization(
                    result.personalization_selection, result.text, delivered=True,
                )
                if tracking_error:
                    result = replace(result, personalization_error=tracking_error)
                    trace.record_error(trace_id, "text_personalization_delivery_tracking_failed")
                    logger.warning("Personalization delivery tracking failed; strategy delivery was not confirmed.")
                # Blocked inputs must not be persisted as normal autobiographical
                # evidence. Other displayed outcomes still aid short-term context.
                if result.status != "blocked_by_safety":
                    stage = "memory"
                    self.history.add_user(text)
                    self.history.add_assistant(result.text)
                    # A turn answered under an active safety state stays out of long-term memory.
                    if result.status == "completed" and not getattr(result, "exclude_from_memory", False):
                        await self.memory.add_turn(
                            text, result.text, **reminder_memory_link(result),
                            **({"photo_id": photo_context.photo_id} if photo_context is not None else {}),
                            **({"turn_id": memory_turn_id} if memory_turn_id is not None else {}),
                        )
                status = (
                    "blocked_by_safety" if result.status == "blocked_by_safety"
                    else "tool_failed" if result.status == "tool_failed" else "completed"
                )
                trace.finalize(trace_id, status, assistant_turn_delivered=True)
                return result
            except BaseException as exc:
                if not delivered:
                    selection = result.personalization_selection if result is not None else (selections[-1] if selections else None)
                    await self.executor.finalize_personalization(selection, "", delivered=False)
                    finalize_care = getattr(self.executor, "finalize_care", None)
                    if callable(finalize_care) and result is not None:
                        await finalize_care(result, delivered=False)
                if stage == "planning":
                    trace.record_planner_failure(trace_id, exc, planning_ms=(time.perf_counter() - started) * 1000)
                else:
                    trace.record_error(trace_id, f"text_{stage}_failed")
                trace.finalize(
                    trace_id,
                    "validation_failed" if stage == "planning" or isinstance(exc, AgentExecutionError) else "internal_error",
                    assistant_turn_delivered=delivered,
                    assistant_turn_cancelled=isinstance(exc, asyncio.CancelledError),
                )
                raise
