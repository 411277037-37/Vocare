"""Non-invasive ContextVar-based simulation clock and Groq API usage tracker.

Never mutates the production demo worktree (`VoCare-demo`). Instead, this module
installs a ContextVar-aware `datetime` subclass into the runtime modules imported
from `agent-patches/runtime` inside the research process only, so 5 personas running
concurrently via `asyncio.gather` each observe their own isolated `simulated_at`.
"""
from __future__ import annotations

import contextvars
import importlib
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")

_SIM_NOW: contextvars.ContextVar[datetime | None] = contextvars.ContextVar("vocare_sim_now", default=None)
_SIM_PERSONA: contextvars.ContextVar[str] = contextvars.ContextVar("vocare_sim_persona", default="global")
_SIM_TURN: contextvars.ContextVar[str] = contextvars.ContextVar("vocare_sim_turn", default="")


def get_sim_now(tz: Any = None) -> datetime:
    current = _SIM_NOW.get()
    if current is None:
        return datetime.now(tz) if tz is not None else datetime.now().astimezone()
    if tz is None:
        return current
    return current.astimezone(tz)


def set_sim_now(moment: datetime) -> contextvars.Token:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("simulated_at must be timezone-aware")
    return _SIM_NOW.set(moment)


def set_sim_context(*, persona_id: str, turn_id: str = "") -> tuple[contextvars.Token, contextvars.Token]:
    return _SIM_PERSONA.set(persona_id), _SIM_TURN.set(turn_id)


class SimDatetime(datetime):
    """Drop-in `datetime` subclass whose `.now()` reads `_SIM_NOW`."""

    @classmethod
    def now(cls, tz=None):  # type: ignore[override]
        base = get_sim_now(tz)
        return cls(
            base.year, base.month, base.day, base.hour, base.minute,
            base.second, base.microsecond, base.tzinfo, fold=base.fold,
        )

    @classmethod
    def utcnow(cls):  # type: ignore[override]
        base = get_sim_now(timezone.utc)
        return cls(base.year, base.month, base.day, base.hour, base.minute, base.second, base.microsecond)


CLOCK_PATCH_MODULES = (
    "app.health.provider",
    "app.health.analyzer",
    "app.health.storage",
    "app.memory.service",
    "app.memory.semantic",
    "app.memory.extractor",
    "app.memory.runtime",
    "app.memory.context",
    "app.memory.storage",
    "app.memory.temporal",
    "app.care.service",
    "app.care.storage",
    "app.personalization.service",
    "app.personalization.storage",
    "app.personalization.context",
    "app.personalization.insights",
    "app.agent.executor",
    "app.agent.safety_state",
    "app.reminders.tools",
    "app.reminders.parser",
    "app.reminders.storage",
    "app.decision_trace.recorder",
)

_INSTALLED = False


def install_simulation_clock() -> list[str]:
    """Patch `datetime` references in VoCare runtime modules (in-memory only)."""
    global _INSTALLED
    patched: list[str] = []
    for mod_name in CLOCK_PATCH_MODULES:
        mod = importlib.import_module(mod_name)
        if hasattr(mod, "datetime"):
            setattr(mod, "datetime", SimDatetime)
            patched.append(mod_name)
    _INSTALLED = True
    return patched


# Published Groq list pricing (USD per 1M tokens) as of Dec 2026 — used only for
# transparent cost estimation alongside raw token counts.
MODEL_PRICE_PER_1M: dict[str, tuple[float, float]] = {
    "openai/gpt-oss-20b": (0.075, 0.30),
    "openai/gpt-oss-120b": (0.15, 0.60),
    "qwen/qwen3.8-27b": (0.20, 0.60),
    "qwen/qwen3-32b": (0.29, 0.59),
    "llama-3.3-70b-versatile": (0.59, 0.79),
}


@dataclass
class APICallRecord:
    persona_id: str
    turn_id: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    latency_ms: float
    success: bool
    error_type: str | None = None
    retries: int = 0
    executed_at: str = ""


class UsageTracker:
    """Thread-safe recorder of real Groq API requests, tokens, retries, and cost."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: list[APICallRecord] = []

    def record(
        self,
        *,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        latency_ms: float,
        success: bool = True,
        error_type: str | None = None,
        retries: int = 0,
    ) -> None:
        rec = APICallRecord(
            persona_id=_SIM_PERSONA.get(),
            turn_id=_SIM_TURN.get(),
            model=model,
            prompt_tokens=int(prompt_tokens or 0),
            completion_tokens=int(completion_tokens or 0),
            total_tokens=int((prompt_tokens or 0) + (completion_tokens or 0)),
            latency_ms=round(latency_ms, 2),
            success=success,
            error_type=error_type,
            retries=retries,
            executed_at=datetime.now(timezone.utc).isoformat(),
        )
        with self._lock:
            self.calls.append(rec)

    def snapshot_for_turn(self, persona_id: str, turn_id: str) -> dict[str, Any]:
        with self._lock:
            matched = [c for c in self.calls if c.persona_id == persona_id and c.turn_id == turn_id]
        prompt = sum(c.prompt_tokens for c in matched)
        comp = sum(c.completion_tokens for c in matched)
        return {
            "api_calls": len(matched),
            "api_failures": sum(1 for c in matched if not c.success),
            "api_retries": sum(c.retries for c in matched),
            "prompt_tokens": prompt,
            "completion_tokens": comp,
            "total_tokens": prompt + comp,
            "models": sorted({c.model for c in matched}),
        }

    def summary(self) -> dict[str, Any]:
        with self._lock:
            calls = list(self.calls)
        by_model: dict[str, dict[str, Any]] = {}
        by_persona: dict[str, dict[str, Any]] = {}
        total_cost = 0.0
        for c in calls:
            in_p, out_p = MODEL_PRICE_PER_1M.get(c.model, (0.15, 0.50))
            cost = (c.prompt_tokens * in_p + c.completion_tokens * out_p) / 1_000_000.0
            total_cost += cost
            for bucket, key in ((by_model, c.model), (by_persona, c.persona_id)):
                entry = bucket.setdefault(
                    key,
                    {"requests": 0, "failures": 0, "retries": 0, "prompt_tokens": 0, "completion_tokens": 0, "est_cost_usd": 0.0},
                )
                entry["requests"] += 1
                entry["failures"] += 0 if c.success else 1
                entry["retries"] += c.retries
                entry["prompt_tokens"] += c.prompt_tokens
                entry["completion_tokens"] += c.completion_tokens
                entry["est_cost_usd"] = round(entry["est_cost_usd"] + cost, 6)
        return {
            "total_requests": len(calls),
            "total_failures": sum(1 for c in calls if not c.success),
            "total_retries": sum(c.retries for c in calls),
            "total_prompt_tokens": sum(c.prompt_tokens for c in calls),
            "total_completion_tokens": sum(c.completion_tokens for c in calls),
            "total_tokens": sum(c.total_tokens for c in calls),
            "estimated_cost_usd": round(total_cost, 6),
            "pricing_table_usd_per_1m": MODEL_PRICE_PER_1M,
            "by_model": by_model,
            "by_persona": by_persona,
        }


def wrap_groq_client_for_tracking(groq_provider: Any, tracker: UsageTracker) -> None:
    """Wrap both sync and async Groq chat.completions.create with backoff + usage logging."""
    sync_client = groq_provider.sync_client()
    orig_sync_create = sync_client.chat.completions.create

    def tracked_sync_create(*args: Any, **kwargs: Any) -> Any:
        model = str(kwargs.get("model", getattr(groq_provider, "model", "unknown")))
        max_attempts = 5
        for attempt in range(max_attempts):
            t0 = time.perf_counter()
            try:
                resp = orig_sync_create(*args, **kwargs)
                ms = (time.perf_counter() - t0) * 1000.0
                usage = getattr(resp, "usage", None)
                tracker.record(
                    model=str(getattr(resp, "model", model)),
                    prompt_tokens=getattr(usage, "prompt_tokens", 0) if usage else 0,
                    completion_tokens=getattr(usage, "completion_tokens", 0) if usage else 0,
                    latency_ms=ms,
                    success=True,
                    retries=attempt,
                )
                return resp
            except Exception as exc:
                ms = (time.perf_counter() - t0) * 1000.0
                err_name = type(exc).__name__
                msg = str(exc).lower()
                is_retryable = any(k in msg or k in err_name.lower() for k in ("rate", "429", "timeout", "connection", "502", "503", "500"))
                if is_retryable and attempt + 1 < max_attempts:
                    time.sleep(min(20.0, 1.5 * (2 ** attempt)))
                    continue
                tracker.record(
                    model=model,
                    prompt_tokens=0,
                    completion_tokens=0,
                    latency_ms=ms,
                    success=False,
                    error_type=err_name,
                    retries=attempt,
                )
                raise

    sync_client.chat.completions.create = tracked_sync_create

    orig_stream = groq_provider.stream_generate

    async def tracked_stream_generate(messages: list[dict[str, str]]):
        t0 = time.perf_counter()
        final_chunk = None
        try:
            async for chunk in orig_stream(messages):
                if getattr(chunk, "is_final", False):
                    final_chunk = chunk
                yield chunk
        except Exception as exc:
            ms = (time.perf_counter() - t0) * 1000.0
            tracker.record(
                model=getattr(groq_provider, "model", "unknown"),
                prompt_tokens=0,
                completion_tokens=0,
                latency_ms=ms,
                success=False,
                error_type=type(exc).__name__,
            )
            raise
        else:
            ms = (time.perf_counter() - t0) * 1000.0
            tracker.record(
                model=getattr(final_chunk, "model", getattr(groq_provider, "model", "unknown")),
                prompt_tokens=getattr(final_chunk, "prompt_tokens", 0) or 0,
                completion_tokens=getattr(final_chunk, "completion_tokens", 0) or 0,
                latency_ms=ms,
                success=True,
            )

    groq_provider.stream_generate = tracked_stream_generate

