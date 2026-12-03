"""Unified safety gate, Router and Agent Decision entry point."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from app.health.provider import HealthTrendProvider
from app.health.storage import HealthObservationStore
from app.llm.provider import ConversationHistory, LLMProvider
from app.memory.context import DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET
from app.memory.storage import MemoryStore
from app.care.service import MemoryCareService
from app.personalization.context import ContextFeatureBuilder
from app.personalization.service import PersonalizationService
from app.personalization.storage import PersonalizationStore
from app.rag.retriever import RAGRetriever
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools

from .decision import (
    decide_agent_action,
    enforce_reminder_tool,
    enforce_reminiscence_memory,
    is_explicit_health_prevention_question,
)
from .executor import (
    AgentExecutionResult,
    AgentExecutor,
    HealthStateProvider,
    PersonalizationProvider,
    RAGAnswerCheck,
    HealthQuestionJudge,
    RAGQueryRewriter,
)
from .router import route_user_input
from .safety import SafetyDecision, check_urgent_input
from .safety_state import SafetyStateStore

if TYPE_CHECKING:
    from app.memory.semantic import MemorySemanticRetriever


_ROUTE_CAPABILITIES = {
    "chat": ("memory",),
    "health_education": ("memory", "rag"),
    "health_state": ("memory", "health_state"),
    "action": ("tool",),
}


def _trace_capabilities(decision: dict[str, Any] | None) -> list[str]:
    if decision is None:
        return []
    selected = [
        name
        for field, name in (
            ("use_memory", "memory"),
            ("use_health_state", "health_state"),
            ("use_rag", "rag"),
        )
        if decision.get(field) is True
    ]
    if decision.get("tool") is not None:
        selected.append("tool")
    return selected


def _serialize_safety(decision: SafetyDecision) -> dict[str, Any]:
    return {
        "triggered": decision.triggered,
        "severity": decision.severity,
        "source": decision.source,
        "reason": decision.reason,
        "matched_signals": list(decision.matched_signals),
        "user_message": decision.user_message,
    }


def build_agent_plan(
    user_text: str,
    *,
    safety_checker: Callable[[str], SafetyDecision] = check_urgent_input,
    router: Callable[[str], dict[str, str]] = route_user_input,
    decider: Callable[[str, str], dict[str, Any]] = decide_agent_action,
    reminder_update_route_guard: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Build a capability plan, stopping before Router on a safety hit."""
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")

    safety = safety_checker(user_text)
    if safety.triggered:
        return {
            "status": "blocked_by_safety",
            "safety": _serialize_safety(safety),
            "route": None,
            "router_reason": None,
            "decision": None,
            "_decision_trace": {
                "safety_rule_checked": True,
                "safety_rule_hit": safety.source == "rule",
                "safety_rule_ids": (
                    list(safety.matched_signals) if safety.source == "rule" else []
                ),
                "safety_source": safety.source,
                "llm_safety_result": (
                    "not_run" if safety.source == "rule" else safety.severity
                ),
                "safety_final_result": safety.severity,
                "safety_short_circuit": True,
                "validation_passed": None,
                "validation_reason_codes": [],
            },
        }

    routing = router(user_text)
    proposed_route = routing["route"]
    route = proposed_route
    route_guard_applied = False
    route_guard_type = None
    route_guard_reason = None
    if route == "chat" and reminder_update_route_guard is not None:
        try:
            route_guard_applied = bool(reminder_update_route_guard(user_text))
        except Exception:
            route_guard_applied = False
        if route_guard_applied:
            route = "action"
            route_guard_type = "reminder_update"
            route_guard_reason = "recent_committed_reminder_and_explicit_new_time"
    if route == "chat" and is_explicit_health_prevention_question(user_text):
        route, route_guard_applied = "health_education", True
        route_guard_type = "health_prevention"
        route_guard_reason = "explicit_health_prevention_question"
    proposed_decision = decider(user_text, route)
    decision = enforce_reminiscence_memory(
        user_text,
        route,
        enforce_reminder_tool(user_text, route, proposed_decision),
    )
    return {
        "status": "ready",
        "safety": _serialize_safety(safety),
        "route": route,
        "router_reason": routing.get("reason"),
        "decision": decision,
        "route_guard_applied": route_guard_applied,
        "_decision_trace": {
            "safety_rule_checked": True,
            "safety_rule_hit": False,
            "safety_rule_ids": [],
            "safety_source": safety.source,
            "llm_safety_result": "safe",
            "safety_final_result": "safe",
            "safety_short_circuit": False,
            "router_proposed_route": proposed_route,
            "route_guard_applied": route_guard_applied,
            "route_guard_type": route_guard_type,
            "route_guard_reason": route_guard_reason,
            "final_route": route,
            "proposed_decision": {
                key: proposed_decision.get(key)
                for key in ("use_memory", "use_health_state", "use_rag", "tool")
            },
            "proposed_capabilities": _trace_capabilities(proposed_decision),
            "allowed_capabilities": list(_ROUTE_CAPABILITIES.get(route, ())),
            "final_capabilities": _trace_capabilities(decision),
            "proposed_tool": proposed_decision.get("tool"),
            "final_tool": decision.get("tool") if decision is not None else None,
            "validation_passed": True,
            "validation_reason_codes": [],
        },
    }


def memory_care_enabled() -> bool:
    """Operational switch (2026-12-01): VOCARE_MEMORY_CARE=off turns proactive memory care off without a code change
    (a rollback or a demo that should not raise remembered concerns). Memory itself, LinUCB and safety are unaffected."""
    import os
    return os.environ.get("VOCARE_MEMORY_CARE", "on").strip().lower() not in {"off", "0", "false", "no"}


def build_agent_executor(
    *,
    llm: LLMProvider,
    memory_store: MemoryStore | None = None,
    health_store: HealthObservationStore | None = None,
    rag_retriever: RAGRetriever | None = None,
    health_state_provider: HealthStateProvider | None = None,
    personalization_provider: PersonalizationProvider | None = None,
    personalization_store: PersonalizationStore | None = None,
    reminder_store: ReminderStore | None = None,
    reminder_tools: ReminderTools | None = None,
    conversation_history: ConversationHistory | None = None,
    life_story_retriever: MemorySemanticRetriever | None = None,
    memory_token_budget: int = DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
    rag_query_rewriter: RAGQueryRewriter | None = None,
    rag_answer_check: RAGAnswerCheck | None = None,
    rag_answer_rewrite: bool = False,
    chat_health_tips: bool = False,
    chat_advice_check: RAGAnswerCheck | None = None,
    health_question_judge: HealthQuestionJudge | None = None,
    health_question_proposer: RAGQueryRewriter | None = None,
    loneliness_judge: Any | None = None,
    memory_care: MemoryCareService | None | bool = True,
    context_signals: Any | None = None,
    safety_state_store: SafetyStateStore | None | bool = True,
) -> AgentExecutor:
    """Create the production executor with health trends and reminder tools wired in.

    `memory_care=True` (default) follows up on remembered concerns from the same memory store; False turns it off.
    `safety_state_store=True` (default) keeps the short-term safety state beside the same memory store.
    """
    resolved_memory_store = memory_store if memory_store is not None else MemoryStore()
    resolved_health_provider = health_state_provider or HealthTrendProvider(
        health_store if health_store is not None else HealthObservationStore(resolved_memory_store.db_path)
    )
    resolved_personalization_provider = personalization_provider
    if resolved_personalization_provider is None:
        resolved_personalization_provider = PersonalizationService(
            store=personalization_store or PersonalizationStore(),
            context_builder=ContextFeatureBuilder(
                memory_store=resolved_memory_store,
                health_store=health_store if health_store is not None else HealthObservationStore(resolved_memory_store.db_path),
            ),
        )
    resolved_reminder_tools = reminder_tools or ReminderTools(reminder_store)
    return AgentExecutor(
        llm=llm,
        memory_store=resolved_memory_store,
        rag_retriever=rag_retriever,
        health_state_provider=resolved_health_provider,
        personalization_provider=resolved_personalization_provider,
        tools=resolved_reminder_tools.handlers(),
        conversation_history=conversation_history,
        life_story_retriever=life_story_retriever,
        memory_token_budget=memory_token_budget,
        rag_query_rewriter=rag_query_rewriter,
        rag_answer_check=rag_answer_check,
        rag_answer_rewrite=rag_answer_rewrite,
        chat_health_tips=chat_health_tips,
        chat_advice_check=chat_advice_check,
        health_question_judge=health_question_judge,
        health_question_proposer=health_question_proposer,
        loneliness_judge=loneliness_judge,
        memory_care=(MemoryCareService(resolved_memory_store) if memory_care is True
                     else memory_care or None),
        context_signals=context_signals,
        safety_state_store=(SafetyStateStore(resolved_memory_store) if safety_state_store is True
                            else safety_state_store or None),
    )


async def handle_agent_input(
    user_text: str,
    *,
    executor: AgentExecutor,
    planner: Callable[[str], dict[str, Any]] = build_agent_plan,
) -> AgentExecutionResult:
    """Plan without blocking the event loop, then execute the selected abilities."""
    plan = await asyncio.to_thread(planner, user_text)
    return await executor.execute(user_text, plan)
