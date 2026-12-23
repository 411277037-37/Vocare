"""Capability planning after the intent router has selected a route."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL
from app.rag.context import ROUTING_TOPIC_LABELS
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
# N-1 (2026-12-03, 14-day persona simulation): a question about the user's own facts, likes, habits or past with no
# 「記得／你知道」 cue — 「我住在哪裡？」「我晚上都看什麼？」「我現在早餐吃什麼？」「我早上幾點去打太極？」 — got no
# Memory in 7 of 9 failed recalls (the planner's choice). Each pattern needs 我 as the one asked about and a question
# word; a request for advice (「我可以吃什麼？」「我睡不著該怎麼辦？」) is not a question about what was said before.
_OWN_ASK = r"(?:什麼|甚麼|啥|哪(?:裡|裏|兒|個|一|家|天|位|些|年)?|幾(?:點|歲|年|號|月|個|次|天|位)?|誰|何時|多久|多少|多大)"
_OWN_TIME = (r"(?:現在|目前|平常|平時|每天|每日|天天|通常|一般|最近|這陣子|都|固定|早上|上午|中午|下午|傍晚|晚上|睡前|半夜"
             r"|週末|假日|每週|每個?(?:禮拜|星期)|以前|從前|年輕(?:的)?時(?:候)?|小時候|退休前|退休後|當年|最|比較|還)")
_OWN_FACT = re.compile(
    r"我(?:是|的|們家|家)?(?:住|家)(?:是)?(?:在)?(?:哪|什麼地方|那裡|那一區)"
    r"|我(?:今年|現在)?(?:幾|多大)歲|我(?:是)?(?:哪一?年|什麼時候|幾月幾[號日]|民國幾年)(?:出生|生的)"
    r"|我的生日(?:是)?(?:哪|幾|什麼)"
    rf"|我{_OWN_TIME}{{0,3}}(?:是)?(?:做|幹)(?:什麼|啥)(?:的|工作|行業|生意)"
    rf"|我{_OWN_TIME}{{0,3}}(?:是)?(?:在|住)?(?:哪|什麼地方)(?:裡|個地方|一?家|一?間)?"
    r"(?:工作|上班|長大|出生|當兵|讀書|念書|做事|開店|退休)"
    r"|我(?:是)?(?:什麼時候|哪一?年|幾年前|幾歲)(?:結婚|退休|搬|來|開始|學|當兵|出國)"
)
_OWN_HABIT = re.compile(rf"我{_OWN_TIME}+[^，,。！!？?]{{0,8}}?{_OWN_ASK}")
_OWN_LIKE = re.compile(rf"我(?:最|比較|現在|還|都)?(?:喜歡|愛|偏好|討厭|不喜歡|不愛|怕|習慣)[^，,。！!？?]{{0,6}}?{_OWN_ASK}")
_OWN_QUESTION = re.compile(r"[？?]|嗎|呢|咧|啊$|啦$|" + _OWN_ASK)
_ADVICE = re.compile(r"可以|能不能|能否|可不可以|該|應該|要不要|怎麼辦|怎麼做|怎樣才|如何|好不好|比較好|適合|建議|推薦|有沒有用")
_HEALTH_WORDS = re.compile(r"藥|血壓|血糖|心跳|脈搏|體重|體溫|步數|睡眠|睡得|睡不|痛|疼|量|檢查|看診|回診|醫生|醫師")


# Second round (2026-12-03, PROTOCOL R2): the listed patterns above missed a place name or another word in between
# (「我家在台北哪一個區？」「我老婆是福建哪裡人？」), a question word before 我 (「哪種蔬菜我是絕對不碰的？」) and
# other time words (「我到週三去哪裡活動？」). So any clause with 我 (not 我們) and a question word counts, unless it
# asks for advice, how or why, or passes on a general question (「我想知道…」「請問…」「幫我查…」).
_SELF = re.compile(r"我(?!們|國|方)|阮")
_ANY_ASK = re.compile(r"什麼|甚麼|啥|哪|幾|誰|何時|多久|多少|多大|多遠")
_HOW_WHY = re.compile(r"怎麼|怎樣|如何|為什麼|為何|是不是")
_PASSED_ON = re.compile(r"我想(?:知道|問|請教|了解|查)|請問|聽說|網路上|新聞|大家|一般人|老人家|長輩|"
                        r"(?:幫|替|給)我(?:查|找|算|看|唸|念|說說|講講|介紹)|教我|告訴我(?:怎|如何|為)")


def asks_own_fact(text: str) -> bool:
    """「我住在哪裡？」: the user asks about themselves — a fact, a liking, a habit or their past — not for advice."""
    if _PASSED_ON.search(text):
        return False
    for clause in re.split(r"[，,。！!；;]", text):
        if not clause or _ADVICE.search(clause) or not _OWN_QUESTION.search(clause):
            continue
        if _OWN_FACT.search(clause) or _OWN_HABIT.search(clause) or _OWN_LIKE.search(clause):
            return True
        if _SELF.search(clause) and _ANY_ASK.search(clause) and not _HOW_WHY.search(clause):
            return True
    return False
_HEALTH_PREVENTION_TOPICS = "|".join(
    re.escape(topic)
    for label in ROUTING_TOPIC_LABELS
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
    """A question about what the user told before: their family, likes, habits or own facts."""
    return bool(_PERSONAL_RECALL.search(text)) or asks_own_fact(text)


def asks_family_fact(text: str) -> bool:
    """「我女兒叫什麼名字？」: about a relative the user told of, never a reading of their own health."""
    return bool(re.search(_FAMILY_FACT, text))


def asks_own_non_health_fact(text: str) -> bool:
    """「我年輕時在哪裡工作？」: about the user's own life with no health word — never a reading of their health."""
    return asks_own_fact(text) and not names_health_topic(text) and not _HEALTH_WORDS.search(text)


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
    leaves the prompt untouched and only ever adds Memory: on the chat route,
    and on the health_state route for a question about their own medicine,
    readings or visits (N-6, 「我每天早上要吃什麼藥？」). Other questions about
    themselves have already been moved to chat by the planner's guard.
    """
    own_health = route == "health_state" and bool(_HEALTH_WORDS.search(user_text) or names_health_topic(user_text))
    if (route != "chat" and not own_health) or decision is None or decision.get("use_memory"):
        return decision
    if route == "chat" and _REMINISCENCE.search(user_text):
        why = "使用者聊到往事"
    elif asks_personal_recall(user_text):
        why = "使用者問自己說過的家人、喜好、習慣或自己的事"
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
