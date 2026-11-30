"""Groq chat completions for the companion's replies."""

import asyncio
import inspect
import os
import re
import time
from typing import Any, AsyncIterator

from .provider import (
    EmptyReplyError,
    LLMChunk,
    LLMAuthError,
    LLMError,
    LLMReply,
    LLMRequestError,
    MissingAPIKeyError,
    StreamingLLMProvider,
)


API_KEY_ENV = "GROQ_API_KEY"
# Groq retired llama-3.1-8b-instant for developer accounts on 2026-08-16.
# This is its official production replacement and currently the fastest listed
# production text model. Reasoning is kept low and hidden from UI/TTS.
DEFAULT_MODEL = "openai/gpt-oss-20b"
DEFAULT_SYSTEM_PROMPT = (
    "你是一個自然、簡短、友善的 AI Companion。"
    "請使用繁體中文回答。"
    "回答盡量控制在 1～3 句，適合直接轉成語音播放。"
)
DEFAULT_TEMPERATURE = 0.7
DEFAULT_MAX_TOKENS = 160
# httpx drops idle pooled connections after 5 s, but voice turns are further
# apart than that, so every planner call and every streamed reply paid a fresh
# TLS handshake (~90 ms; eval/groq_connection_probe.py). Keeping idle
# connections for two minutes lets consecutive turns reuse them.
CONNECTION_KEEPALIVE_S = 120.0
# Some models leak chain-of-thought; it must never reach the speaker.
_THINK_BLOCK = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)


def connection_limits() -> Any:
    """The Groq SDK's own pool sizes, with the longer idle keep-alive."""
    import httpx

    return httpx.Limits(
        max_connections=100,
        max_keepalive_connections=20,
        keepalive_expiry=CONNECTION_KEEPALIVE_S,
    )


class _StreamingThinkFilter:
    """Hide a possibly chunk-split <think> block before exposing answer text."""

    def __init__(self) -> None:
        self._buffer = ""
        self._visible = False

    def feed(self, text: str) -> str:
        if self._visible:
            return text
        self._buffer += text
        closing = self._buffer.lower().find("</think>")
        if closing >= 0:
            answer = self._buffer[closing + len("</think>") :].lstrip()
            self._buffer = ""
            self._visible = True
            return answer

        stripped = self._buffer.lstrip()
        lower = stripped.lower()
        if not stripped or "<think>".startswith(lower) or lower.startswith("<think>"):
            return ""

        answer = self._buffer
        self._buffer = ""
        self._visible = True
        return answer

    def finish(self) -> str:
        if self._visible:
            return ""
        stripped = self._buffer.strip()
        self._buffer = ""
        if stripped.lower().startswith("<think>"):
            return ""
        self._visible = True
        return stripped


def groq_rejection_code(exc: Exception) -> str | None:
    """The error code of an HTTP 400 whose body names one; None for anything else."""
    if getattr(exc, "status_code", None) != 400:
        return None
    body = getattr(exc, "body", None)
    if not isinstance(body, dict):
        return None
    error = body.get("error", body)
    code = error.get("code") if isinstance(error, dict) else None
    return code if isinstance(code, str) else None


def is_groq_json_generation_error(exc: Exception) -> bool:
    """Recognize only a provider-rejected JSON generation, not other HTTP errors."""
    return groq_rejection_code(exc) == "json_validate_failed"


def is_groq_tool_call_error(exc: Exception) -> bool:
    """The model answered with a tool call of its own although the request offers no tool."""
    return groq_rejection_code(exc) == "tool_use_failed"


class GroqLLMProvider(StreamingLLMProvider):
    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        temperature: float = DEFAULT_TEMPERATURE,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        api_key: str | None = None,
        client: Any | None = None,
        async_client: Any | None = None,
        require_explicit_finish_reason: bool = False,
    ) -> None:
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        # Production entrypoints require explicit terminal metadata; the
        # default also supports older clients that omit it.
        self.require_explicit_finish_reason = require_explicit_finish_reason
        # Read at call time from the environment; never written to disk or logs.
        self._api_key = api_key
        self._client: Any | None = client
        self._async_client: Any | None = async_client

    def validate_configuration(self) -> None:
        """Fail before recording starts when the API key is unavailable."""
        self._resolve_api_key()

    def _resolve_api_key(self) -> str:
        key = self._api_key or os.environ.get(API_KEY_ENV, "")
        if not key.strip():
            raise MissingAPIKeyError(
                f"{API_KEY_ENV} is not set. Export it before starting:\n"
                f"  export {API_KEY_ENV}='...'"
            )
        return key

    def _ensure_client(self) -> Any:
        if self._client is None:
            try:
                from groq import DefaultHttpxClient, Groq
            except ImportError as exc:
                raise LLMRequestError(
                    "The groq package is not installed. Install it with: pip install groq"
                ) from exc
            self._client = Groq(
                api_key=self._resolve_api_key(),
                http_client=DefaultHttpxClient(limits=connection_limits()),
            )
        return self._client

    def sync_client(self) -> Any:
        """Return the reusable sync client for non-async planning modules."""
        return self._ensure_client()

    def _ensure_async_client(self) -> Any:
        if self._async_client is None:
            try:
                from groq import AsyncGroq, DefaultAsyncHttpxClient
            except ImportError as exc:
                raise LLMRequestError(
                    "The groq package is not installed. Install requirements-llm.txt"
                ) from exc
            self._async_client = AsyncGroq(
                api_key=self._resolve_api_key(),
                http_client=DefaultAsyncHttpxClient(limits=connection_limits()),
            )
        return self._async_client

    def _reasoning_options(self) -> dict[str, str]:
        if self.model.startswith("openai/gpt-oss-"):
            return {"reasoning_effort": "low", "reasoning_format": "hidden"}
        return {}

    def stream_generate(
        self, messages: list[dict[str, str]]
    ) -> AsyncIterator[LLMChunk]:
        return self._stream_generate(messages)

    async def _stream_generate(
        self, messages: list[dict[str, str]]
    ) -> AsyncIterator[LLMChunk]:
        if not messages:
            raise LLMRequestError("Cannot generate a reply from an empty conversation")
        if not any(
            item.get("role") == "user" and item.get("content", "").strip()
            for item in messages
        ):
            raise LLMRequestError("Conversation has no non-empty user message")

        client = self._ensure_async_client()
        started = time.perf_counter()
        first_token_ms: float | None = None
        sequence = 0
        visible_text = ""
        finish_reason: str | None = None
        usage: Any | None = None
        filter_ = _StreamingThinkFilter()
        stream: Any | None = None
        try:
            stream = await client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=self.temperature,
                max_completion_tokens=self.max_tokens,
                stream=True,
                **self._reasoning_options(),
            )
            async for response in stream:
                choices = getattr(response, "choices", None) or []
                choice = choices[0] if choices else None
                delta = getattr(choice, "delta", None)
                raw_text = getattr(delta, "content", None) or ""
                text = filter_.feed(raw_text)
                if text:
                    if first_token_ms is None:
                        first_token_ms = (time.perf_counter() - started) * 1000
                    visible_text += text
                    yield LLMChunk(
                        text=text,
                        model=self.model,
                        sequence=sequence,
                        is_final=False,
                        processing_ms=(time.perf_counter() - started) * 1000,
                        time_to_first_token_ms=first_token_ms,
                    )
                    sequence += 1
                finish_reason = getattr(choice, "finish_reason", None) or finish_reason
                usage = self._stream_usage(response) or usage
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise self._map_error(exc) from exc
        finally:
            # Runs on normal completion, on error, and on GeneratorExit when the
            # consumer aborts the turn, so the HTTP response and its connection
            # are always released. This stops the client receiving further
            # tokens; it is not a documented server-side compute cancellation.
            await self._close_stream(stream)

        tail = filter_.finish()
        if tail:
            if first_token_ms is None:
                first_token_ms = (time.perf_counter() - started) * 1000
            visible_text += tail
            yield LLMChunk(
                text=tail,
                model=self.model,
                sequence=sequence,
                is_final=False,
                processing_ms=(time.perf_counter() - started) * 1000,
                time_to_first_token_ms=first_token_ms,
            )
            sequence += 1
        if not visible_text.strip():
            raise EmptyReplyError(f"{self.model} returned an empty reply")

        completion_tokens = getattr(usage, "completion_tokens", None)
        completion_time = getattr(usage, "completion_time", None)
        generation_tps = None
        if completion_tokens is not None and completion_time:
            generation_tps = completion_tokens / completion_time
        yield LLMChunk(
            text="",
            model=self.model,
            sequence=sequence,
            is_final=True,
            processing_ms=(time.perf_counter() - started) * 1000,
            time_to_first_token_ms=first_token_ms,
            prompt_tokens=getattr(usage, "prompt_tokens", None),
            completion_tokens=completion_tokens,
            generation_tps=generation_tps,
            finish_reason=(finish_reason if self.require_explicit_finish_reason else finish_reason or "stop"),
        )

    @staticmethod
    async def _close_stream(stream: Any | None) -> None:
        """Release a streaming response without masking the original failure."""
        if stream is None:
            return
        close = getattr(stream, "close", None)
        if close is None:
            return
        try:
            result = close()
            if inspect.isawaitable(result):
                await result
        except Exception:
            # Teardown must never replace the error that caused it.
            pass

    @staticmethod
    def _stream_usage(response: Any) -> Any | None:
        usage = getattr(response, "usage", None)
        if usage is not None:
            return usage
        return getattr(getattr(response, "x_groq", None), "usage", None)

    async def generate(self, messages: list[dict[str, str]]) -> LLMReply:
        if not messages:
            raise LLMRequestError("Cannot generate a reply from an empty conversation")
        return await asyncio.to_thread(self._generate_sync, messages)

    def _generate_sync(self, messages: list[dict[str, str]]) -> LLMReply:
        client = self._ensure_client()
        started = time.perf_counter()
        try:
            response = client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=self.temperature,
                max_completion_tokens=self.max_tokens,
                **self._reasoning_options(),
            )
        except Exception as exc:
            raise self._map_error(exc) from exc
        processing_ms = (time.perf_counter() - started) * 1000

        choices = getattr(response, "choices", None)
        message = getattr(choices[0], "message", None) if choices else None
        finish_reason = getattr(choices[0], "finish_reason", None) if choices else None
        if finish_reason not in {None, "stop"} or (self.require_explicit_finish_reason and finish_reason is None):
            raise LLMRequestError("Groq reply did not complete normally; incomplete answer was not accepted")
        content = getattr(message, "content", None)
        if not isinstance(content, str):
            raise EmptyReplyError(f"{self.model} returned an empty or malformed reply")
        text = _THINK_BLOCK.sub("", content).strip()
        if not text:
            raise EmptyReplyError(f"{self.model} returned an empty reply")

        usage = getattr(response, "usage", None)
        return LLMReply(
            text=text,
            model=self.model,
            processing_ms=processing_ms,
            prompt_tokens=getattr(usage, "prompt_tokens", None),
            completion_tokens=getattr(usage, "completion_tokens", None),
        )

    async def close(self) -> None:
        for client in (self._async_client, self._client):
            close = getattr(client, "close", None)
            if close is None:
                continue
            result = close()
            if inspect.isawaitable(result):
                await result

    @staticmethod
    def _map_error(exc: Exception) -> LLMError:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        message = str(exc)
        if status in (401, 403) or "api key" in message.lower():
            return LLMAuthError(
                f"Groq rejected the API key. Check {API_KEY_ENV}: {message}"
            )
        return LLMRequestError(f"Groq request failed: {message}")
