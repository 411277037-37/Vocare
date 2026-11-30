"""Intent routing for the AI Companion."""

from .decision import (
    ALLOWED_TOOLS,
    DEFAULT_DECISION_MODEL,
    AgentDecisionError,
    decide_agent_action,
    fallback_decision,
)
from .executor import (
    ACTION_NO_TOOL_REPLY,
    HEALTH_STATE_UNAVAILABLE_REPLY,
    RAG_NO_EVIDENCE_REPLY,
    RAG_NO_EVIDENCE_SPOKEN,
    REMINDER_CANCEL_UNAVAILABLE_REPLY,
    TOOL_UNAVAILABLE_REPLY,
    AgentExecutionError,
    AgentExecutionResult,
    AgentExecutor,
    HealthStateProvider,
    PersonalizationProvider,
)
from .router import (
    ALLOWED_ROUTES,
    DEFAULT_ROUTER_MODEL,
    RouterError,
    handle_user_input,
    route_user_input,
)
from .service import build_agent_executor, build_agent_plan, handle_agent_input
from app.tools.schemas import ToolResult
from .safety import (
    SafetyCheckError,
    SafetyDecision,
    check_urgent_input,
    check_urgent_rules,
)
from .unified_planner import (
    DEFAULT_UNIFIED_PLANNER_MODEL,
    build_unified_agent_plan,
    make_unified_agent_planner,
)

__all__ = [
    "ACTION_NO_TOOL_REPLY",
    "ALLOWED_TOOLS",
    "ALLOWED_ROUTES",
    "DEFAULT_DECISION_MODEL",
    "DEFAULT_ROUTER_MODEL",
    "DEFAULT_UNIFIED_PLANNER_MODEL",
    "AgentDecisionError",
    "AgentExecutionError",
    "AgentExecutionResult",
    "AgentExecutor",
    "HEALTH_STATE_UNAVAILABLE_REPLY",
    "HealthStateProvider",
    "PersonalizationProvider",
    "RAG_NO_EVIDENCE_REPLY",
    "RAG_NO_EVIDENCE_SPOKEN",
    "REMINDER_CANCEL_UNAVAILABLE_REPLY",
    "RouterError",
    "SafetyCheckError",
    "SafetyDecision",
    "TOOL_UNAVAILABLE_REPLY",
    "ToolResult",
    "build_agent_plan",
    "build_unified_agent_plan",
    "build_agent_executor",
    "check_urgent_input",
    "check_urgent_rules",
    "decide_agent_action",
    "fallback_decision",
    "handle_user_input",
    "handle_agent_input",
    "make_unified_agent_planner",
    "route_user_input",
]
