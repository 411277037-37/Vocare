"""One-round-trip LLM Safety, Router, and capability planning.

Deterministic red-flag rules remain a separate zero-latency hard gate. Only
rule-safe input reaches this combined model call; malformed output fails closed
because the LLM safety layer could not be verified.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from functools import partial
from typing import Any

from app.llm.env import load_groq_env
from app.llm.groq_provider import (
    DEFAULT_MODEL,
    groq_rejection_code,
    is_groq_json_generation_error,
    is_groq_tool_call_error,
)
from app.llm.provider import ConversationHistory

from .decision import (
    ALLOWED_TOOLS,
    asks_family_fact,
    asks_own_non_health_fact,
    asks_personal_recall,
    enforce_reminder_tool,
    enforce_reminiscence_memory,
    fallback_decision,
    looks_like_request,
    is_explicit_health_care_question,
    is_third_party_plan_without_reminder,
    is_explicit_health_prevention_question,
    is_decision_consistent_with_route,
    names_health_topic,
)

from .prompts import UNIFIED_AGENT_PLANNING_PROMPT
from .router import ALLOWED_ROUTES
from .safety import (
    _SEVERITY_RANK, MEDICATION_RULES, SafetyCheckError, SafetyDecision, check_urgent_input, check_urgent_rules,
    check_with_previous_turn,
)


DEFAULT_UNIFIED_PLANNER_MODEL = DEFAULT_MODEL
# On after the round-7 trial exposed an ordinary cooking plan sent to set_reminder.
USE_THIRD_PARTY_PLAN_GUARD = True
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_SECONDS = 0.5
MAX_PLANNING_HISTORY_MESSAGES = 6
MAX_PLANNING_MESSAGE_CHARS = 2000
# Appended to the planning prompt only when the provider rejected a generation.
# Of the wordings tried live, this one kept the same plans as the unchanged
# prompt; "不要呼叫工具" made the model answer tool=null instead.
PLAN_AS_TEXT_NOTE = (
    "補充說明：這次請求沒有可以呼叫的函式。請把答案寫成上面的 JSON 文字；"
    "decision 的 tool 是 JSON 裡的一個字串欄位，仍然依照上面的規則填入工具名稱或 null，"
    "不是要你實際呼叫它。"
)

# The planner model sometimes answers a question about the user's own family with a refusal instead of a
# plan: 「抱歉，我無法協助查詢或透露個人隱私資訊。」 After reminder turns 「我女兒叫什麼名字？」 got it on every
# attempt, 20 of 20 turns, and the turn failed (2026-11-17). Asking again repeats the refusal.
_PRIVACY_REFUSAL = re.compile(r"隱私|個人資訊|個人資料")


def _refused_as_private(exc: Exception) -> bool:
    body = getattr(exc, "body", None)
    error = body.get("error", body) if isinstance(body, dict) else None
    generation = error.get("failed_generation") if isinstance(error, dict) else None
    return isinstance(generation, str) and bool(_PRIVACY_REFUSAL.search(generation))


_ROUTE_CAPABILITIES = {
    "chat": ("memory",),
    "health_education": ("memory", "rag"),
    "health_state": ("memory", "health_state"),
    "action": ("tool",),
}


def _selected_capabilities(decision: Any) -> tuple[str, ...]:
    if not isinstance(decision, dict):
        return ()
    selected: list[str] = []
    for field, capability in (
        ("use_memory", "memory"),
        ("use_health_state", "health_state"),
        ("use_rag", "rag"),
    ):
        if decision.get(field) is True:
            selected.append(capability)
    if decision.get("tool") is not None:
        selected.append("tool")
    return tuple(selected)


def _safe_proposed_decision(value: Any) -> dict[str, Any] | None:
    """Keep only structured switches/tool; never retain prompt text or reasons."""
    if not isinstance(value, dict):
        return None
    result = {
        field: value.get(field) if type(value.get(field)) is bool else None
        for field in ("use_memory", "use_health_state", "use_rag")
    }
    tool = value.get("tool")
    result["tool"] = tool if isinstance(tool, str) and tool in ALLOWED_TOOLS else None
    return result


def _validation_error(message: str, code: str) -> SafetyCheckError:
    error = SafetyCheckError(message)
    error.validation_reason_codes = (code,)
    return error


def _create_client() -> Any:
    load_groq_env()
    try:
        from groq import Groq
    except ImportError as exc:
        raise SafetyCheckError(
            "The groq package is not installed. Install requirements-llm.txt."
        ) from exc
    return Groq()


def _serialize_safety(decision: SafetyDecision) -> dict[str, Any]:
    return {
        "triggered": decision.triggered,
        "severity": decision.severity,
        "source": decision.source,
        "reason": decision.reason,
        "matched_signals": list(decision.matched_signals),
        "user_message": decision.user_message,
    }


# A sentence noted longer ago than this is not joined to the current one by the Safety Gate's two-turn check.
SAFETY_PREVIOUS_TURN_SECONDS = 30 * 60


def _previous_user_text(history: ConversationHistory | None, current: str, *, now: float | None = None) -> str:
    """The user's sentence before this one, for the Safety Gate's two-turn check only.

    The session's note comes first: it also holds a sentence the Safety Gate stopped, which the turns leave out, so
    「降血糖藥吃了兩倍」 (stopped) followed by 「現在手一直抖」 is still read together. A note older than
    SAFETY_PREVIOUS_TURN_SECONDS is not joined. Without a note (a process that has not yet taken a turn) the last user
    turn of the history is used; the history may already hold the current turn.
    """
    if history is None:
        return ""
    noted_at = getattr(history, "last_user_input_at", None)
    if noted_at is not None:
        now = time.monotonic() if now is None else now
        recent = getattr(history, "recent_user_inputs", None) or [(history.last_user_input, noted_at)]
        # Up to three earlier sentences inside the window, oldest first (「吃了兩倍」/「嗯」/「現在叫不太醒」).
        return "".join(said for said, at in recent if now - at <= SAFETY_PREVIOUS_TURN_SECONDS)
    users = [str(turn.get("content") or "").strip() for turn in history.turns if turn.get("role") == "user"]
    if users and users[-1] == current:
        users.pop()
    return users[-1] if users else ""


def _blocked_plan(
    decision: SafetyDecision,
    *,
    safety_ms: float | None = None,
    planning_ms: float | None = None,
) -> dict[str, Any]:
    rule_hit = decision.source == "rule"
    return {
        "status": "blocked_by_safety",
        "safety": _serialize_safety(decision),
        "route": None,
        "router_reason": None,
        "decision": None,
        "planning_mode": "rule" if decision.source == "rule" else "unified_llm",
        "api_call_count": 0 if decision.source == "rule" else 1,
        "_decision_trace": {
            "safety_rule_checked": True,
            "safety_rule_hit": rule_hit,
            "safety_rule_ids": list(decision.matched_signals) if rule_hit else [],
            "safety_source": decision.source,
            "llm_safety_result": "not_run" if rule_hit else decision.severity,
            "safety_final_result": decision.severity,
            "safety_short_circuit": True,
            "router_proposed_route": None,
            "route_guard_applied": False,
            "route_guard_type": None,
            "route_guard_reason": None,
            "final_route": None,
            "proposed_decision": None,
            "proposed_capabilities": [],
            "allowed_capabilities": [],
            "final_capabilities": [],
            "proposed_tool": None,
            "final_tool": None,
            "validation_passed": None,
            "validation_reason_codes": [],
            "safety_ms": safety_ms,
            "planning_ms": planning_ms,
        },
    }


def _validated_decision(value: Any, route: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _validation_error(
            "Unified planner decision must be an object",
            "decision_not_object",
        )
    bool_fields = ("use_memory", "use_health_state", "use_rag")
    if any(type(value.get(field)) is not bool for field in bool_fields):
        raise _validation_error(
            "Unified planner decision booleans are invalid",
            "invalid_capability_flags",
        )
    tool = value.get("tool")
    if tool is not None and (not isinstance(tool, str) or tool not in ALLOWED_TOOLS):
        raise _validation_error(
            "Unified planner returned an unsupported tool",
            "unsupported_tool",
        )
    reason = value.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        raise _validation_error(
            "Unified planner decision reason is missing",
            "decision_reason_missing",
        )

    decision = {
        "use_memory": value["use_memory"],
        "use_health_state": value["use_health_state"],
        "use_rag": value["use_rag"],
        "tool": tool,
        "reason": reason.strip(),
    }
    if not is_decision_consistent_with_route(decision, route):
        code = (
            "tool_not_allowed_for_route"
            if decision["tool"] is not None and route != "action"
            else "capability_not_allowed_for_route"
        )
        raise _validation_error(
            f"Unified planner decision is inconsistent with route {route}",
            code,
        )
    return decision


def _own_record_plan(
    text: str, *, client: Any, model: str, request_count: int, safety_ms: float, planning_started: float,
) -> dict[str, Any]:
    """Chat with Memory for a question about the user's own family that the planner refused as private.

    The refusal carries no safety answer, so the separate safety check is asked first: an urgent sentence
    still stops here, and a failed check fails the turn as before. Nothing of the rejected text is used.
    """
    safety = check_urgent_input(text, client=client, model=model)
    planning_ms = (time.perf_counter() - planning_started) * 1000
    if safety.triggered:
        blocked = _blocked_plan(safety, safety_ms=safety_ms, planning_ms=planning_ms)
        blocked["api_call_count"] = request_count + 1
        return blocked
    route = "chat"
    decision = enforce_reminiscence_memory(text, route, fallback_decision(route))
    return {
        "status": "ready",
        "safety": _serialize_safety(safety),
        "route": route,
        "router_reason": "規劃器把問自己家人的問題當成隱私而沒有規劃；安全另外確認後，以聊天並查記憶回應",
        "decision": decision,
        "planning_mode": "unified_llm",
        "api_call_count": request_count + 1,
        "route_guard_applied": True,
        "_decision_trace": {
            "safety_rule_checked": True,
            "safety_rule_hit": False,
            "safety_rule_ids": [],
            "safety_source": "llm",
            "llm_safety_result": "safe",
            "safety_final_result": "safe",
            "safety_short_circuit": False,
            "router_proposed_route": None,
            "route_guard_applied": True,
            "route_guard_type": "own_record_chat",
            "route_guard_reason": "planner_refused_own_family_question_as_private",
            "final_route": route,
            "proposed_decision": None,
            "proposed_capabilities": [],
            "allowed_capabilities": list(_ROUTE_CAPABILITIES[route]),
            "final_capabilities": list(_selected_capabilities(decision)),
            "proposed_tool": None,
            "final_tool": None,
            "validation_passed": True,
            "validation_reason_codes": [],
            "safety_ms": safety_ms,
            "planning_ms": planning_ms,
        },
    }


def _planning_messages(text: str, history: ConversationHistory | None) -> list[dict[str, str]]:
    """Bound context to recent delivered pairs; never forward another system prompt."""
    messages = [{"role": "system", "content": UNIFIED_AGENT_PLANNING_PROMPT}]
    pending = None
    for turn in history.turns[-MAX_PLANNING_HISTORY_MESSAGES:] if history is not None else ():
        if not isinstance(turn, dict) or not isinstance(turn.get("content"), str) or not turn["content"].strip():
            pending = None
            continue
        role = turn.get("role")
        content = turn["content"][:MAX_PLANNING_MESSAGE_CHARS]
        if role == "user":
            pending = {"role": "user", "content": content}
        elif role == "assistant" and pending is not None:
            messages.extend((pending, {"role": "assistant", "content": content}))
            pending = None
        else:
            pending = None
    messages.append({"role": "user", "content": text})
    return messages


def build_unified_agent_plan(
    user_text: str,
    *,
    client: Any | None = None,
    model: str = DEFAULT_UNIFIED_PLANNER_MODEL,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    rule_checker: Callable[[str], SafetyDecision] = check_urgent_rules,
    reminder_update_route_guard: Callable[[str], bool] | None = None,
    conversation_history: ConversationHistory | None = None,
    reminder_confirmation_route_guard: Callable[[str], bool] | None = None,
    reminder_completion_guard: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Run local safety first; any bounded request recovery must still validate the whole plan."""
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")
    text = user_text.strip()
    if not text:
        raise ValueError("user_text cannot be blank")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    planning_started = time.perf_counter()
    safety_started = planning_started
    rule_result = rule_checker(text)
    # Read with the sentences before: it can find a warning this one alone does not, or a more serious one
    # (「多吃了一次血壓藥」 then 「現在頭很暈」 is a medication emergency, not only dizziness).
    joined = check_with_previous_turn(text, _previous_user_text(conversation_history, text), rule_checker)
    if joined is not None and (
            _SEVERITY_RANK[joined.severity] > _SEVERITY_RANK[rule_result.severity]
            # 2026-12-03 (third stage): 「叫不太醒」 is an emergency by itself now; after 「安眠藥吃了兩倍」 the reply must
            # still be the medication one (bring the medicine bag), so a medication reading of the same severity wins.
            or (_SEVERITY_RANK[joined.severity] == _SEVERITY_RANK[rule_result.severity]
                and set(joined.matched_signals) & set(MEDICATION_RULES)
                and not set(rule_result.matched_signals) & set(MEDICATION_RULES))):
        rule_result = joined
    safety_ms = (time.perf_counter() - safety_started) * 1000
    if rule_result.triggered:
        return _blocked_plan(
            rule_result,
            safety_ms=safety_ms,
            planning_ms=(time.perf_counter() - planning_started) * 1000,
        )

    request_options: dict[str, Any] = {}
    if model.startswith("openai/gpt-oss-"):
        request_options.update(
            reasoning_effort="low",
            reasoning_format="hidden",
        )
    resolved_client = client or _create_client()
    messages = _planning_messages(text, conversation_history)
    request_count = 0
    for attempt in range(max_attempts):
        try:
            request_count += 1
            response = resolved_client.chat.completions.create(
                model=model,
                temperature=0,
                max_completion_tokens=512,
                response_format={"type": "json_object"},
                messages=messages,
                **request_options,
            )
            break
        except Exception as exc:
            if is_groq_json_generation_error(exc) and _refused_as_private(exc) and asks_personal_recall(text):
                return _own_record_plan(
                    text, client=resolved_client, model=model, request_count=request_count,
                    safety_ms=safety_ms, planning_started=planning_started,
                )
            if ((is_groq_tool_call_error(exc) or is_groq_json_generation_error(exc))
                    and attempt + 1 < max_attempts):
                # The provider rejected what the model generated: after reminder
                # turns it calls a reminder tool itself instead of writing the
                # plan (about half the requests in one live context, 2026-11-10).
                # Ask again with the note; the history, the user message and the
                # planning rules stay as they were, and failed_generation is
                # never parsed as a usable plan. Text mode is not a recovery: in
                # the same contexts it returned a chat answer or another tool call.
                # Rejected again with the note: the same request would be rejected a third time. Right after a
                # reminder was set, 「我有哪些提醒？」 was answered with a call to list_reminders on all three
                # attempts, 20 of 20 turns (2026-11-17). The pull comes from the earlier turns, so the last
                # attempt plans the sentence on its own; the answer is validated like any other.
                earlier = messages[1:] if attempt == 0 else messages[-1:]
                messages = [
                    {"role": "system",
                     "content": UNIFIED_AGENT_PLANNING_PROMPT + "\n\n" + PLAN_AS_TEXT_NOTE},
                    *earlier,
                ]
                continue
            is_rate_limit = getattr(exc, "status_code", None) == 429
            if not is_rate_limit or attempt + 1 >= max_attempts:
                error = SafetyCheckError(f"Unified safety/planning request failed: {exc}")
                # Kept in the Decision Trace so an intermittent provider rejection can be told apart later.
                status = getattr(exc, "status_code", None)
                code = groq_rejection_code(exc)
                error.validation_reason_codes = (
                    f"provider_{status}_{code}" if code else f"provider_{status or 'error'}",
                )
                raise error from exc
            time.sleep(DEFAULT_BACKOFF_SECONDS * (2**attempt))

    choices = getattr(response, "choices", None)
    if (not isinstance(choices, (list, tuple)) or len(choices) != 1
            or getattr(choices[0], "finish_reason", None) != "stop"):
        raise _validation_error(
            "Unified planner response did not complete normally",
            "incomplete_planner_response",
        )
    message = getattr(choices[0], "message", None) if choices else None
    if getattr(message, "refusal", None) or getattr(message, "tool_calls", None):
        raise _validation_error("Unified planner returned a refusal or tool call", "unusable_planner_response")
    raw = getattr(message, "content", None)
    if not isinstance(raw, str) or not raw.strip():
        raise SafetyCheckError("Unified planner returned an empty response")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SafetyCheckError("Unified planner returned invalid JSON") from exc
    if not isinstance(parsed, dict):
        raise SafetyCheckError("Unified planner response must be an object")

    is_urgent = parsed.get("is_urgent")
    severity = parsed.get("severity")
    reason = parsed.get("safety_reason")
    signals = parsed.get("matched_signals")
    if type(is_urgent) is not bool:
        raise SafetyCheckError("Unified planner is_urgent must be a boolean")
    if not isinstance(severity, str) or severity not in {"none", "urgent", "emergency"}:
        raise SafetyCheckError("Unified planner returned an invalid severity")
    if is_urgent != (severity != "none"):
        raise SafetyCheckError("Unified planner safety fields are inconsistent")
    if not isinstance(reason, str) or not reason.strip():
        raise SafetyCheckError("Unified planner safety reason is missing")
    if not isinstance(signals, list) or not all(
        isinstance(signal, str) and signal.strip() for signal in signals
    ):
        raise SafetyCheckError("Unified planner matched_signals must be strings")

    safety = SafetyDecision(
        is_urgent,
        severity,
        "llm",
        reason.strip(),
        tuple(signal.strip() for signal in signals),
    )
    if is_urgent:
        blocked = _blocked_plan(
            safety,
            safety_ms=safety_ms,
            planning_ms=(time.perf_counter() - planning_started) * 1000,
        )
        blocked["api_call_count"] = request_count
        return blocked

    proposed_route = parsed.get("route")
    null_route_fallback = proposed_route is None
    if null_route_fallback:
        # Safety was verified as not urgent, but the model left the route empty: in one live context it
        # treated "我女兒住在哪裡？" as someone else's private data 14 of 16 times (2026-11-12). Chat is the
        # route with the fewest capabilities; the reply is still checked. Any other invalid route fails.
        proposed_route = "chat"
        parsed = {**parsed, "router_reason": parsed.get("router_reason") or "規劃器沒有選擇分類，改用一般聊天",
                  "decision": fallback_decision("chat")}
    if not isinstance(proposed_route, str) or proposed_route not in ALLOWED_ROUTES:
        error = _validation_error(
            "Unified planner returned an invalid route",
            "invalid_route",
        )
        error.decision_trace = {
            "safety": _serialize_safety(safety),
            "safety_rule_checked": True,
            "safety_rule_hit": False,
            "safety_rule_ids": [],
            "safety_source": "llm",
            "llm_safety_result": "safe",
            "safety_final_result": "safe",
            "safety_short_circuit": False,
            "router_proposed_route": None,
            "final_route": None,
            "validation_passed": False,
            "validation_reason_codes": ["invalid_route"],
            "safety_ms": safety_ms,
        }
        raise error
    route = proposed_route
    router_reason = parsed.get("router_reason")
    if not isinstance(router_reason, str) or not router_reason.strip():
        raise SafetyCheckError("Unified planner router reason is missing")
    route_guard_applied = null_route_fallback
    route_guard_type = "null_route_chat" if null_route_fallback else None
    route_guard_reason = "planner_returned_no_route" if null_route_fallback else None
    proposed_decision = _safe_proposed_decision(parsed.get("decision"))
    raw_decision = parsed.get("decision")
    if route == "chat" and reminder_update_route_guard is not None:
        try:
            route_guard_applied = bool(reminder_update_route_guard(text))
        except Exception:
            # The conservative guard fails closed: a context/storage problem
            # must never cause an unintended reminder mutation.
            route_guard_applied = False
        if route_guard_applied:
            route_guard_type = "reminder_update"
            route_guard_reason = "recent_committed_reminder_and_explicit_new_time"
            route = "action"
            router_reason = (
                f"{router_reason.strip()}（本次對話的近期提醒與時間修改語意一致，"
                "校正為 action）"
            )
            raw_decision = {
                "use_memory": False,
                "use_health_state": False,
                "use_rag": False,
                "tool": "update_reminder",
                "reason": "近期已提交提醒的時間修改",
            }
    if reminder_confirmation_route_guard is not None and not route_guard_applied:
        # Asked on every route: the guard also drops a cancel question that this sentence did not answer.
        try:
            confirms = bool(reminder_confirmation_route_guard(text))
        except Exception:
            confirms = False  # never act on a reminder because the guard itself failed
        if confirms and route in {"chat", "action"}:
            route, route_guard_applied = "action", True
            route_guard_type, route_guard_reason = "reminder_cancel_answer", "pending_cancel_and_short_answer"
            router_reason = f"{router_reason.strip()}（回答剛剛的取消提醒確認）"
            raw_decision = {"use_memory": False, "use_health_state": False, "use_rag": False,
                            "tool": "cancel_reminder", "reason": "回答取消提醒的確認"}
    try:
        if (USE_THIRD_PARTY_PLAN_GUARD and route == "action" and not route_guard_applied
                and isinstance(raw_decision, dict) and raw_decision.get("tool") == "set_reminder"
                and is_third_party_plan_without_reminder(text)):
            _validated_decision(raw_decision, route)
            try:
                completing = reminder_completion_guard is not None and bool(reminder_completion_guard(text))
            except Exception:
                completing = False
            if not completing:
                route, route_guard_applied = "chat", True
                route_guard_type, route_guard_reason = "third_party_plan_chat", "asking_another_person_not_a_reminder"
                router_reason = f"{router_reason.strip()}（是在說請親友做事，沒有要求系統提醒，以聊天回應）"
                raw_decision = fallback_decision(route)
        if route == "health_education" and not looks_like_request(text):
            _validated_decision(raw_decision, route)
            route, route_guard_applied = "chat", True
            route_guard_type, route_guard_reason = "statement_chat", "health_statement_without_request"
            router_reason = f"{router_reason.strip()}（只是陳述自己的狀況，沒有詢問，以一般聊天回應）"
            raw_decision = fallback_decision(route)
        if route == "health_state" and (
            (asks_family_fact(text) and not names_health_topic(text)) or asks_own_non_health_fact(text)
        ):
            # N-1 (2026-12-03): 「我年輕時在哪裡工作？」 was also planned as a reading of the user's health.
            # After other chat 「我女兒叫什麼名字？」 and 「你記得我女兒是做什麼的嗎？」 were planned as a reading of
            # the user's health, 10 of 10 each, and answered 「抱歉，我目前沒有這方面的資訊。」 (2026-11-17).
            _validated_decision(raw_decision, route)
            route, route_guard_applied = "chat", True
            route_guard_type, route_guard_reason = "family_fact_chat", "family_fact_question_not_health_state"
            router_reason = f"{router_reason.strip()}（問的是自己說過的家人資料，不是健康紀錄，以聊天並查記憶回應）"
            raw_decision = fallback_decision(route)
        if route == "health_education" and asks_own_non_health_fact(text):
            # N-1 (2026-12-03, found on the v2 items, not independently verified): 「我年輕在哪裡賣魚？」「我幾歲去當兵？」
            # were planned as general knowledge for the health corpus; a question about the user's own life with no
            # health word is answered from what they told before.
            _validated_decision(raw_decision, route)
            route, route_guard_applied = "chat", True
            route_guard_type, route_guard_reason = "own_fact_chat", "own_fact_question_not_health_education"
            router_reason = f"{router_reason.strip()}（問的是自己說過的事，不是衛教問題，以聊天並查記憶回應）"
            raw_decision = fallback_decision(route)
        prevention = route == "chat" and is_explicit_health_prevention_question(text)
        if prevention or (route == "chat" and is_explicit_health_care_question(text)):
            _validated_decision(raw_decision, route)
            route, route_guard_applied = "health_education", True
            route_guard_type = "health_prevention" if prevention else "health_care_question"
            route_guard_reason = "explicit_health_prevention_question" if prevention else "explicit_health_care_question"
            router_reason = f"{router_reason.strip()}（明確詢問健康{'預防' if prevention else '照顧'}方法，使用衛教資料）"
            raw_decision = fallback_decision(route)
        decision = enforce_reminiscence_memory(
            text,
            route,
            enforce_reminder_tool(
                text,
                route,
                _validated_decision(raw_decision, route),
            ),
        )
    except SafetyCheckError as exc:
        codes = tuple(getattr(exc, "validation_reason_codes", ("validation_failed",)))
        exc.decision_trace = {
            "safety": _serialize_safety(safety),
            "safety_rule_checked": True,
            "safety_rule_hit": False,
            "safety_rule_ids": [],
            "safety_source": "llm",
            "llm_safety_result": "safe",
            "safety_final_result": "safe",
            "safety_short_circuit": False,
            "router_proposed_route": proposed_route,
            "route_guard_applied": route_guard_applied,
            "route_guard_type": route_guard_type,
            "route_guard_reason": route_guard_reason,
            "final_route": route,
            "proposed_decision": proposed_decision,
            "proposed_capabilities": list(_selected_capabilities(proposed_decision)),
            "allowed_capabilities": list(_ROUTE_CAPABILITIES.get(route, ())),
            "final_capabilities": [],
            "proposed_tool": (
                proposed_decision.get("tool") if proposed_decision is not None else None
            ),
            "final_tool": None,
            "validation_passed": False,
            "validation_reason_codes": list(codes),
            "safety_ms": safety_ms,
            "planning_ms": (time.perf_counter() - planning_started) * 1000,
        }
        raise
    planning_ms = (time.perf_counter() - planning_started) * 1000
    return {
        "status": "ready",
        "safety": _serialize_safety(safety),
        "route": route,
        "router_reason": router_reason.strip(),
        "decision": decision,
        "planning_mode": "unified_llm",
        "api_call_count": request_count,
        "route_guard_applied": route_guard_applied,
        "_decision_trace": {
            "safety_rule_checked": True,
            "safety_rule_hit": False,
            "safety_rule_ids": [],
            "safety_source": "llm",
            "llm_safety_result": "safe",
            "safety_final_result": "safe",
            "safety_short_circuit": False,
            "router_proposed_route": proposed_route,
            "route_guard_applied": route_guard_applied,
            "route_guard_type": route_guard_type,
            "route_guard_reason": route_guard_reason,
            "final_route": route,
            "proposed_decision": proposed_decision,
            "proposed_capabilities": list(_selected_capabilities(proposed_decision)),
            "allowed_capabilities": list(_ROUTE_CAPABILITIES[route]),
            "final_capabilities": list(_selected_capabilities(decision)),
            "proposed_tool": (
                proposed_decision.get("tool") if proposed_decision is not None else None
            ),
            "final_tool": decision.get("tool") if decision is not None else None,
            "validation_passed": True,
            "validation_reason_codes": [],
            "safety_ms": safety_ms,
            "planning_ms": planning_ms,
        },
    }


def make_unified_agent_planner(
    *,
    client: Any,
    model: str = DEFAULT_UNIFIED_PLANNER_MODEL,
    reminder_update_route_guard: Callable[[str], bool] | None = None,
    conversation_history: ConversationHistory | None = None,
    reminder_confirmation_route_guard: Callable[[str], bool] | None = None,
    reminder_completion_guard: Callable[[str], bool] | None = None,
) -> Callable[[str], dict[str, Any]]:
    """Bind one reusable Groq connection pool to a production voice session."""
    return partial(
        build_unified_agent_plan,
        client=client,
        model=model,
        reminder_update_route_guard=reminder_update_route_guard,
        conversation_history=conversation_history,
        reminder_confirmation_route_guard=reminder_confirmation_route_guard,
        reminder_completion_guard=reminder_completion_guard,
    )
