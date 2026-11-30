"""Small, single-decision intent router for the AI Companion."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL

from .prompts import ROUTER_PROMPT
from .safety import SafetyDecision, check_urgent_input


DEFAULT_ROUTER_MODEL = DEFAULT_MODEL
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_SECONDS = 0.5
ALLOWED_ROUTES = frozenset(
    {"chat", "health_education", "health_state", "action"}
)
ROUTER_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "route": {
            "type": "string",
            "enum": sorted(ALLOWED_ROUTES),
        },
        "reason": {"type": "string"},
    },
    "required": ["route", "reason"],
    "additionalProperties": False,
}


class RouterError(RuntimeError):
    """The routing request itself failed and no safe decision was available."""


def _fallback(reason: str) -> dict[str, str]:
    return {"route": "chat", "reason": reason}


def _create_client() -> Any:
    load_groq_env()
    try:
        from groq import Groq
    except ImportError as exc:
        raise RouterError(
            "The groq package is not installed. Install requirements-llm.txt."
        ) from exc
    return Groq()


def route_user_input(
    user_text: str,
    *,
    client: Any | None = None,
    model: str = DEFAULT_ROUTER_MODEL,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> dict[str, str]:
    """Return one validated route; malformed model output safely becomes chat."""
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")
    if not user_text.strip():
        return _fallback("Empty input; fallback to chat")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    # Groq's strict-schema decoder can reject an otherwise correct short
    # classification before returning it (output_parse_failed). JSON mode plus
    # the local allow-list below gives this tiny router a reliable safe boundary.
    response_format = {"type": "json_object"}
    request_options: dict[str, Any] = {}
    if model.startswith("openai/gpt-oss-"):
        request_options.update(
            reasoning_effort="low",
            reasoning_format="hidden",
        )

    resolved_client = client or _create_client()
    for attempt in range(max_attempts):
        try:
            response = resolved_client.chat.completions.create(
                model=model,
                temperature=0,
                max_completion_tokens=256,
                response_format=response_format,
                messages=[
                    {"role": "system", "content": ROUTER_PROMPT},
                    {"role": "user", "content": user_text.strip()},
                ],
                **request_options,
            )
            break
        except Exception as exc:
            is_rate_limit = getattr(exc, "status_code", None) == 429
            if not is_rate_limit or attempt + 1 >= max_attempts:
                raise RouterError(f"Groq router request failed: {exc}") from exc
            time.sleep(DEFAULT_BACKOFF_SECONDS * (2**attempt))

    choices = getattr(response, "choices", None)
    message = getattr(choices[0], "message", None) if choices else None
    raw = getattr(message, "content", None)
    if not isinstance(raw, str) or not raw.strip():
        return _fallback("Router returned empty output; fallback to chat")
    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        return _fallback("Router JSON parse failed; fallback to chat")
    if not isinstance(result, dict):
        return _fallback("Router response was not an object; fallback to chat")

    route = result.get("route")
    if not isinstance(route, str) or route not in ALLOWED_ROUTES:
        return _fallback("Unknown route; fallback to chat")
    reason = result.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        reason = "Router returned a valid route without a reason"
    return {"route": route, "reason": reason.strip()}


def handle_user_input(
    user_text: str,
    *,
    handle_chat: Callable[[str], Any],
    handle_health_rag: Callable[[str], Any],
    handle_health_state: Callable[[str], Any],
    handle_action: Callable[[str], Any],
    handle_urgent: Callable[[str, SafetyDecision], Any],
    safety_checker: Callable[[str], SafetyDecision] = check_urgent_input,
    router: Callable[[str], dict[str, str]] = route_user_input,
) -> Any:
    """Run the hard safety gate, then route and call a configured handler.

    The concrete health-state and action implementations are intentionally not
    created here. Callers inject them when those modules are available.
    """
    safety = safety_checker(user_text)
    if safety.triggered:
        return handle_urgent(user_text, safety)

    routing = router(user_text)
    handlers = {
        "chat": handle_chat,
        "health_education": handle_health_rag,
        "health_state": handle_health_state,
        "action": handle_action,
    }
    return handlers[routing["route"]](user_text)
