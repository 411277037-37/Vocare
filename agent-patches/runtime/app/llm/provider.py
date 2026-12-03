import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import AsyncIterator


class LLMError(RuntimeError):
    """Base error for language model replies."""


class MissingAPIKeyError(LLMError):
    pass


class LLMAuthError(LLMError):
    pass


class LLMRequestError(LLMError):
    pass


class EmptyReplyError(LLMError):
    pass


@dataclass(slots=True)
class LLMReply:
    text: str
    model: str
    processing_ms: float
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    time_to_first_token_ms: float | None = None
    generation_tps: float | None = None


@dataclass(slots=True)
class LLMChunk:
    """One visible text fragment plus the latest generation metrics."""

    text: str
    model: str
    sequence: int
    is_final: bool
    processing_ms: float
    time_to_first_token_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    generation_tps: float | None = None
    finish_reason: str | None = None


@dataclass
class ConversationHistory:
    """Short-term history for one process run. No persistence today."""

    system_prompt: str
    turns: list[dict[str, str]] = field(default_factory=list)
    # The user's last sentence, whatever became of it (2026-12-02). A sentence the Safety Gate stopped is kept out of
    # turns, so no model and no memory sees it; only the Safety Gate's two-turn check reads this note.
    last_user_input: str = ""
    last_user_input_at: float | None = None
    # The last few sentences, so 「嗯」 between an event and its symptoms does not break the chain (2026-12-02 probe).
    recent_user_inputs: list[tuple[str, float]] = field(default_factory=list)

    def note_user_input(self, text: str, *, at: float | None = None) -> None:
        self.last_user_input = text.strip()
        self.last_user_input_at = time.monotonic() if at is None else at
        self.recent_user_inputs = [*self.recent_user_inputs, (self.last_user_input, self.last_user_input_at)][-3:]

    def messages(self) -> list[dict[str, str]]:
        return [{"role": "system", "content": self.system_prompt}, *self.turns]

    def add_user(self, text: str) -> None:
        self.turns.append({"role": "user", "content": text})

    def add_assistant(self, text: str) -> None:
        self.turns.append({"role": "assistant", "content": text})

    def drop_last_user(self) -> None:
        """Undo a user turn whose reply never arrived, so history stays paired."""
        if self.turns and self.turns[-1]["role"] == "user":
            self.turns.pop()

    def drop_last_exchange(self) -> None:
        """Remove the latest completed user/assistant pair for a corrected input."""
        if (
            len(self.turns) >= 2
            and self.turns[-2]["role"] == "user"
            and self.turns[-1]["role"] == "assistant"
        ):
            del self.turns[-2:]

    def __len__(self) -> int:
        return len(self.turns)


class LLMProvider(ABC):
    @abstractmethod
    async def generate(self, messages: list[dict[str, str]]) -> LLMReply:
        raise NotImplementedError


class StreamingLLMProvider(LLMProvider):
    @abstractmethod
    def stream_generate(
        self, messages: list[dict[str, str]]
    ) -> AsyncIterator[LLMChunk]:
        """Yield visible answer fragments without exposing hidden reasoning."""
        raise NotImplementedError
