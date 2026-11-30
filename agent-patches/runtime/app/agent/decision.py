"""Capability planning after the intent router has selected a route."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL
from app.rag.context import NO_EVIDENCE_TOPICS
from app.reminders.parser import (
    is_reminder_cancel_request,
    is_reminder_update_request,
)

from .prompts import AGENT_DECISION_PROMPT
from .router import ALLOWED_ROUTES


DEFAULT_DECISION_MODEL = DEFAULT_MODEL
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_SECONDS = 0.5
ALLOWED_TOOLS = frozenset(
    {None, "set_reminder", "list_reminders", "update_reminder", "cancel_reminder"}
)
REMINDER_TOOLS = frozenset({"set_reminder", "list_reminders", "update_reminder", "cancel_reminder"})
# Words an older adult uses when talking about their own past, including common
# Taiwanese-Mandarin forms (以早, 細漢). Matching is deliberately broad: a false
# hit only lets a chat reply see Memory. "想起來要…" is a to-do, not the past.
_REMINISCENCE = re.compile(
    r"以前|以早|從前|早年|古早|小時候|細漢|年輕|少年時|當年|那時候|那個年代"
    r"|往事|回憶|懷念|老家|想起(?!來要)|民國\S{1,4}年"
)
# A question about what the user told before: their family, likes or habits ("我兒子在哪裡工作？",
# "你記得我女兒叫什麼名字嗎？"). The planner chose no Memory for "我兒子在哪裡工作？" 12 of 12 times (2026-11-12).
_FAMILY = r"(?:女兒|兒子|太太|老婆|先生|老公|老伴|孫子|孫女|外孫|媳婦|女婿|家人|媽媽|爸爸|母親|父親|哥哥|姊姊|姐姐|弟弟|妹妹|朋友|鄰居|小狗|小貓|狗|貓)"
# A plan to ask someone else is not a request to create a system reminder. Keep this
# correction narrow: explicit reminder wording and other proposed tools are left alone.
_THIRD_PARTY_REQUEST = re.compile(rf"(?:請|找|叫)\s*(?:他們|她們|他|她|(?:我(?:的)?)?{_FAMILY})")
_REMINDER_REQUEST_WORDING = re.compile(r"提醒|通知|叫我|記得|記下|記住|鬧鐘|備忘")
# A fact about someone in the family: a name, a home, an age, a job, a birthday, a liking.
_FAMILY_FACT = rf"我(?:的|們家的?)?{_FAMILY}[^。！？?]{{0,12}}(?:叫什麼|名字|住(?:在)?哪|在哪|幾歲|做什麼|是誰|生日|喜歡什麼)"
_PERSONAL_RECALL = re.compile(
    r"(?:還?記得|記不記得|你知道)[^。！？?]{0,16}我"
    rf"|{_FAMILY_FACT}"
    r"|我(?:平常|平時|每天|通常|以前|最)[^。！？?]{0,10}(?:做什麼|喜歡|吃什麼|幾點|去哪)[^。！？]{0,6}[？?嗎呢]"
)
_HEALTH_PREVENTION_TOPICS = "|".join(
    re.escape(topic)
    for label, _, _ in NO_EVIDENCE_TOPICS
    for topic in re.split("[和與及]", label)
)
_HEALTH_PREVENTION_QUESTION = re.compile(
    rf"(?:怎麼|怎樣|如何)[^。！？?\n]{{0,4}}(?:預防|防止)(?:再次|再度|發生)?"
    rf"(?:{_HEALTH_PREVENTION_TOPICS})(?:呢|嗎|才好|比較好|比較安全)?[。！？?\s]*$"
)
_HEALTH_PREVENTION_SHARING = re.compile(
    r"[「」『』\"“”]|不是|不要|不想|不用|我知道|我會|教我|教過|告訴過|聊天|分享|回憶|提醒|記錄|紀錄"
)
DECISION_RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "use_memory": {"type": "boolean"},
        "use_health_state": {"type": "boolean"},
        "use_rag": {"type": "boolean"},
        "tool": {
            "type": ["string", "null"],
            "enum": ["set_reminder", "list_reminders", "update_reminder", None],
        },
        "reason": {"type": "string"},
    },
    "required": [
        "use_memory",
        "use_health_state",
        "use_rag",
        "tool",
        "reason",
    ],
    "additionalProperties": False,
}


class AgentDecisionError(RuntimeError):
    """The decision request failed before a safe plan could be produced."""


# "鼻胃管灌食要注意什麼？" was planned as chat after two gout questions and got an empty chat reply (2026-11-12).
_HEALTH_CARE_TOPICS = _HEALTH_PREVENTION_TOPICS + "|失智|皮蛇|帶狀皰疹|臥床|褥瘡|壓瘡|灌食"
_HEALTH_CARE_QUESTION = re.compile(
    rf"(?:{_HEALTH_CARE_TOPICS})[^。！？?\n]{{0,12}}"
    r"(?:要注意什麼|要注意哪些|該注意什麼|注意事項|怎麼辦|怎麼照顧|要怎麼照顧|如何照顧)(?:呢|嗎|才好)?[。！？?\s]*$"
)


# A question or a request for information. Health education is for those; a statement ("我不太能吃辣。",
# "我昨天量到150。") is chat, as the planning prompt itself says, but was answered with diet advice and a list of
# blood-pressure drugs (2026-11-12). Matches 290 of the 295 health questions of the DEV and elder sets; the other 5
# are symptom statements ("吃東西很容易嗆到") that the prompt also calls chat.
_REQUEST = re.compile(
    r"[？?]|嗎|呢|什麼|甚麼|怎麼|怎樣|如何|哪|幾|多少|多久|為什麼|為何|是否|可不可以|能不能|會不會|要不要|有沒有|是不是"
    r"|好不好|對不對|行不行|請問|告訴我|介紹|說明|解釋|想知道|想了解|想問|教我|建議|幫我查|查一下|注意事項"
    r"|^(?:請|幫我)?(?:查|說說|講講|談談|聊聊)|衛教"
)


def looks_like_request(text: str) -> bool:
    return bool(_REQUEST.search(text))


def is_third_party_plan_without_reminder(text: str) -> bool:
    """A clear third-party request with no wording asking this system for a reminder."""
    return bool(_THIRD_PARTY_REQUEST.search(text) and not _REMINDER_REQUEST_WORDING.search(text)
                and not is_reminder_update_request(text))


# A follow-up that names a disease or body problem can be searched on its own words ("那血糖太低呢？"); one that does
# not ("那多久要回診？") depends on the earlier question.
_NAMED_HEALTH_TOPIC = re.compile(_HEALTH_CARE_TOPICS + "|血糖|血壓")


def names_health_topic(text: str) -> bool:
    return bool(_NAMED_HEALTH_TOPIC.search(text))


def asks_personal_recall(text: str) -> bool:
    """A question about what the user told before: their family, likes or habits."""
    return bool(_PERSONAL_RECALL.search(text))


def asks_family_fact(text: str) -> bool:
    """「我女兒叫什麼名字？」: about a relative the user told of, never a reading of their own health."""
    return bool(re.search(_FAMILY_FACT, text))


def is_explicit_health_care_question(text: str) -> bool:
    """A direct "what should be watched / how to care" question about a corpus topic.

    Checked like the prevention question below: on none of the 48 chat sentences of the route DEV sets.
    """
    return not _HEALTH_PREVENTION_SHARING.search(text) and bool(_HEALTH_CARE_QUESTION.search(text))


def is_explicit_health_prevention_question(text: str) -> bool:
    """Keep direct prevention questions out of ungrounded chat.

    This deliberately narrow guard covers known corpus topics and leaves
    sharing, quoted questions, other health intents and all actions to the
    existing planner. Safety still runs before routing.
    """
    return not _HEALTH_PREVENTION_SHARING.search(text) and bool(_HEALTH_PREVENTION_QUESTION.search(text))


def fallback_decision(route: str) -> dict[str, Any]:
    """Return a deterministic, conservative plan for malformed model output."""
    if route not in ALLOWED_ROUTES:
        raise ValueError(f"Unknown route: {route}")
    if route == "health_education":
        return {
            "use_memory": True,
            "use_health_state": False,
            "use_rag": True,
            "tool": None,
            "reason": "health_education 的安全預設決策",
        }
    if route == "health_state":
        return {
            "use_memory": True,
            "use_health_state": True,
            "use_rag": False,
            "tool": None,
            "reason": "health_state 的安全預設決策",
        }
    if route == "action":
        return {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": False,
            "tool": None,
            "reason": "action 無法確認工具時不執行任何動作",
        }
    return {
        "use_memory": True,
        "use_health_state": False,
        "use_rag": False,
        "tool": None,
        "reason": "chat 的安全預設決策",
    }


def enforce_reminder_tool(
    user_text: str,
    route: str | None,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Pick create vs update from the wording, not from the planner's guess.

    On real hardware the planner chose set_reminder for "等等，我想改成九點",
    which can only fail or duplicate. Whether a sentence changes an existing
    reminder is decided deterministically here; the update tool then decides
    which reminder, and asks instead of guessing. Only reminder tools on the
    action route are touched.
    """
    if route != "action" or decision is None:
        return decision
    if is_reminder_cancel_request(user_text):
        # Since 2026-11-12 the cancel tool names the reminder and asks; nothing changes before "確定".
        # The planning prompt still says tool=null for cancellation and is left as it is.
        return {
            **decision,
            "tool": "cancel_reminder",
            "reason": f"{decision.get('reason', '')}（取消提醒，先請使用者確認）".strip(),
        }
    tool = decision.get("tool")
    if tool is not None and (not isinstance(tool, str) or tool not in REMINDER_TOOLS):
        return decision
    wants_update = is_reminder_update_request(user_text)
    if wants_update and tool != "update_reminder":
        corrected = "update_reminder"
    elif not wants_update and tool == "update_reminder":
        # No change verb: the text cannot say what to change. Creating from
        # it is the pre-existing behaviour and never alters another reminder.
        corrected = "set_reminder"
    else:
        return decision
    return {
        **decision,
        "tool": corrected,
        "reason": f"{decision.get('reason', '')}（依語意改用 {corrected}）".strip(),
    }


def enforce_reminiscence_memory(
    user_text: str,
    route: str | None,
    decision: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Let a chat about the user's own past see Memory, where life stories live.

    The planner rarely selects Memory for reminiscence ("我想聊聊以前工作的
    回憶"), and adding that rule to the shared planning prompt shifted
    unrelated Safety and Health State judgements. This deterministic step
    leaves the prompt untouched and only ever adds Memory on the chat route.
    """
    if route != "chat" or decision is None or decision.get("use_memory"):
        return decision
    if _REMINISCENCE.search(user_text):
        why = "使用者聊到往事"
    elif _PERSONAL_RECALL.search(user_text):
        why = "使用者問自己說過的家人、喜好或習慣"
    else:
        return decision
    return {
        **decision,
        "use_memory": True,
        "reason": f"{decision.get('reason', '')}（{why}，使用 Memory）".strip(),
    }


def _create_client() -> Any:
    load_groq_env()
    try:
        from groq import Groq
    except ImportError as exc:
        raise AgentDecisionError(
            "The groq package is not installed. Install requirements-llm.txt."
        ) from exc
    return Groq()


def is_decision_consistent_with_route(result: dict[str, Any], route: str) -> bool:
    """Enforce the non-negotiable capability boundaries locally."""
    if route == "chat":
        return not (
            result["use_health_state"] or result["use_rag"] or result["tool"]
        )
    if route == "health_education":
        return (
            result["use_rag"]
            and not result["use_health_state"]
            and result["tool"] is None
        )
    if route == "health_state":
        return (
            result["use_health_state"]
            and not result["use_rag"]
            and result["tool"] is None
        )
    return route == "action" and not (
        result["use_memory"]
        or result["use_health_state"]
        or result["use_rag"]
    )


def decide_agent_action(
    user_text: str,
    route: str,
    *,
    client: Any | None = None,
    model: str = DEFAULT_DECISION_MODEL,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> dict[str, Any]:
    """Use the selected route to produce one validated capability plan."""
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")
    if route not in ALLOWED_ROUTES:
        raise ValueError(f"Unknown route: {route}")
    if not user_text.strip():
        return fallback_decision(route)
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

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
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": AGENT_DECISION_PROMPT},
                    {
                        "role": "user",
                        "content": (
                            f"Router route: {route}\n"
                            f"User input: {user_text.strip()}"
                        ),
                    },
                ],
                **request_options,
            )
            break
        except Exception as exc:
            is_rate_limit = getattr(exc, "status_code", None) == 429
            if not is_rate_limit or attempt + 1 >= max_attempts:
                raise AgentDecisionError(
                    f"Groq agent decision request failed: {exc}"
                ) from exc
            time.sleep(DEFAULT_BACKOFF_SECONDS * (2**attempt))

    choices = getattr(response, "choices", None)
    message = getattr(choices[0], "message", None) if choices else None
    raw = getattr(message, "content", None)
    if not isinstance(raw, str) or not raw.strip():
        return fallback_decision(route)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return fallback_decision(route)
    if not isinstance(parsed, dict):
        return fallback_decision(route)

    bool_fields = ("use_memory", "use_health_state", "use_rag")
    if any(type(parsed.get(field)) is not bool for field in bool_fields):
        return fallback_decision(route)

    tool = parsed.get("tool")
    if tool is not None and (not isinstance(tool, str) or tool not in ALLOWED_TOOLS):
        tool = None
    reason = parsed.get("reason")
    if not isinstance(reason, str) or not reason.strip():
        reason = "模型未提供有效原因"

    result = {
        "use_memory": parsed["use_memory"],
        "use_health_state": parsed["use_health_state"],
        "use_rag": parsed["use_rag"],
        "tool": tool,
        "reason": reason.strip(),
    }
    if not is_decision_consistent_with_route(result, route):
        return fallback_decision(route)
    return result
