"""Bridge committed STT text to a token-streaming LLM."""

from __future__ import annotations

import inspect
from contextlib import aclosing
from collections.abc import Awaitable, Callable

from app.llm.provider import (
    ConversationHistory,
    LLMChunk,
    LLMReply,
    LLMRequestError,
    StreamingLLMProvider,
)

ChunkCallback = Callable[[LLMChunk], None | Awaitable[None]]


class StreamingConversation:
    """Maintain paired history while exposing each visible answer fragment."""

    def __init__(
        self,
        *,
        llm: StreamingLLMProvider,
        history: ConversationHistory,
    ) -> None:
        self.llm = llm
        self.history = history

    async def respond(
        self,
        user_text: str,
        *,
        on_chunk: ChunkCallback | None = None,
    ) -> LLMReply:
        text = user_text.strip()
        if not text:
            raise ValueError("Committed STT text cannot be empty")

        self.history.add_user(text)
        answer = ""
        final: LLMChunk | None = None
        try:
            async with aclosing(self.llm.stream_generate(self.history.messages())) as stream:
                async for chunk in stream:
                    if final is not None:
                        raise LLMRequestError("Streaming reply continued after its final chunk")
                    answer += chunk.text
                    if chunk.is_final:
                        final = chunk
                    if on_chunk is not None and chunk.text:
                        pending = on_chunk(chunk)
                        if inspect.isawaitable(pending):
                            await pending
            if final is None or final.finish_reason != "stop":
                raise LLMRequestError("Streaming reply did not complete normally; incomplete answer was not saved")
            answer = answer.strip()
            if not answer:
                raise LLMRequestError("Streaming LLM returned an empty reply")
        except BaseException:
            self.history.drop_last_user()
            raise

        self.history.add_assistant(answer)
        return LLMReply(
            text=answer,
            model=final.model,
            processing_ms=final.processing_ms,
            prompt_tokens=final.prompt_tokens,
            completion_tokens=final.completion_tokens,
            time_to_first_token_ms=final.time_to_first_token_ms,
            generation_tps=final.generation_tps,
        )
