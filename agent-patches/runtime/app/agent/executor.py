"""Execute a validated Agent Decision and compose one grounded final reply."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace as dataclass_replace
from functools import partial
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, Protocol
from zoneinfo import ZoneInfo

from app.llm.provider import (
    ConversationHistory,
    LLMError,
    LLMProvider,
    LLMReply,
    StreamingLLMProvider,
)
from app.memory.context import (
    DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
    MEMORY_USAGE_INSTRUCTIONS,
    build_combined_memory_context,
    build_memory_context,
    order_for_context,
    estimate_context_tokens,
    follow_users_lead,
    for_this_photo,
    select_context_memories,
)
from app.memory.storage import MemoryStore
from app.memory.semantic import is_memory_irrelevant_request
from app.care.service import CareDecision, MemoryCareService
from app.care.rules import declines_talking, is_question_or_request, states_concern
from app.agent.traditional import to_traditional
from app.personalization.schemas import (
    PersonalizationFeedback,
    PersonalizationSelection,
)
from app.personalization.delivery import was_strategy_delivered
from app.rag.context import (
    CHAT_HEALTH_TIP_PROMPT,
    drop_unknown_citations,
    has_citation,
    is_no_information_answer,
    HEALTH_TOPICS_MENU_REPLY,
    HEALTH_TOPICS_MENU_SPOKEN,
    NO_EVIDENCE_REPLY,
    NO_EVIDENCE_SPOKEN,
    RAG_SYSTEM_PROMPT,
    as_one_paragraph,
    build_rag_context,
    prepare_rag_context,
    build_spoken_text,
    ensure_visual_citations,
    InvalidCitationError, CITATION_UNVERIFIED_REPLY,
)
from app.rag.retriever import (
    DEFAULT_MAX_CHUNKS,
    DEFAULT_MIN_COSINE_SIMILARITY,
    RAGRetriever,
)
from app.rag.grounding import (
    LONELY_TURN_NOTE,
    NOT_LONELY_TURN_NOTE,
    ReplyCheckError,
    delete_flagged_chat_sentences,
    delete_sentences_with_fragments,
    has_content,
    is_photo_chat_context,
    normalize_fragments,
    remove_fragments,
    repair_flagged_chat_question,
    tidy_chat_questions,
    tidy_chat_wording,
    tidy_photo_reply,
)
from app.rag.rewrite import MAX_REWRITE_EXCHANGES, NOT_A_HEALTH_QUESTION, is_followup_question, should_rewrite
from app.rag.schemas import SearchResult
from app.reminders.parser import is_reminder_cancel_request
from app.tools.schemas import ToolResult

from app.personalization.context import mentions_current_concern, mentions_loneliness, requested_activity
from app.agent.jokes import asks_for_joke, joke_reply
from app.agent.loneliness import worth_judging
from app.agent import loneliness as loneliness_module
from app.agent.safety import SELF_HARM_FOLLOW_UP, check_urgent_rules, mentions_tiredness_of_living
from app.agent import safety_state as safety_states

from .prompts import (
    AGENT_FINAL_RESPONSE_PROMPT,
    CHAT_CAPABILITY_INSTRUCTION,
    CHAT_CONCERN_INSTRUCTION,
    CHAT_FALL_INSTRUCTION,
    CHAT_LONELY_INSTRUCTION,
    CHAT_NO_HEALTH_ADVICE_INSTRUCTION,
    CHAT_STYLE_INSTRUCTION,
    HEALTH_STATE_NO_ADVICE_INSTRUCTION,
    HEALTH_STATE_RECALL_INSTRUCTION,
)
from .decision import (
    ALLOWED_TOOLS,
    asks_personal_recall,
    is_decision_consistent_with_route,
    looks_like_request,
    names_health_topic,
)
from .router import ALLOWED_ROUTES

if TYPE_CHECKING:
    from app.memory.semantic import MemorySemanticRetriever
    from app.reminiscence.context import PhotoContext


logger = logging.getLogger(__name__)

# Life stories are ranked by similarity to the current sentence, but the small
# embedding model scores related and unrelated chat in overlapping ranges, so no
# cosine threshold separates them. The planner's use_memory gate decides when
# to look, ranking keeps the context small, and the response prompt tells the
# LLM to ignore stories that do not fit the current topic.
DEFAULT_LIFE_STORY_LIMIT = 2


ExecutionStatus = Literal[
    "completed",
    "blocked_by_safety",
    "capability_unavailable",
    "no_evidence",
    "tool_failed",
]
ToolHandler = Callable[[str], Awaitable[Any] | Any]
# (raw question, recent turns) -> a standalone search question, or None.
RAGQueryRewriter = Callable[[str, Sequence[dict[str, str]]], str | None]
# (raw question, recent turns) -> False only when the sentence is surely not a health question.
HealthQuestionJudge = Callable[[str, Sequence[dict[str, str]]], bool]
# (latest sentence, recent turns) -> whether it speaks of loneliness; None when the model gave no usable answer.
LonelinessJudge = Callable[[str, Sequence[dict[str, str]]], "bool | None"]
# (question, passages as the LLM saw them, answer) -> exact answer fragments the passages do not support.
RAGAnswerCheck = Callable[[str, str, str], list[str]]
# When the check leaves no health content, say so instead of showing fragments.
RAG_CHECK_EMPTY_REPLY = "這部分目前沒有可靠的資訊可以回答，建議詢問醫師或藥師。"
# How many times a health answer edited by deletion is verified; the last one cannot be edited again.
MAX_VERIFIED_DELETIONS = 2
# A chat reply with unsupported health content or capability claims gets one rewrite, checked again; what is still flagged is
# deleted (eval/data/chat_advice_check_rule.md). Use the fixed reply if deletion leaves too little or fails its final check.
CHAT_CHECK_EMPTY_REPLY = "我在這裡陪你，想再多跟我說說嗎？"
# A second repair order after a flagged chat reply (sentence deletion, one edit by the check's model, one
# deterministic repair). NOT adopted, kept off (the person's decision, 2026-11-16): on fresh drafts it was no worse
# than the round-7 flow on any comparison (fallbacks 1 -> 0, replies without a question 3 -> 1, same time), but
# 3 of 41 repaired replies still held content of a flagged kind against a limit of 1 set beforehand (round-7 flow: 4).
# outputs/reply_round8_20261115/revision4_review.json. False = rewrite by the Final LLM, then clause deletion.
USE_CHAT_REPAIR_V2 = False
REPLY_CHECK_UNAVAILABLE_REPLY = "這次回覆暫時無法完成確認，請稍後再試一次。"
CHAT_ADVICE_REWRITE_INSTRUCTION = (
    "這一輪使用者說：{question}\n"
    "你上面的回覆有以下問題片段，可能是自行補上的人物或情節、沒有根據的健康內容、做不到的承諾、重複提問、"
    "像在考記憶的問句（例如「你還記得…嗎」）、在他說寂寞時建議找活動或聯絡家人，或語序不清：\n{fragments}\n"
    "請重寫回覆：拿掉這些內容，其餘照原本的意思，用自然、完整的句子回應使用者；"
    "清楚保留誰做了什麼、誰喜歡什麼，以及感受屬於誰；最多問一個容易回答的問題，"
    "優先開放詢問，二選一的選項要屬於同一個面向，不能把外觀與行為當對立選項；"
    "描述實際場景時不編選項，選項只用於使用者的偏好、意願或想聊的話題；"
    "不重問使用者已說過的感受、喜好或經過，不問他記不記得，想聽他多說就請他說說；也可以自然收尾不提問；"
    "只依使用者與已提供背景回應，不新增情節或共同經歷；延續分享，不硬轉話題；不要加入新的健康建議、好處或原因，"
    "也不要說要幫忙想這類方法；你只能線上對話，不能實體陪同或承諾播放、聯絡等未執行動作；"
    "不要提到這段說明。"
)
# Asked once when the check flags fragments, so the answer is rewritten instead of being cut into pieces
# (eval/data/rag_fluency_rule.md). The rewrite is checked again; what it still flags is deleted.
RAG_REWRITE_INSTRUCTION = (
    "這一輪要回答的問題：{question}\n"
    "你上面的回答有些內容衛教資料沒有寫：\n{fragments}\n"
    "請重寫回答：拿掉這些內容；其餘每一句都只用衛教資料裡寫的事實，盡量用資料原本的說法，"
    "保留資料的適用情境與條件，只回答這一輪問題最相關的 1～2 個重點，不要擴成整個主題的清單；"
    "用完整、通順的句子回答原本的問題；資料沒寫到的部分，就說這部分目前沒有可靠的資訊。"
    "保留 [1]、[2] 這類引用格式，每句改用真正支持內容的資料編號，不沿用不相干的引用；不要提到這段說明。"
)
TextChunkHandler = Callable[[str], Awaitable[Any] | Any]
LifecycleHandler = Callable[[], Awaitable[Any] | Any]

# "你還可以幫我做什麼？" "你會什麼？" "你有什麼功能？": a question about the companion itself, which
# ends there. "你可以告訴我今天要吃什麼？" is not one.
_ASKS_CAPABILITIES = re.compile(
    r"(?:你|妳|您)(?:還|到底|究竟|現在|平常)?(?:能|可以|會)(?:幫我|幫忙|替我|為我)?(?:做|幫|協助)?(?:些|到)?"
    r"(?:什麼|哪些|啥)(?:事情?|忙)?(?:呢|啊|呀)?[？?。！\s]*$"
    r"|(?:你|妳|您)(?:還)?有(?:什麼|哪些)(?:功能|用處|本事)(?:呢|啊|呀)?[？?。！\s]*$"
)


def asks_about_capabilities(text: str) -> bool:
    return bool(_ASKS_CAPABILITIES.search(text.strip()))


# "現在幾點？" "今天星期幾？" were answered "我無法查詢實際時間" (2026-11-12); the local clock is known.
_ASKS_TIME = re.compile(
    r"幾點|幾號|星期幾|禮拜幾|週幾|幾月幾日|今天.{0,4}(?:日期|幾月)|現在.{0,2}時間|今年.{0,3}(?:幾年|民國)|什麼時候了"
)
_WEEKDAY_NAMES = "一二三四五六日"


def asks_current_time(text: str) -> bool:
    return bool(_ASKS_TIME.search(text))


def current_time_context(now: datetime | None = None) -> str:
    local = (now or datetime.now(ZoneInfo("Asia/Taipei"))).astimezone(ZoneInfo("Asia/Taipei"))
    hour = local.hour
    period = "凌晨" if hour < 5 else "早上" if hour < 11 else "中午" if hour < 13 else "下午" if hour < 18 else "晚上"
    return (f"現在是台灣時間 {local.year}年{local.month}月{local.day}日（星期{_WEEKDAY_NAMES[local.weekday()]}）"
            f"{period} {hour % 12 or 12}:{local.minute:02d}。使用者問時間、日期或星期時，照這個回答。")


_FALL = re.compile(r"跌倒|摔倒|滑倒|絆倒|跌坐|摔跤|(?:跌|摔)了?一跤")
_NOT_BEFORE = re.compile(r"(?:沒有|沒|未|不是|差點|還好沒|幸好沒)[^，。！？]{0,2}$")


def mentions_fall(text: str) -> bool:
    return any(not _NOT_BEFORE.search(text[: match.start()]) for match in _FALL.finditer(text))

HEALTH_STATE_UNAVAILABLE_REPLY = (
    "目前還沒有健康趨勢摘要功能，因此我暫時無法可靠整理你的近期健康狀況。"
)
TOOL_UNAVAILABLE_REPLY = "提醒功能尚未完成，這次還沒有替你建立提醒。"
ACTION_NO_TOOL_REPLY = "目前沒有可執行這項要求的工具，因此這次沒有完成動作。"
REMINDER_CANCEL_UNAVAILABLE_REPLY = "目前無法取消提醒，這次沒有變更任何提醒。"
RAG_NO_EVIDENCE_REPLY = NO_EVIDENCE_REPLY
RAG_NO_EVIDENCE_SPOKEN = NO_EVIDENCE_SPOKEN
MAX_QUOTED_QUESTION_CHARS = 30


def followup_clarification(earlier_question: str | None) -> str:
    """Asked instead of answering a follow-up that names no topic of its own, when the rewrite is off."""
    if earlier_question is None:
        return "我不確定這句是在問哪一方面，怕答錯。請把問題完整說一次，例如把病名或情況一起說進去。"
    quoted = " ".join(earlier_question.split())
    if len(quoted) > MAX_QUOTED_QUESTION_CHARS:
        quoted = quoted[: MAX_QUOTED_QUESTION_CHARS - 1] + "…"
    return f"你是接著剛剛「{quoted}」再問的嗎？我怕會錯意答錯，請把問題完整說一次，例如把病名或情況一起說進去。"


def is_followup_without_topic(text: str) -> bool:
    return is_followup_question(text) and not names_health_topic(text)


# 「可以給我一些相關解決方案嗎」 right after 「我最近有點失眠」 (2026-11-30): a request that points back at what was just
# said (相關、這個、這方面、剛剛…) or asks only for a way out names no topic of its own. It does not open with 「那…」
# or end in 「…呢」, so it was searched on its own words and got the topics list — which itself lists 失眠.
_REFERS_BACK = re.compile(
    r"相關|這個|那個|這方面|那方面|這種|那種|這樣|剛剛|剛才|前面|上面|你說的|我說的"
    r"|(?:解決|改善|處理)的?(?:方案|方法|辦法|方式)|有什麼(?:方法|辦法|建議)|怎麼(?:改善|解決|處理)"
)
# 「可以給我相關衛教知識嗎」: health information in general and nothing else — once the request words around it are
# set aside, only the 衛教／健康知識 noun is left. 「我想問一個衛教問題：老人家流感要吃什麼藥？」 is a real question.
_ASKS_HEALTH_INFORMATION = re.compile(
    r"^(?:請|可以|可不可以|能不能|能|我想|想要|想|幫我|給我|跟我|和我|再|多|說|講|聊|分享|提供|介紹|教我|聽|知道|了解"
    r"|有什麼|有沒有|一些|一點|些|點|相關|的|個)*"
    r"(?:衛教(?:知識|資訊|常識|資料)?|(?:健康|保健|醫療)(?:知識|資訊|常識|小知識))"
    r"(?:可以|能)?(?:跟我|給我)?(?:分享|說|講|介紹|聽聽|看看)?(?:一下)?(?:嗎|呢|吧|嘛)?[？?。！!\s]*$"
)


def refers_back_without_topic(text: str) -> bool:
    return bool(_REFERS_BACK.search(text)) and not names_health_topic(text)


def asks_health_information_without_topic(text: str) -> bool:
    return bool(_ASKS_HEALTH_INFORMATION.match(text.strip())) and not names_health_topic(text)


# With the rewrite off, a follow-up without a topic is turned into a full question that the person is asked to
# confirm; only a yes answers it, so a wrong rewording is never searched silently (2026-11-13).
PROPOSAL_TTL_SECONDS = 300.0
# What a question about the user's own family or habits may quote from the turns not yet organised into Memory.
MAX_EARLIER_STATEMENTS = 30
MAX_STATEMENT_CHARS = 160
PROPOSAL_DECLINED_REPLY = "好，那請把你想問的問題完整說一次。"
# The person just confirmed one specific question: the 26-topic list does not help there (2026-11-13 confirmation).
CONFIRMED_NO_EVIDENCE_REPLY = "這個問題目前的衛教資料沒有寫到，我先不回答，免得說錯。身體不舒服的話，請問醫師或藥師。"
_CONFIRMS_PROPOSAL = re.compile(
    r"^(?:對|是|嗯|沒錯|好|要|對啊|對呀|對的|是的|是啊|是呀|好啊|好的|嗯嗯|對對|對對對)"
    r"(?:[，,、\s]*(?:對|沒錯|就是這個|就是這樣|是這個|我就是要問這個|就是要問這個))?[。！!～~\s]*$"
)
_DECLINES_PROPOSAL = re.compile(r"^(?:不是|不對|不要|不用|算了|錯了|都不是)[了啦喔耶。！!～~，,\s]*$")


def proposal_question(proposal: str) -> str:
    return f"你是想問「{proposal}」嗎？是的話跟我說「對」，不是的話請把問題完整說一次。"


@dataclass(frozen=True)
class RAGRewrite:
    query: str | None
    ms: float
    # The rewriter completed and said this is not a health-education question.
    declined: bool = False


class HealthStateProvider(Protocol):
    async def summarize(self, user_text: str) -> str: ...


class PersonalizationProvider(Protocol):
    async def select(self, user_text: str) -> PersonalizationSelection: ...

    async def observe_feedback(
        self,
        user_text: str,
        *,
        decision_id: int | None = None,
    ) -> PersonalizationFeedback | None: ...

    async def mark_delivered(self, selection_id: int) -> None: ...

    async def abandon(self, selection_id: int) -> None: ...


@dataclass(frozen=True, slots=True)
class AgentExecutionResult:
    user_text: str
    status: ExecutionStatus
    route: str | None
    decision: dict[str, Any] | None
    text: str
    spoken_text: str
    model: str
    memory_count: int = 0
    sources: tuple[SearchResult, ...] = ()
    health_state_context: str | None = None
    tool_result: ToolResult | None = None
    personalization_selection: PersonalizationSelection | None = None
    personalization_feedback: PersonalizationFeedback | None = None
    personalization_error: str | None = None
    retrieval_ms: float = 0.0
    generation_ms: float = 0.0
    # Set only when the raw question found no evidence and a rewrite was tried.
    rag_rewritten_query: str | None = None
    rag_rewrite_ms: float = 0.0
    # Set when the answer check ran: its time and how many unsupported fragments it removed.
    rag_check_ms: float = 0.0
    rag_check_removed: int = 0
    rag_check_rewritten: bool = False
    rag_check_failed: bool = False
    # Chat turn that searched the corpus for a possible tip (eval/data/chat_health_tip_rule.md).
    chat_tip_searched: bool = False
    # Set when the chat advice check ran (eval/data/chat_advice_check_rule.md).
    chat_check_ms: float = 0.0
    chat_check_removed: int = 0
    chat_check_rewritten: bool = False
    chat_check_rewrite_model: str | None = None
    chat_check_failed: bool = False
    # Memory-driven care for the decision trace: ids, scores and reason codes only (app/care/service.py).
    memory_care: dict[str, Any] | None = None
    # LinUCB decision, its data sources and the previous decision's feedback, for the decision trace (2026-12-01).
    adaptive: dict[str, Any] | None = None
    # A raised care question whose delivery is confirmed by the caller after display or playback (not traced).
    care_decision: CareDecision | None = None
    # Not organised into long-term memory (a turn answered while a safety state is active; app/agent/safety_state.py).
    exclude_from_memory: bool = False
    # The short-term safety state this turn entered, followed or ended; category, phase and times only.
    safety_state: dict[str, Any] | None = None


def care_block_reason(text: str, *, tool_turn: bool = False, photo_turn: bool = False) -> str | None:
    """Why this turn is never one to start a memory-care question (app/care), or None.

    Safety and what the person is saying or asking right now come first; LinUCB and CareScore play no part here.
    """
    if tool_turn:
        return "tool_turn"
    if photo_turn:
        return "photo_conversation"
    if mentions_fall(text) or mentions_tiredness_of_living(text) or check_urgent_rules(text).triggered:
        return "safety_followup"
    if mentions_current_concern(text) or states_concern(text):
        return "current_concern"  # the person is talking about how they are now; follow that
    if mentions_loneliness(text):
        return "loneliness"
    if is_question_or_request(text) or is_memory_irrelevant_request(text):
        return "user_question_or_request"
    if requested_activity(text) is not None:
        return "user_requested_activity"
    if declines_talking(text):
        return "user_declined_now"
    return None


REMINDER_MEMORY_OPERATIONS = {"set_reminder": "create", "update_reminder": "update"}


def reminder_memory_link(result: AgentExecutionResult) -> dict[str, Any]:
    """`add_turn` keywords for a turn whose reminder tool committed, else none.

    Memory extraction uses them so an event memory follows its reminder: after
    "改成九點" the earlier "八點" memory is superseded instead of staying active.
    """
    tool = result.tool_result
    if tool is None or not tool.success or tool.tool not in REMINDER_MEMORY_OPERATIONS:
        return {}
    reminder_id = tool.data.get("reminder_id")
    if type(reminder_id) is not int:
        return {}
    return {"reminder_id": reminder_id, "reminder_operation": REMINDER_MEMORY_OPERATIONS[tool.tool]}


def _without_cited_sentences(text: str) -> str:
    """Drop the sentences that carry a citation (and a trailing source line); the rest is ordinary chat."""
    kept = [s for s in re.findall(r"[^。！？\n]*[。！？]?\n?", text)
            if s.strip() and not has_citation(s) and not s.strip().startswith(("參考來源", "資料來源"))]
    return "".join(kept).strip()


class AgentExecutionError(RuntimeError):
    """The supplied plan is invalid or a selected capability failed."""


class AgentResponseCancelled(AgentExecutionError):
    """The caller cancelled this assistant turn while its reply was streaming."""


class AgentExecutor:
    """Run selected capabilities and give their results to one final LLM call."""

    def __init__(
        self,
        *,
        llm: LLMProvider,
        memory_store: MemoryStore | None = None,
        rag_retriever: RAGRetriever | None = None,
        health_state_provider: HealthStateProvider | None = None,
        personalization_provider: PersonalizationProvider | None = None,
        tools: dict[str, ToolHandler] | None = None,
        conversation_history: ConversationHistory | None = None,
        max_history_messages: int = 12,
        memory_token_budget: int = DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
        rag_limit: int = DEFAULT_MAX_CHUNKS,
        rag_min_cosine_similarity: float | None = DEFAULT_MIN_COSINE_SIMILARITY,
        life_story_retriever: MemorySemanticRetriever | None = None,
        life_story_limit: int = DEFAULT_LIFE_STORY_LIMIT,
        rag_query_rewriter: RAGQueryRewriter | None = None,
        rag_answer_check: RAGAnswerCheck | None = None,
        rag_answer_rewrite: bool = False,
        chat_health_tips: bool = False,
        chat_advice_check: RAGAnswerCheck | None = None,
        health_question_judge: HealthQuestionJudge | None = None,
        health_question_proposer: RAGQueryRewriter | None = None,
        loneliness_judge: LonelinessJudge | None = None,
        memory_care: MemoryCareService | None = None,
        context_signals: Any | None = None,
        safety_state_store: safety_states.SafetyStateStore | None = None,
    ) -> None:
        if memory_token_budget < 1:
            raise ValueError("memory_token_budget must be at least 1")
        if rag_limit < 1:
            raise ValueError("rag_limit must be at least 1")
        if life_story_limit < 1:
            raise ValueError("life_story_limit must be at least 1")
        if max_history_messages < 0:
            raise ValueError("max_history_messages cannot be negative")
        self.llm = llm
        self.memory_store = memory_store if memory_store is not None else MemoryStore()
        self.rag_retriever = rag_retriever
        self.health_state_provider = health_state_provider
        self.personalization_provider = personalization_provider
        self.tools = dict(tools or {})
        self.conversation_history = conversation_history
        self.max_history_messages = max_history_messages
        self.memory_token_budget = memory_token_budget
        self.rag_limit = rag_limit
        self.rag_min_cosine_similarity = rag_min_cosine_similarity
        self.life_story_retriever = life_story_retriever
        self.life_story_limit = life_story_limit
        self.rag_query_rewriter = rag_query_rewriter
        self.rag_answer_check = rag_answer_check
        self.rag_answer_rewrite = rag_answer_rewrite
        self.chat_health_tips = chat_health_tips
        self.chat_advice_check = chat_advice_check
        self.health_question_judge = health_question_judge
        self.health_question_proposer = health_question_proposer
        self._proposed_question: tuple[str, float] | None = None
        self.loneliness_judge = loneliness_judge
        self._loneliness_prefetch: tuple[str, asyncio.Task] | None = None
        self.memory_care = memory_care
        self._turn_care: tuple[dict[str, Any] | None, CareDecision, str | None] | None = None
        # VoCare's per-turn context signals (app/personalization/wellbeing.TurnContextSignals), if any.
        self.context_signals = context_signals
        self._turn_wellbeing: Any = None
        self._turn_timings: dict[str, float] = {}
        # Short-term safety state (2026-12-02): None turns it off (tests, callers without a store).
        self.safety_state_store = safety_state_store
        self._turn_safety: safety_states.SafetyState | None = None
        # Strategy feedback is tied to the reply that carried the decision, not only to time (2026-12-02): the
        # decision this executor delivered and the turn it was delivered in. Only the very next turn may answer it.
        self._turn_index = 0
        self._delivered_decision: tuple[int, int] | None = None
        self._expected_decision: int | None = None

    def begin_turn(self, user_text: str) -> None:
        """Start the loneliness judgement beside the planner; `execute` uses it only on a plain chat turn."""
        text = user_text.strip()
        self._discard_loneliness_prefetch()
        if self.loneliness_judge is None or not worth_judging(text):
            return
        if not loneliness_module.USE_CONTEXTUAL_LONELINESS and mentions_loneliness(text):
            return
        if check_urgent_rules(text).triggered:
            return  # a turn the local rules block makes no cloud call at all
        history = list(self.conversation_history.turns) if self.conversation_history is not None else []
        task = asyncio.get_running_loop().create_task(
            asyncio.to_thread(self.loneliness_judge, text, history), name="agent-loneliness")
        task.add_done_callback(lambda done: done.cancelled() or done.exception())
        self._loneliness_prefetch = (text, task)

    def _discard_loneliness_prefetch(self) -> None:
        self._loneliness_prefetch = None  # a running call finishes on its own; its answer is not used

    async def _is_lonely(self, text: str) -> bool:
        fallback = mentions_loneliness(text)
        if fallback and not loneliness_module.USE_CONTEXTUAL_LONELINESS:
            return True
        prefetch, self._loneliness_prefetch = self._loneliness_prefetch, None
        try:
            if prefetch is not None and prefetch[0] == text:
                answer = await prefetch[1]
            elif self.loneliness_judge is not None and worth_judging(text):
                history = list(self.conversation_history.turns) if self.conversation_history is not None else []
                answer = await asyncio.to_thread(self.loneliness_judge, text, history)
            else:
                answer = None
            return answer if isinstance(answer, bool) else fallback
        except Exception:
            logger.warning("Loneliness judgement failed; using the word list only")
        return fallback

    async def execute(self, user_text: str, plan: dict[str, Any], **options: Any) -> AgentExecutionResult:
        """Execute exactly the capabilities selected by a validated plan.

        Every result of a turn that consulted memory care carries its trace, including the early ones (a tool's
        own confirmation, a no-evidence reply), so the decision trace shows why care was not raised there.
        """
        self._turn_care, self._turn_wellbeing, self._turn_timings = None, None, {}
        self._turn_index += 1
        delivered, self._delivered_decision = self._delivered_decision, None
        self._expected_decision = (delivered[0] if delivered is not None and delivered[1] == self._turn_index - 1
                                   else None)
        self._turn_safety = None
        try:
            result = await self._execute(user_text, plan, **options)
            if result.memory_care is None and self._turn_care is not None:
                feedback, care, route = self._turn_care
                result = dataclass_replace(result, memory_care=self._care_trace(
                    care, feedback, route=route, memory_rows=(), selection=None))
            if result.adaptive is None and result.status != "blocked_by_safety":
                result = dataclass_replace(result, adaptive=self._adaptive_trace(route=result.route, selection=None))
            if self._turn_safety is not None and result.status != "blocked_by_safety" and result.safety_state is None:
                result = self._with_safety_state(result, self._turn_safety)
            if result.safety_state is not None and result.status != "blocked_by_safety":
                # Not streamed (see _execute): a streaming caller still hears the whole reply.
                handler = options.get("on_text_chunk")
                if handler is not None:
                    pending = handler(result.spoken_text)
                    if inspect.isawaitable(pending):
                        await pending
            return result
        finally:
            self._turn_care = None
            self._turn_safety = None

    def _with_safety_state(self, result: AgentExecutionResult, state: safety_states.SafetyState) -> AgentExecutionResult:
        """A reply given while a safety state is active: no claim that anyone was called, the fixed reminder, kept
        out of long-term memory, and the state in the decision trace."""
        text, removed = safety_states.without_false_action_claims(result.text)
        if not text:
            text = safety_states.followup_reply("acknowledged", state) or safety_states.reminder(state)
        text = safety_states.with_reminder(text, state)
        trace = {**state.trace(action="answered_with_reminder"), "false_claims_removed": removed}
        adaptive = dict(result.adaptive or {})
        adaptive.update(linucb=None, linucb_skipped_reason="safety_state_active", feedback=None, safety_state=trace)
        return dataclass_replace(result, text=text, spoken_text=build_spoken_text(text), exclude_from_memory=True,
                                 safety_state=trace, adaptive=adaptive)

    async def _enter_safety_state(self, safety: dict[str, Any]) -> dict[str, Any] | None:
        store = self.safety_state_store
        if store is None:
            return None
        try:
            state = await asyncio.to_thread(store.enter, safety_states.safety_category(safety),
                                            str(safety.get("severity") or "urgent"), now=datetime.now().astimezone())
        except Exception as exc:  # never in the way of the safety reply
            logger.warning("Safety state was not recorded (%s)", type(exc).__name__)
            return None
        return state.trace(action="entered")

    async def _active_safety_state(self) -> safety_states.SafetyState | None:
        store = self.safety_state_store
        if store is None:
            return None
        try:
            state = await asyncio.to_thread(store.load)
        except Exception as exc:
            logger.warning("Safety state could not be read (%s); answering as usual", type(exc).__name__)
            return None
        return state if state is not None and state.active else None

    async def _follow_blocked_turn(self, text: str) -> AgentExecutionResult | None:
        """A sentence stopped while a safety state is active, though it names no warning of its own.

        Found on the real stack (2026-12-02): the Safety Gate joins a sentence with the ones before it, and the planner
        model reads the safety follow-ups in the conversation, so 「嗯」「救護人員已經到了」「我現在沒有不舒服」 were
        stopped again and answered with the first emergency message: no way out could ever be reached. When the
        sentence alone triggers no rule, it is the emergency already being followed, and the state answers it (an
        acknowledgement, help called, a refusal of help, improvement or a way out). Anything else stays stopped.
        """
        state = await self._active_safety_state()
        if state is None or check_urgent_rules(text).triggered:
            return None  # a warning in this very sentence: the Safety Gate's reply, and the state is refreshed
        if safety_states.classify_followup(text, state) == "other":
            return None
        return await self._answer_in_safety_state(text, state, route=None, decision=None)

    async def _answer_in_safety_state(
        self, text: str, state: safety_states.SafetyState, *, route: str | None, decision: dict[str, Any] | None,
    ) -> AgentExecutionResult | None:
        """A fixed reply when the sentence acknowledges, refuses help, reports help called or a way out; None when it
        is answered as usual (under the state's limits)."""
        kind = safety_states.classify_followup(text, state)
        reply = safety_states.followup_reply(kind, state)
        if reply is None:
            return None
        now = datetime.now().astimezone()
        exit_reason = safety_states.EXIT_KINDS.get(kind)
        updated = None
        try:
            if exit_reason is not None:
                updated = await asyncio.to_thread(self.safety_state_store.resolve, exit_reason, now=now)
            else:
                updated = await asyncio.to_thread(self.safety_state_store.note_followup, now=now)
        except Exception as exc:
            logger.warning("Safety state was not updated (%s)", type(exc).__name__)
        if exit_reason is not None:
            # Whatever strategy was open before the event stays closed without learning when it ends.
            close_pending = getattr(self.personalization_provider, "close_pending_for_safety", None)
            if callable(close_pending):
                try:
                    await close_pending()
                except Exception:
                    pass
        trace = (updated or state).trace(action=kind)
        adaptive = self._adaptive_trace(route=route, selection=None) or {}
        adaptive.update(linucb=None, linucb_skipped_reason="safety_state_active", feedback=None, safety_state=trace)
        return AgentExecutionResult(
            user_text=text, status="completed", route=route, decision=decision, text=reply, spoken_text=reply,
            model="safety-state", exclude_from_memory=True, safety_state=trace, adaptive=adaptive,
            memory_care=None if self.memory_care is None else {
                "safety": {"blocked_by_safety": False, "safety_state_active": True},
                "decision": {"triggered": False, "reason": "safety_state_active"},
            },
        )

    def _wellbeing(self) -> Any:
        if self._turn_wellbeing is None and self.context_signals is not None:
            try:
                self._turn_wellbeing = self.context_signals.features()
            except Exception:
                logger.warning("Context signals unusable this turn; wellbeing features are zero")
        return self._turn_wellbeing

    def _adaptive_trace(self, *, route: str | None, selection: PersonalizationSelection | None) -> dict[str, Any] | None:
        """This turn's LinUCB decision (when one was made), its data sources and the previous decision's feedback.

        Built from what actually ran; ids, numbers and reason codes only."""
        provider = self.personalization_provider
        if provider is None:
            return None
        decision = getattr(provider, "last_decision", None)
        if selection is None or not isinstance(decision, dict) or decision.get("decision_id") != selection.selection_id:
            decision = None
        wellbeing = self._wellbeing()
        quality = getattr(wellbeing, "quality", None) or {"status": "no_signals"}
        return {
            "simulated": False,
            "route": route,
            "linucb": decision,
            "linucb_skipped_reason": None if decision is not None else (
                "not_chat_route" if route != "chat" else "no_selection"),
            "data_sources": quality,
            "feedback": getattr(provider, "last_feedback", None),
            "timings_ms": dict(self._turn_timings),
        }

    async def _execute(
        self,
        user_text: str,
        plan: dict[str, Any],
        *,
        defer_personalization_delivery: bool = False,
        on_text_chunk: TextChunkHandler | None = None,
        should_stop: Callable[[], bool] | None = None,
        on_selection: Callable[[PersonalizationSelection], None] | None = None,
        on_llm_start: LifecycleHandler | None = None,
        on_llm_done: LifecycleHandler | None = None,
        photo_context: PhotoContext | None = None,
    ) -> AgentExecutionResult:
        text = user_text.strip()
        if not text:
            raise AgentExecutionError("user_text cannot be blank")
        # A proposed question is answered by the very next sentence or not at all.
        proposal = self._take_proposed_question()

        status = plan.get("status")
        if status == "blocked_by_safety":
            followed = await self._follow_blocked_turn(text)
            if followed is not None:
                return followed
            safety = plan.get("safety") or {}
            message = str(safety.get("user_message") or "請先尋求身邊的人協助。")
            # The strategy suggested before an emergency gets no feedback from it, nor from the sentence after it
            # (「好」 to 「請立即撥打 119」 is not accepting a walk; found 2026-12-02). Closed without learning.
            close_pending = getattr(self.personalization_provider, "close_pending_for_safety", None)
            if callable(close_pending):
                try:
                    await close_pending()
                except Exception:  # never in the way of the safety reply
                    pass
            # The emergency stays in force for the turns after it until a stated way out (app/agent/safety_state.py).
            entered = await self._enter_safety_state(safety)
            return AgentExecutionResult(
                safety_state=entered,
                user_text=text,
                status="blocked_by_safety",
                route=None,
                decision=None,
                text=message,
                spoken_text=message,
                model="safety-gate",
                # The safety reply is fixed; memory care is not consulted and LinUCB does not choose.
                memory_care=None if self.memory_care is None else {
                    "safety": {"blocked_by_safety": True},
                    "decision": {"triggered": False, "reason": "safety_first"},
                },
            )
        if status != "ready":
            raise AgentExecutionError("Agent plan status must be ready or blocked_by_safety")

        route = plan.get("route")
        decision = plan.get("decision")
        if not isinstance(route, str) or not isinstance(decision, dict):
            raise AgentExecutionError("Ready plan must contain route and decision")
        self._validate_decision(decision, route)
        if decision["tool"] not in (None, "cancel_reminder") and is_reminder_cancel_request(text):
            raise AgentExecutionError("A reminder cancellation may only select the cancel tool")
        state = await self._active_safety_state()
        if state is not None:
            answered = await self._answer_in_safety_state(text, state, route=route, decision=decision)
            if answered is not None:
                return answered
            self._turn_safety = state  # answered as usual, under the limits below
        # The question searched and answered; differs from what was said only after a confirmed proposal.
        question = text
        if proposal is not None and decision["tool"] is None and photo_context is None:
            if _CONFIRMS_PROPOSAL.match(text):
                question, route = proposal, "health_education"
                decision = {"use_memory": False, "use_health_state": False, "use_rag": True, "tool": None,
                            "reason": f"使用者確認要問「{proposal}」"}
            elif _DECLINES_PROPOSAL.match(text):
                return AgentExecutionResult(
                    user_text=text, status="completed", route=route, decision=decision,
                    text=PROPOSAL_DECLINED_REPLY, spoken_text=PROPOSAL_DECLINED_REPLY, model="none",
                )

        personalization_feedback: PersonalizationFeedback | None = None
        personalization_selection: PersonalizationSelection | None = None
        personalization_error: str | None = None
        if self.personalization_provider is not None and self._turn_safety is None:
            try:
                # Only the decision the previous reply carried may be answered; any other open one is closed.
                personalization_feedback = (
                    await self.personalization_provider.observe_feedback(text, decision_id=self._expected_decision)
                )
            except Exception as exc:
                personalization_error = f"feedback update failed: {exc}"

        # A standalone public task may be routed to chat. Apply relevance
        # before providers run, including sources derived from private memory.
        public_task = is_memory_irrelevant_request(question)
        if public_task and (decision["use_memory"] or decision["use_health_state"]):
            decision = {**decision, "use_memory": False, "use_health_state": False}
        use_memory = decision["use_memory"]
        use_health_state = decision["use_health_state"]
        use_rag = decision["use_rag"]
        tool_name = decision["tool"]

        if use_health_state and self.health_state_provider is None:
            return self._unavailable_result(
                text,
                route,
                decision,
                HEALTH_STATE_UNAVAILABLE_REPLY,
            )
        if tool_name is not None and tool_name not in self.tools:
            return self._unavailable_result(
                text,
                route,
                decision,
                REMINDER_CANCEL_UNAVAILABLE_REPLY if tool_name == "cancel_reminder" else TOOL_UNAVAILABLE_REPLY,
            )
        if route == "action" and tool_name is None:
            unavailable_reply = (
                REMINDER_CANCEL_UNAVAILABLE_REPLY
                if is_reminder_cancel_request(text)
                else ACTION_NO_TOOL_REPLY
            )
            return self._unavailable_result(
                text,
                route,
                decision,
                unavailable_reply,
            )
        if use_rag and self.rag_retriever is None:
            raise AgentExecutionError("Decision requires RAG, but no RAGRetriever was provided")
        earlier_turns = self.conversation_history.turns if self.conversation_history is not None else []
        if (route == "chat" and tool_name is None and photo_context is None and self._turn_safety is None
                and asks_for_joke(text, earlier_turns)):
            message = joke_reply(earlier_turns)
            return AgentExecutionResult(user_text=text, status="completed", route=route, decision=decision,
                                        text=message, spoken_text=message, model="joke-list")
        care_started = time.perf_counter()
        # While a safety state is active, memory care neither reads an answer nor asks.
        care_feedback, care = (None, None) if self._turn_safety is not None else await self._observe_and_evaluate_care(
            text, route=route, tool_name=tool_name, photo_context=photo_context, earlier_turns=earlier_turns,
        )
        if care is not None:
            self._turn_care = (care_feedback, care, route)
            self._turn_timings["care"] = round((time.perf_counter() - care_started) * 1000, 2)
        if self.personalization_provider is not None and route == "chat" and not public_task and self._turn_safety is None:
            try:
                select_with_care = getattr(self.personalization_provider, "select_with_care", None)
                if callable(select_with_care) and (care is not None or self.context_signals is not None):
                    personalization_selection = await select_with_care(
                        text, care_need=care.care_need if care is not None else 0.0,
                        care_receptivity=care.receptivity if care is not None and care.candidates else 0.0,
                        care_triggered=bool(care is not None and care.triggered),
                        wellbeing=self._wellbeing(),
                    )
                else:
                    personalization_selection = await self.personalization_provider.select(
                        text
                    )
                if on_selection is not None:
                    # Reported as soon as it exists so a caller that cancels this
                    # turn can still abandon the selection from a live task.
                    on_selection(personalization_selection)
            except Exception as exc:
                message = f"strategy selection failed: {exc}"
                personalization_error = (
                    f"{personalization_error}; {message}"
                    if personalization_error
                    else message
                )

        memory_rows, memory_context = ([], None)
        rag_results: list[SearchResult] = []
        retrieval_ms = 0.0
        rag_rewrite: RAGRewrite | None = None
        health_context: str | None = None
        tool_result: ToolResult | None = None
        tasks: dict[str, asyncio.Task] = {}
        if use_memory:
            tasks["memory"] = asyncio.create_task(
                self._load_memory(text, photo_id=photo_context.photo_id) if photo_context is not None
                else self._load_memory(text), name="agent-memory"
            )
        chat_tip = (
            self.chat_health_tips and route == "chat" and not use_rag and tool_name is None
            and photo_context is None and self.rag_retriever is not None
        )
        if use_rag or chat_tip:
            tasks["rag"] = asyncio.create_task(
                self._retrieve_rag(question), name="agent-rag"
            )
        if use_health_state:
            tasks["health_state"] = asyncio.create_task(
                self._load_health_state(text), name="agent-health-state"
            )
        if tool_name is not None:
            tasks["tool"] = asyncio.create_task(
                self._execute_tool(tool_name, text), name="agent-tool"
            )

        try:
            values = await asyncio.gather(*tasks.values())
        except Exception as exc:
            for task in tasks.values():
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks.values(), return_exceptions=True)
            await self._abandon_personalization(personalization_selection)
            raise AgentExecutionError(f"Selected capability failed: {exc}") from exc

        outputs = dict(zip(tasks, values, strict=True))
        if "memory" in outputs:
            memory_rows, memory_context = outputs["memory"]
        if "rag" in outputs:
            rag_results, retrieval_ms, rag_rewrite = outputs["rag"]
            rag_results = list(prepare_rag_context(rag_results).sources)
        rewrite_fields = (
            {"rag_rewritten_query": rag_rewrite.query, "rag_rewrite_ms": rag_rewrite.ms}
            if rag_rewrite is not None else {}
        )
        if "health_state" in outputs:
            health_context = outputs["health_state"]
        if "tool" in outputs:
            tool_result = outputs["tool"]

        if tool_result is not None and not tool_result.success:
            return AgentExecutionResult(
                user_text=text,
                status="tool_failed",
                route=route,
                decision=decision,
                text=tool_result.message,
                spoken_text=tool_result.message,
                model="none",
                memory_count=len(memory_rows),
                sources=tuple(rag_results),
                health_state_context=health_context,
                tool_result=tool_result,
                retrieval_ms=retrieval_ms,
                **rewrite_fields,
            )

        if use_rag and not rag_results and tool_result is None and await self._is_everyday_question(question, rag_rewrite):
            # Everyday questions ("明天去市場要買什麼菜好呢？") are sometimes planned as health
            # education, found nothing and got the no-evidence reply (about one in five after
            # health and reminder turns, 2026-11-11). When the rewriter or the judge says the
            # sentence is not a health question, answer it as chat: no passages, the
            # no-health-advice instruction and the chat check all apply.
            route, use_rag = "chat", False
            decision = {**decision, "use_rag": False,
                        "reason": f"{decision.get('reason', '')}（查無衛教資料，且不是衛教問題，改以一般聊天回覆）".strip()}
        if (use_rag and route == "health_education" and self.rag_query_rewriter is None and photo_context is None
                and tool_result is None and self._earlier_user_turns()
                and (is_followup_without_topic(question)
                     or (question == text and refers_back_without_topic(question))
                     or (not rag_results and question == text and is_followup_question(question)))):
            # With the rewrite off, "那多久要回診？" is searched on its own words. Of the 12 DEV follow-ups, 7 got the
            # topics list; of the 5 answered, the two without a topic word came from a general caregiving page and,
            # after a denture question, from the late-life depression page (2026-11-13).
            # A follow-up that does name a topic but finds nothing is offered as a full question too: after a
            # blood-pressure diet answer 「那運動呢？」 got the topics list, which itself offers 運動 (2026-11-17).
            # So is a request that points back without a topic: 「我最近有點失眠」 then 「可以給我一些相關解決方案嗎」
            # (2026-11-30).
            proposed = await self._propose_question(question)
            spoken = None
            if proposed:
                self._proposed_question = (proposed, time.monotonic())
                message = proposal_question(proposed)
            elif asks_health_information_without_topic(question):
                message, spoken = HEALTH_TOPICS_MENU_REPLY, HEALTH_TOPICS_MENU_SPOKEN
            else:
                message = followup_clarification(self._earlier_question())
            return AgentExecutionResult(
                user_text=text, status="no_evidence", route=route, decision=decision, text=message,
                spoken_text=spoken or message, model="none", memory_count=len(memory_rows), retrieval_ms=retrieval_ms,
            )
        if use_rag and not rag_results and question == text and asks_health_information_without_topic(question):
            # 「可以給我相關衛教知識嗎」 with nothing earlier to go on: ask which topic, instead of 「沒有這個問題的資訊」.
            return AgentExecutionResult(
                user_text=text, status="no_evidence", route=route, decision=decision, text=HEALTH_TOPICS_MENU_REPLY,
                spoken_text=HEALTH_TOPICS_MENU_SPOKEN, model="none", memory_count=len(memory_rows),
                retrieval_ms=retrieval_ms, **rewrite_fields,
            )
        if use_rag and not rag_results:
            return AgentExecutionResult(
                user_text=text,
                status="no_evidence",
                route=route,
                decision=decision,
                text=RAG_NO_EVIDENCE_REPLY if question == text else CONFIRMED_NO_EVIDENCE_REPLY,
                spoken_text=RAG_NO_EVIDENCE_SPOKEN if question == text else CONFIRMED_NO_EVIDENCE_REPLY,
                model="none",
                memory_count=len(memory_rows),
                retrieval_ms=retrieval_ms,
                **rewrite_fields,
            )

        if tool_result is not None and tool_result.success and tool_result.final:
            # The tool already produced the exact confirmation from what it
            # committed. Asking the LLM to restate it failed 19/20 on real Groq
            # when history contained an earlier "not yet created" reply: the
            # model either tried to call the tool itself (HTTP 400
            # tool_use_failed) or announced a time the user had only asked for.
            await self._abandon_personalization(personalization_selection)
            return AgentExecutionResult(
                user_text=text,
                status="completed",
                route=route,
                decision=decision,
                text=tool_result.message,
                spoken_text=tool_result.message,
                model="tool-confirmation",
                memory_count=len(memory_rows),
                sources=tuple(rag_results),
                health_state_context=health_context,
                tool_result=tool_result,
                personalization_feedback=personalization_feedback,
                personalization_error=personalization_error,
                retrieval_ms=retrieval_ms,
                **rewrite_fields,
            )

        # Computed once: the reply and its check must see the same clock.
        time_context = current_time_context() if route == "chat" and asks_current_time(text) else None
        lonely = route == "chat" and photo_context is None and not rag_results and await self._is_lonely(text)
        if care is not None and care.triggered and (lonely or rag_results):
            # Loneliness has its own instruction, and a health tip is already one addition to the reply.
            care.triggered, care.reason = False, ("loneliness" if lonely else "health_tip_turn")
        care_instruction = care.instruction if care is not None and care.triggered else None
        reply_photo_context = None if public_task else photo_context
        earlier_statements = (await self._unorganised_statements()
                              if not public_task and route in ("chat", "health_state") and photo_context is None
                              and asks_personal_recall(text) else [])
        messages = self._build_messages(
            question,
            route=route,
            decision=decision,
            memory_context=memory_context,
            rag_results=rag_results,
            health_state_context=health_context,
            tool_result=tool_result,
            personalization_selection=personalization_selection,
            history_turns=(
                self.conversation_history.turns[-self.max_history_messages :]
                if not public_task and self.conversation_history is not None
                and self.max_history_messages > 0
                else []
            ),
            photo_context=reply_photo_context,
            rag_query=rag_rewrite.query if rag_rewrite is not None and rag_results else None,
            chat_tip=chat_tip,
            time_context=time_context,
            lonely=lonely,
            earlier_statements=earlier_statements,
            care_instruction=care_instruction,
            safety_instruction=safety_states.instruction(self._turn_safety) if self._turn_safety is not None else None,
        )
        # This boundary is later than Agent planning: selected context providers
        # have completed and the final response request can now begin. Keeping
        # it inside the executor prevents an evaluator from accidentally folding
        # Memory/RAG/tool preparation into Final LLM time.
        await self._notify_lifecycle(on_llm_start)
        # A chat reply stays buffered whether it uses a grounded tip or needs
        # the no-passages chat check after an unused/removed tip is discarded.
        check_chat = route == "chat" and self.chat_advice_check is not None
        try:
            if on_text_chunk is not None and not rag_results and not check_chat and self._turn_safety is None and isinstance(
                self.llm, StreamingLLMProvider
            ):
                reply = await self._generate_streaming(
                    messages,
                    on_text_chunk,
                    should_stop=should_stop,
                )
            else:
                reply = await self.llm.generate(messages)
        except LLMError as exc:
            if not (
                tool_result is not None
                and tool_result.success
                and on_text_chunk is None
            ):
                await self._abandon_personalization(personalization_selection)
                raise
            # The action is already committed. Failing the whole turn would
            # leave the user hearing an error about something that did happen,
            # so speak the tool's own result instead.
            reply = LLMReply(
                text=tool_result.message,
                model="tool-result-fallback",
                processing_ms=0.0,
            )
            fallback = f"final LLM failed after a committed tool, spoke its result: {exc}"
            personalization_error = (
                f"{personalization_error}; {fallback}" if personalization_error else fallback
            )
        except BaseException:
            await self._abandon_personalization(personalization_selection)
            raise
        await self._notify_lifecycle(on_llm_done)
        display_text = reply.text.strip()
        check_fields: dict[str, Any] = {"chat_tip_searched": True} if chat_tip else {}
        if chat_tip and rag_results and not has_citation(display_text):
            # The reply did not use the passages: ordinary chat, no sources shown, nothing to check.
            rag_results = []
        if rag_results:
            check_started = time.perf_counter()
            try:
                if self.rag_answer_check is not None and not chat_tip:
                    display_text = drop_unknown_citations(display_text, len(rag_results))
                display_text = ensure_visual_citations(display_text, source_count=len(rag_results))
                if self.rag_answer_check is not None:
                    # A chat tip is one sentence after the reply: delete what is unsupported, never rewrite.
                    display_text, fields = await self._check_answer(
                        question, rag_results, display_text, None if chat_tip else messages, chat_tip=chat_tip,
                        question_context=rag_rewrite.query if rag_rewrite is not None else None,
                    )
                    check_fields.update(fields)
                    if chat_tip and not has_citation(display_text):
                        rag_results = []  # the check removed the tip: no source to show
            except ReplyCheckError:
                display_text, rag_results = REPLY_CHECK_UNAVAILABLE_REPLY, []
                check_fields.update(rag_check_failed=True,
                                    rag_check_ms=(time.perf_counter() - check_started) * 1000)
            except InvalidCitationError:
                if chat_tip:
                    # A tip citing a passage that was not retrieved: keep the chat part only.
                    display_text, rag_results = _without_cited_sentences(display_text), []
                else:
                    await self._abandon_personalization(personalization_selection)
                    return AgentExecutionResult(
                        user_text=text, status="no_evidence", route=route, decision=decision,
                        text=CITATION_UNVERIFIED_REPLY, spoken_text=CITATION_UNVERIFIED_REPLY,
                        model=reply.model, sources=tuple(rag_results), memory_count=len(memory_rows),
                        retrieval_ms=retrieval_ms, generation_ms=reply.processing_ms, **rewrite_fields,
                    )
        if check_chat and not rag_results and not check_fields.get("rag_check_failed"):
            check_started = time.perf_counter()
            try:
                background = [time_context] if time_context else []
                if lonely:
                    background.append(LONELY_TURN_NOTE)
                elif photo_context is None:
                    background.append(NOT_LONELY_TURN_NOTE)
                if memory_context:
                    background.append("提供的使用者記憶（保留原有確認狀態）：\n" + memory_context)
                if care_instruction and care is not None and care.hint:
                    background.append("本輪可以關心的使用者記憶（回覆問起它是允許的）：\n" + care.hint)
                if messages[1:-1]:
                    background.append("先前對話：\n" + json.dumps(messages[1:-1], ensure_ascii=False))
                if earlier_statements:
                    background.append("這次對話較早時使用者說過的話：\n" + "\n".join(f"- {said}" for said in earlier_statements))
                check_context = (
                    reply_photo_context.check_context(text, memory_context=memory_context or "", history_turns=messages[1:-1])
                    if reply_photo_context is not None else "\n\n".join(background)
                )
                display_text, fields = await self._check_chat_reply(
                    text, display_text, messages, background=check_context,
                )
                check_fields.update(fields)
            except ReplyCheckError:
                display_text = REPLY_CHECK_UNAVAILABLE_REPLY
                check_fields.update(chat_check_failed=True,
                                    chat_check_ms=(time.perf_counter() - check_started) * 1000)
        if (rag_results and not chat_tip and display_text not in (RAG_CHECK_EMPTY_REPLY, REPLY_CHECK_UNAVAILABLE_REPLY)
                and is_no_information_answer(display_text)):
            # The passages were found but do not answer this question: say so the usual way, with the
            # topics list, instead of showing sources under "資料沒有提到".
            await self._abandon_personalization(personalization_selection)
            return AgentExecutionResult(
                user_text=text, status="no_evidence", route=route, decision=decision,
                text=RAG_NO_EVIDENCE_REPLY if question == text else CONFIRMED_NO_EVIDENCE_REPLY,
                spoken_text=RAG_NO_EVIDENCE_SPOKEN if question == text else CONFIRMED_NO_EVIDENCE_REPLY, model=reply.model,
                memory_count=len(memory_rows), retrieval_ms=retrieval_ms, generation_ms=reply.processing_ms,
                **rewrite_fields, **check_fields,
            )
        # After the no-information test, which must see a model-written citation line as citations in the body.
        display_text = to_traditional(as_one_paragraph(display_text))
        check_failed = bool(check_fields.get("rag_check_failed") or check_fields.get("chat_check_failed"))
        if check_failed:
            await self._abandon_personalization(personalization_selection)
            personalization_selection = None
        # After the checks, so delivery is judged on the text that is actually shown and spoken.
        if personalization_selection is not None and not defer_personalization_delivery:
            delivery_error = await self.finalize_personalization(
                personalization_selection,
                display_text,
                delivered=True,
            )
            if delivery_error:
                personalization_error = (
                    f"{personalization_error}; {delivery_error}"
                    if personalization_error
                    else delivery_error
                )
        if route == "chat" and not check_failed and mentions_tiredness_of_living(text) and "1925" not in display_text:
            # Fixed text after the checked reply, so it is shown and spoken exactly as written.
            display_text = f"{display_text}{SELF_HARM_FOLLOW_UP}"
        pending_care = None
        if care is not None and care.triggered and not check_failed and care.candidate is not None:
            from app.care.service import asks_about, care_question, with_care_question
            if not asks_about(care.candidate, display_text):
                # Phase 8.2: the model sometimes answers but asks something else (2026-12-01 E2E: twice for a low-mood
                # memory). The fixed care question then replaces the reply's closing question, after the checks,
                # so the reply still asks one question and the care question is shown exactly as written.
                display_text = with_care_question(display_text, care_question(care.candidate, self._care_now()))
                care.fallback_question = True
        if care is not None and care.triggered and not check_failed and self.memory_care is not None:
            if defer_personalization_delivery:
                pending_care = care  # counted only once the caller has shown or played the reply (finalize_care)
            else:
                await asyncio.to_thread(self.memory_care.mark_delivered, care, display_text, now=self._care_now())
        return AgentExecutionResult(
            user_text=text,
            status="capability_unavailable" if check_failed else "completed",
            route=route,
            decision=decision,
            text=display_text,
            spoken_text=build_spoken_text(display_text),
            model=check_fields.get("chat_check_rewrite_model") or reply.model,
            memory_count=len(memory_rows),
            sources=tuple(rag_results),
            health_state_context=health_context,
            tool_result=tool_result,
            personalization_selection=personalization_selection,
            personalization_feedback=personalization_feedback,
            personalization_error=personalization_error,
            retrieval_ms=retrieval_ms,
            **rewrite_fields,
            **check_fields,
            generation_ms=reply.processing_ms,
            memory_care=self._care_trace(care, care_feedback, route=route, memory_rows=memory_rows,
                                         selection=personalization_selection),
            adaptive=self._adaptive_trace(route=route, selection=personalization_selection),
            care_decision=pending_care,
        )

    async def finalize_care(self, result: AgentExecutionResult | None, *, delivered: bool) -> bool:
        """Count a raised care question only after the reply was shown or played in full.

        A barge-in, a failed display or a cancelled turn leaves it uncounted, so the question can come again later.
        The decision trace's `delivered` is updated in place (the recorder holds the same dict).
        """
        care = getattr(result, "care_decision", None) if result is not None else None
        if care is None or self.memory_care is None:
            return False
        counted = False
        if delivered:
            counted = await asyncio.to_thread(self.memory_care.mark_delivered, care, result.text, now=self._care_now())
        else:
            care.delivered = False
        trace = result.memory_care
        if isinstance(trace, dict) and isinstance(trace.get("decision"), dict):
            trace["decision"]["delivered"] = bool(counted)
            trace["decision"]["delivery_confirmed_after_display"] = True
        return counted

    def _care_now(self) -> datetime:
        provider = getattr(self.memory_care, "now_provider", None)
        return provider() if callable(provider) else datetime.now().astimezone()

    async def _observe_and_evaluate_care(
        self, text: str, *, route: str, tool_name: str | None, photo_context: PhotoContext | None,
        earlier_turns: Sequence[dict[str, Any]],
    ) -> tuple[dict[str, Any] | None, CareDecision | None]:
        """Memory-driven care: first what this sentence answers, then whether one remembered concern is raised.

        Runs only inside a conversation the person started; never decides anything about safety.
        """
        if self.memory_care is None:
            return None, None
        care_service = self.memory_care
        now = self._care_now()
        blocked = care_block_reason(text, tool_turn=tool_name is not None, photo_turn=photo_context is not None)
        opening = not any(turn.get("role") == "user" for turn in earlier_turns)
        wellbeing = self._wellbeing()

        def run() -> tuple[dict[str, Any] | None, CareDecision]:
            try:
                feedback = care_service.observe(text, now=now)
            except Exception as exc:
                logger.warning("Memory care feedback was not recorded (%s)", type(exc).__name__)
                feedback = None
            # The person just answered or spoke about one concern: one care topic per exchange.
            turn_blocked = blocked or ("just_answered_care" if feedback else None)
            scores: dict[int, float] = {}
            if route == "chat" and turn_blocked is None and self.life_story_retriever is not None:
                try:
                    with self.memory_store.transaction() as connection:
                        matches = self.life_story_retriever.search(
                            [text], connection=connection, top_k=64, min_score=0.0, now=now)
                    scores = {int(match.memory["id"]): float(match.score) for match in matches}
                except Exception:
                    logger.warning("Memory care relevance unavailable; topic words only")
            decision = care_service.evaluate(text, now=now, route=route, blocked_reason=turn_blocked,
                                             semantic_scores=scores, opening=opening, wellbeing=wellbeing)
            decision.cooldown = {**decision.cooldown, "retrieved": [
                {"memory_id": memory_id, "similarity": round(score, 4), "rank": rank}
                for rank, (memory_id, score) in enumerate(sorted(scores.items(), key=lambda item: -item[1])[:10], 1)
            ]}
            return feedback, decision

        return await asyncio.to_thread(run)

    def _care_trace(
        self, care: CareDecision | None, feedback: dict[str, Any] | None, *, route: str | None,
        memory_rows: Sequence[dict[str, Any]], selection: PersonalizationSelection | None,
    ) -> dict[str, Any] | None:
        if care is None:
            return None
        trace = care.trace()
        cooldown = dict(trace.get("cooldown") or {})
        trace["retrieved"] = cooldown.pop("retrieved", [])
        trace["cooldown"] = cooldown
        trace["feedback"] = feedback
        trace["safety"] = {"blocked_by_safety": False, "route": route}
        now = self._care_now()
        from app.memory.temporal import event_phase, memory_layer
        trace["context_memories"] = [
            {"memory_id": row.get("id"), "layer": memory_layer(row),
             "phase": event_phase(row, now=now) if row.get("type") == "event" else None}
            for row in memory_rows if isinstance(row, dict) and row.get("id") is not None
        ][:20]
        provider = self.personalization_provider
        trace["linucb"] = {
            "eligible_actions": list(getattr(provider, "last_eligible_actions", ()) or ()),
            "selected": selection.action if selection is not None else None,
            "score": round(selection.score, 4) if selection is not None else None,
            "care_constrained": bool(care.triggered),
            "context": selection.context.to_dict() if selection is not None else None,
        }
        return trace

    def _earlier_user_turns(self) -> list[str]:
        if self.conversation_history is None:
            return []
        turns = self.conversation_history.turns[-2 * MAX_REWRITE_EXCHANGES:]
        return [str(turn.get("content", "")).strip() for turn in turns
                if turn.get("role") == "user" and str(turn.get("content", "")).strip()]

    async def _unorganised_statements(self) -> list[str]:
        """What the user said that Memory has not organised yet, oldest first (empty while saving is paused)."""
        pending = getattr(self.memory_store, "pending_turns", None)
        if not callable(pending):
            return []
        try:
            rows = await asyncio.to_thread(pending)
        except Exception:
            logger.warning("Statements waiting for Memory could not be read; the reply sees the recent turns only")
            return []
        statements = [str(row.get("user_text", "")).strip()[:MAX_STATEMENT_CHARS] for row in rows]
        return [statement for statement in statements if statement][-MAX_EARLIER_STATEMENTS:]

    def _take_proposed_question(self) -> str | None:
        proposed, self._proposed_question = self._proposed_question, None
        if proposed is None or not 0 <= time.monotonic() - proposed[1] <= PROPOSAL_TTL_SECONDS:
            return None
        return proposed[0]

    async def _propose_question(self, text: str) -> str | None:
        if self.health_question_proposer is None or self.conversation_history is None:
            return None
        history = list(self.conversation_history.turns[-2 * MAX_REWRITE_EXCHANGES:])
        try:
            return await asyncio.to_thread(self.health_question_proposer, text, history) or None
        except Exception:
            logger.warning("Follow-up question proposal failed; asking for the full question instead")
            return None

    def _earlier_question(self) -> str | None:
        """The latest earlier question that stands on its own, for a follow-up to be asked again in full."""
        for content in reversed(self._earlier_user_turns()):
            if looks_like_request(content) and not is_followup_without_topic(content):
                return content
        return None

    @staticmethod
    async def _notify_lifecycle(handler: LifecycleHandler | None) -> None:
        """Run an optional observational hook at an exact executor boundary."""
        if handler is None:
            return
        pending = handler()
        if inspect.isawaitable(pending):
            await pending

    async def _generate_streaming(
        self,
        messages: list[dict[str, str]],
        on_text_chunk: TextChunkHandler,
        *,
        should_stop: Callable[[], bool] | None = None,
    ) -> LLMReply:
        """Collect one normal reply while exposing visible deltas to TTS.

        `aclosing` guarantees the provider's generator is closed even when this
        coroutine is cancelled mid-stream, which is what releases the underlying
        HTTP response instead of leaving it to the garbage collector.
        """

        parts: list[str] = []
        final_chunk = None
        async with contextlib.aclosing(self.llm.stream_generate(messages)) as stream:
            async for chunk in stream:
                if final_chunk is not None:
                    raise AgentExecutionError("Streaming reply continued after its final chunk")
                # Checked before the chunk is used, so a turn cancelled between
                # two tokens never forwards the later one downstream.
                if should_stop is not None and should_stop():
                    raise AgentResponseCancelled(
                        "Streaming stopped because the turn was cancelled"
                    )
                if chunk.is_final and chunk.finish_reason != "stop":
                    raise AgentExecutionError("Streaming LLM returned no completed reply")
                if chunk.text:
                    parts.append(chunk.text)
                    pending = on_text_chunk(chunk.text)
                    if inspect.isawaitable(pending):
                        await pending
                if chunk.is_final:
                    final_chunk = chunk
        text = "".join(parts).strip()
        if not text or final_chunk is None or final_chunk.finish_reason != "stop":
            raise AgentExecutionError("Streaming LLM returned no completed reply")
        return LLMReply(
            text=text,
            model=final_chunk.model,
            processing_ms=final_chunk.processing_ms,
            prompt_tokens=final_chunk.prompt_tokens,
            completion_tokens=final_chunk.completion_tokens,
            time_to_first_token_ms=final_chunk.time_to_first_token_ms,
            generation_tps=final_chunk.generation_tps,
        )

    async def finalize_personalization(
        self,
        selection: PersonalizationSelection | None,
        response_text: str,
        *,
        delivered: bool,
    ) -> str | None:
        """Commit reward eligibility only after the caller confirms delivery."""

        if selection is None or self.personalization_provider is None:
            return None
        try:
            if delivered and was_strategy_delivered(selection.action, response_text):
                await self.personalization_provider.mark_delivered(
                    selection.selection_id
                )
                # The next turn, and only the next one, may answer this decision.
                self._delivered_decision = (selection.selection_id, self._turn_index)
            else:
                await self.personalization_provider.abandon(selection.selection_id)
        except Exception as exc:
            return f"strategy delivery tracking failed: {exc}"
        return None

    async def _load_memory(self, user_text: str, *, photo_id: str | None = None) -> tuple[list[dict[str, Any]], str]:
        def load() -> tuple[list[dict[str, Any]], str]:
            self.memory_store.initialize()
            rows = self.memory_store.retrieve_active()
            scores = {}
            if self.life_story_retriever is not None:
                try:
                    with self.memory_store.transaction() as connection:
                        matches = self.life_story_retriever.search([user_text], connection=connection)
                    scores = {match.memory["id"]: match.score for match in matches}
                except Exception:
                    logger.warning("Memory ranking unavailable; using eligible core context")
            rows = order_for_context(select_context_memories(rows, user_text, semantic_scores=scores), set(scores),
                                     now=datetime.now().astimezone())
            context = build_memory_context(
                rows,
                token_budget=self.memory_token_budget,
            )
            if estimate_context_tokens(context) > self.memory_token_budget:
                # Even the no-memory placeholder may not fit a tiny budget.
                context = ""
            if photo_id is not None:
                linked = getattr(self.memory_store, "photo_memory_ids", None)
                rows = for_this_photo(rows, linked(photo_id) if callable(linked) else set())
                stories = follow_users_lead(
                    select_context_memories(self.memory_store.retrieve_photo_stories(photo_id, limit=self.life_story_limit * 3), user_text),
                    user_text,
                )[: self.life_story_limit]
                return rows, build_combined_memory_context(rows, stories, token_budget=self.memory_token_budget)
            if self.life_story_retriever is None:
                return rows, context
            try:
                with self.memory_store.transaction() as connection:
                    # Over-fetch so stories withheld below can be replaced.
                    matches = self.life_story_retriever.search(
                        [user_text],
                        connection=connection,
                        top_k=self.life_story_limit * 3,
                        memory_type="life_story",
                    )
            except Exception:
                # Life stories only enrich a reply; General Memory still answers.
                logger.warning("Life story retrieval failed", exc_info=True)
                return rows, context
            stories = follow_users_lead(
                select_context_memories([
                    match.memory
                    for match in matches
                    if match.memory["sensitive"] != "financial"
                ], user_text),
                user_text,
            )[: self.life_story_limit]
            return rows, build_combined_memory_context(
                rows, stories, token_budget=self.memory_token_budget,
            )

        return await asyncio.to_thread(load)

    async def _retrieve_rag(
        self,
        user_text: str,
    ) -> tuple[list[SearchResult], float, RAGRewrite | None]:
        results, retrieval_ms, rewrite = await self._search_rag(user_text)
        contextualize = getattr(self.rag_retriever, "contextualize", None)
        if results and callable(contextualize):
            started = time.perf_counter()
            results = await asyncio.to_thread(contextualize, results)
            retrieval_ms += (time.perf_counter() - started) * 1000
        return results, retrieval_ms, rewrite

    async def _search_rag(
        self, user_text: str,
    ) -> tuple[list[SearchResult], float, RAGRewrite | None]:
        assert self.rag_retriever is not None
        search = partial(
            self.rag_retriever.search,
            limit=self.rag_limit,
            min_cosine_similarity=self.rag_min_cosine_similarity,
        )
        results, retrieval_ms = await asyncio.to_thread(search, user_text)
        if results or self.rag_query_rewriter is None:
            return results, retrieval_ms, None
        # Only a question that found nothing is reworded; the same gates decide whether the reworded search
        # has evidence (eval/data/rag_rewrite_rule.md; follow-up-only gate: eval/data/rag_rewrite_followup_rule.md).
        history = (
            list(self.conversation_history.turns[-2 * MAX_REWRITE_EXCHANGES:])
            if self.conversation_history is not None else []
        )
        if not should_rewrite(user_text, history):
            return results, retrieval_ms, None
        started = time.perf_counter()
        query = await asyncio.to_thread(self.rag_query_rewriter, user_text, history)
        rewrite_ms = (time.perf_counter() - started) * 1000
        if not query:
            return results, retrieval_ms, RAGRewrite(None, rewrite_ms, declined=query == NOT_A_HEALTH_QUESTION)
        followup_search = getattr(self.rag_retriever, "search_followup", None)
        if callable(followup_search):
            search = partial(followup_search, focus_question=user_text, limit=self.rag_limit,
                             min_cosine_similarity=self.rag_min_cosine_similarity)
        results, second_ms = await asyncio.to_thread(search, query)
        return results, retrieval_ms + second_ms, RAGRewrite(query, rewrite_ms)

    async def _is_everyday_question(self, user_text: str, rewrite: RAGRewrite | None) -> bool:
        """Whether a planned health question with no evidence is surely not a health question."""
        if rewrite is not None and rewrite.declined:
            return True
        if self.health_question_judge is None:
            return False
        history = (
            list(self.conversation_history.turns[-2 * MAX_REWRITE_EXCHANGES:])
            if self.conversation_history is not None else []
        )
        try:
            return not await asyncio.to_thread(self.health_question_judge, user_text, history)
        except Exception:
            logger.warning("Health question judgement failed; keeping the no-evidence reply")
            return False

    async def _check_answer(
        self, user_text: str, rag_results: list[SearchResult], display_text: str,
        messages: list[dict[str, str]] | None = None, *, chat_tip: bool = False,
        question_context: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Remove what the passages do not support; never adds a claim (eval/data/rag_grounding_rule.md).

        With rag_answer_rewrite, flagged fragments first get one rewrite from the Final LLM, which is
        checked again; only what the second check still flags is deleted (eval/data/rag_fluency_rule.md).
        A nonempty edited answer is verified; what that still flags is deleted once more and verified
        again, and further flags use the fixed no-information reply.
        """
        assert self.rag_answer_check is not None
        started = time.perf_counter()
        passages = build_rag_context(rag_results)
        question = user_text
        if question_context:
            question += "\n追問承接的主題（只供理解問題，不是衛教依據）：" + question_context
        fragments = await self._run_reply_check(self.rag_answer_check, question, passages, display_text)
        fields: dict[str, Any] = {"rag_check_removed": len(fragments)}
        if fragments and self.rag_answer_rewrite and messages is not None:
            rewritten = await self._rewrite_answer(messages, display_text, fragments, len(rag_results), question=question)
            if rewritten is not None:
                fields["rag_check_rewritten"] = True
                display_text = rewritten
                fragments = await self._run_reply_check(self.rag_answer_check, question, passages, display_text)
        fields["rag_check_ms"] = (time.perf_counter() - started) * 1000
        if not fragments:
            return display_text, fields
        edited = remove_fragments(display_text, fragments)
        # Deleting a condition or negation can change the surviving claim, so only text that a
        # check passed clean is delivered. The check tends to name one unsupported fragment per
        # pass (on 2026-11-11 3 of 64 answers were dropped for a fragment an earlier pass had not
        # listed), so what the verification still flags is deleted once and verified again;
        # after MAX_VERIFIED_DELETIONS the fixed no-information reply is used.
        for verification in range(MAX_VERIFIED_DELETIONS):
            if chat_tip and not has_citation(edited):
                return edited, fields  # the tip was what got removed: the chat part stays
            if not has_content(edited):
                return RAG_CHECK_EMPTY_REPLY, fields
            edited = ensure_visual_citations(edited, source_count=len(rag_results))
            remaining = await self._run_reply_check(self.rag_answer_check, question, passages, edited)
            if not remaining:
                break
            if verification + 1 == MAX_VERIFIED_DELETIONS:
                edited = RAG_CHECK_EMPTY_REPLY
            else:
                edited = remove_fragments(edited, remaining)
        fields["rag_check_ms"] = (time.perf_counter() - started) * 1000
        return edited, fields

    async def _check_chat_reply(
        self, user_text: str, display_text: str, messages: list[dict[str, str]],
        *, background: str = "",
    ) -> tuple[str, dict[str, Any]]:
        """Remove unsupported personal/health content and capability claims.

        One check for a clean reply. A flagged reply gets at most two more checks and one model edit:
        complete flagged sentences are deleted when a question remains; otherwise the reply is edited once;
        what is still flagged gets one deterministic repair. An unavailable check propagates to the fixed
        fallback; a completed check that still flags content uses the empty-chat reply.
        """
        assert self.chat_advice_check is not None
        started = time.perf_counter()
        if not USE_CHAT_REPAIR_V2 or is_photo_chat_context(background):
            # Photo chats keep the flow their own checks were validated with (2026-11-07, 2026-11-10).
            return await self._check_chat_reply_v1(user_text, display_text, messages, background, started)
        check = partial(self._run_reply_check, self.chat_advice_check, user_text, background)
        display_text = tidy_chat_wording(tidy_chat_questions(display_text, background))
        fragments = await check(display_text)
        fields: dict[str, Any] = {"chat_check_removed": len(fragments)}
        if fragments:
            display_text = await self._repair_chat_reply(
                user_text, display_text, fragments, messages, background, fields, check)
        fields["chat_check_ms"] = (time.perf_counter() - started) * 1000
        return display_text, fields

    async def _repair_chat_reply(
        self, user_text: str, draft: str, fragments: list[str], messages: list[dict[str, str]],
        background: str, fields: dict[str, Any], check: Callable[[str], Awaitable[list[str]]],
    ) -> str:
        checks_left = 2  # the first check is spent; three in all, as before 2026-11-15
        shortcut = delete_flagged_chat_sentences(draft, fragments, background)
        if shortcut is not None:
            checks_left -= 1
            if not await check(shortcut):
                return shortcut
        edited = await self._edit_chat_reply(user_text, draft, fragments, messages, background, fields)
        text, flags = draft, fragments
        if edited:
            fields["chat_check_rewritten"] = True
            text = tidy_chat_wording(tidy_chat_questions(edited, background))
            checks_left -= 1
            flags = await check(text)
            if not flags:
                return text
        elif shortcut is not None:
            return CHAT_CHECK_EMPTY_REPLY  # the deletion already failed its check and no edit is available
        if not checks_left:
            return CHAT_CHECK_EMPTY_REPLY
        # Last step, never looped: a neutral invitation for a rejected question, else the sentences holding
        # flagged text are dropped whole (never a clause).
        repaired = repair_flagged_chat_question(text, flags, background)
        if repaired is None:
            repaired = delete_sentences_with_fragments(text, flags)
        if repaired is None or await check(repaired):
            return CHAT_CHECK_EMPTY_REPLY
        return repaired

    async def _edit_chat_reply(
        self, user_text: str, draft: str, fragments: list[str], messages: list[dict[str, str]],
        background: str, fields: dict[str, Any],
    ) -> str:
        """The one model edit: the check's own model where the entry enabled it, else the Final LLM."""
        try:
            edit = getattr(self.chat_advice_check, "rewrite", None)
            can_edit = getattr(self.chat_advice_check, "can_rewrite", None)
            if callable(edit) and callable(can_edit) and can_edit(background):
                rewritten = await asyncio.to_thread(edit, user_text, background, draft, fragments)
                fields["chat_check_rewrite_model"] = getattr(self.chat_advice_check, "model", None)
                return rewritten.strip()
            listed = "\n".join(f"- 「{fragment}」" for fragment in fragments)
            return (await self.llm.generate([
                *messages,
                {"role": "assistant", "content": draft},
                {"role": "user", "content": CHAT_ADVICE_REWRITE_INSTRUCTION.format(question=user_text, fragments=listed)},
            ])).text.strip()
        except (LLMError, ReplyCheckError):
            logger.warning("Chat reply rewrite failed; repairing the flagged fragments without it")
            fields.pop("chat_check_rewrite_model", None)
            return ""

    async def _check_chat_reply_v1(
        self, user_text: str, display_text: str, messages: list[dict[str, str]], background: str, started: float,
    ) -> tuple[str, dict[str, Any]]:
        """The flow up to round 7 (2026-11-14): rewrite by the Final LLM, then clause deletion.

        Still used for photo chats, and for every chat when USE_CHAT_REPAIR_V2 is off.
        """
        display_text = tidy_photo_reply(tidy_chat_questions(display_text, background), background, user_text)
        fragments = await self._run_reply_check(self.chat_advice_check, user_text, background, display_text)
        fields: dict[str, Any] = {"chat_check_removed": len(fragments)}
        if fragments:
            listed = "\n".join(f"- 「{fragment}」" for fragment in fragments)
            try:
                rewritten = (await self.llm.generate([
                    *messages,
                    {"role": "assistant", "content": display_text},
                    {"role": "user", "content": CHAT_ADVICE_REWRITE_INSTRUCTION.format(question=user_text, fragments=listed)},
                ])).text.strip()
            except LLMError:
                logger.warning("Chat reply rewrite failed; deleting the flagged fragments instead")
                rewritten = ""
            if rewritten:
                fields["chat_check_rewritten"] = True
                display_text = tidy_photo_reply(tidy_chat_questions(rewritten, background), background, user_text)
                fragments = await self._run_reply_check(self.chat_advice_check, user_text, background, display_text)
            if fragments:
                edited = tidy_photo_reply(remove_fragments(display_text, fragments), background, user_text)
                if not has_content(edited, min_han=4):
                    display_text = CHAT_CHECK_EMPTY_REPLY
                else:
                    # The edited sentence must not turn a rejected question,
                    # condition or negation into an unchecked assertion.
                    remaining = await self._run_reply_check(self.chat_advice_check, user_text, background, edited)
                    display_text = CHAT_CHECK_EMPTY_REPLY if remaining else edited
        fields["chat_check_ms"] = (time.perf_counter() - started) * 1000
        return display_text, fields

    @staticmethod
    async def _run_reply_check(check: RAGAnswerCheck, question: str, passages: str, answer: str) -> list[str]:
        try:
            fragments = await asyncio.to_thread(check, question, passages, answer)
            return normalize_fragments(fragments, answer, strict=True)
        except ReplyCheckError:
            raise
        except Exception as exc:
            raise ReplyCheckError("Reply content check is unavailable") from exc

    async def _rewrite_answer(
        self, messages: list[dict[str, str]], draft: str, fragments: list[str], source_count: int,
        *, question: str,
    ) -> str | None:
        """One rewrite without the flagged fragments; None (keep deleting) if it fails or cites wrongly."""
        listed = "\n".join(f"- 「{fragment}」" for fragment in fragments)
        try:
            reply = await self.llm.generate([
                *messages,
                {"role": "assistant", "content": draft},
                {"role": "user", "content": RAG_REWRITE_INSTRUCTION.format(question=question, fragments=listed)},
            ])
            # A rewrite that cites a passage it was not given is discarded (deletion from the draft instead).
            return ensure_visual_citations(reply.text.strip(), source_count=source_count) or None
        except (LLMError, InvalidCitationError):
            logger.warning("Answer rewrite failed; deleting the flagged fragments instead")
            return None

    async def _load_health_state(self, user_text: str) -> str:
        assert self.health_state_provider is not None
        summary = await self.health_state_provider.summarize(user_text)
        if not summary.strip():
            raise AgentExecutionError("Health State returned an empty summary")
        return summary.strip()

    async def _execute_tool(self, tool_name: str, user_text: str) -> ToolResult:
        handler = self.tools[tool_name]
        result = handler(user_text)
        if inspect.isawaitable(result):
            result = await result
        if not isinstance(result, ToolResult):
            raise AgentExecutionError(f"Tool {tool_name} returned an invalid result")
        if result.tool != tool_name:
            raise AgentExecutionError(f"Tool result name does not match {tool_name}")
        return result

    async def _abandon_personalization(
        self,
        selection: PersonalizationSelection | None,
    ) -> None:
        if selection is None or self.personalization_provider is None:
            return
        try:
            await self.personalization_provider.abandon(selection.selection_id)
        except Exception:
            # Preserve the original capability/LLM exception during cleanup.
            return

    @staticmethod
    def _validate_decision(decision: dict[str, Any], route: str) -> None:
        if route not in ALLOWED_ROUTES:
            raise AgentExecutionError("Decision contains an unsupported route")
        for key in ("use_memory", "use_health_state", "use_rag"):
            if type(decision.get(key)) is not bool:
                raise AgentExecutionError(f"Decision field {key} must be boolean")
        if "tool" not in decision:
            raise AgentExecutionError("Decision must explicitly contain tool, including null")
        tool = decision.get("tool")
        if tool is not None and (not isinstance(tool, str) or tool not in ALLOWED_TOOLS):
            raise AgentExecutionError("Decision contains an unsupported tool")
        if not is_decision_consistent_with_route(decision, route):
            raise AgentExecutionError(f"Decision capabilities are inconsistent with route {route}")

    @staticmethod
    def _unavailable_result(
        user_text: str,
        route: str,
        decision: dict[str, Any],
        message: str,
    ) -> AgentExecutionResult:
        return AgentExecutionResult(
            user_text=user_text,
            status="capability_unavailable",
            route=route,
            decision=decision,
            text=message,
            spoken_text=message,
            model="none",
        )

    @staticmethod
    def _said_in_this_conversation(
        history_turns: list[dict[str, str]], earlier_statements: Sequence[str]
    ) -> str | None:
        """What the person said in this conversation, for a question about what they told before.

        Memory is organised after the conversation, so "她住在台北" said two turns ago is not in it yet; with only
        "目前沒有可用的長期記憶" the draft said "不記得" 3 of 6 times (2026-11-12). Ten turns later the sentence has left
        the last six and Memory has not organised it yet (it waits for a pause): 「我女兒叫什麼名字？」 got
        「沒有這方面的資訊」 (2026-11-17), so what is still waiting to be organised is listed as well.
        """
        said = [turn["content"] for turn in history_turns if turn.get("role") == "user"][-6:]
        said = list(dict.fromkeys([*earlier_statements, *said]))
        if not said:
            return None
        return ("這次對話中使用者說過的話（他問起自己說過的事時，可以直接引用；沒說過的就說不知道）：\n"
                + "\n".join(f"- {text}" for text in said))

    @staticmethod
    def _build_messages(
        user_text: str,
        *,
        route: str,
        decision: dict[str, Any],
        memory_context: str | None,
        rag_results: list[SearchResult],
        health_state_context: str | None,
        tool_result: ToolResult | None,
        personalization_selection: PersonalizationSelection | None,
        history_turns: list[dict[str, str]],
        photo_context: PhotoContext | None = None,
        rag_query: str | None = None,
        chat_tip: bool = False,
        time_context: str | None = None,
        lonely: bool | None = None,
        earlier_statements: Sequence[str] = (),
        care_instruction: str | None = None,
        safety_instruction: str | None = None,
    ) -> list[dict[str, str]]:
        system_parts = [AGENT_FINAL_RESPONSE_PROMPT]
        if photo_context is not None:
            from app.reminiscence.context import PHOTO_INSTRUCTIONS
            system_parts.append(PHOTO_INSTRUCTIONS)
        if rag_results:
            system_parts.append(CHAT_HEALTH_TIP_PROMPT if chat_tip else RAG_SYSTEM_PROMPT)

        context_parts = [
            "Unified Context",
            f"Route: {route}",
            "Decision: "
            f"memory={decision['use_memory']}, "
            f"health_state={decision['use_health_state']}, "
            f"rag={decision['use_rag']}, tool={decision['tool']}",
        ]
        if memory_context is not None:
            system_parts.append(MEMORY_USAGE_INSTRUCTIONS)
            context_parts.append("General Memory:\n" + memory_context)
        if photo_context is not None:
            context_parts.append("Current Photo:\n" + photo_context.prompt(user_text))
        if health_state_context is not None:
            context_parts.append("Health State:\n" + health_state_context)
            # Health State is built from turns already organised into memory, so what the person just said
            # in this conversation is usually not in it yet; without this list the reply said "沒有收到你的
            # 紀錄" right after a complaint (2026-11-12).
            said = [turn["content"] for turn in history_turns
                    if turn.get("role") == "user" and mentions_current_concern(str(turn.get("content", "")))][-5:]
            if said:
                context_parts.append("這次對話中使用者提到的身體或心情狀況（可能還沒整理進 Health State，"
                                     "回答時可以說「你剛剛提到…」）：\n" + "\n".join(f"- {text}" for text in said))
        if rag_results:
            if rag_query is not None:
                context_parts.append(
                    "RAG Query (the raw question found nothing; searched with this "
                    "wording completed from the conversation):\n" + rag_query
                )
            context_parts.append(build_rag_context(rag_results))
        if tool_result is not None:
            context_parts.append(
                "Tool Result:\n"
                + json.dumps(
                    tool_result.to_dict(),
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        if personalization_selection is not None:
            context_parts.append(
                "Personalization Strategy:\n"
                + json.dumps(
                    personalization_selection.to_dict(),
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
        system_parts.append("\n\n".join(context_parts))
        if photo_context is not None and route == "chat":
            from app.reminiscence.context import PHOTO_RESPONSE_RULES
            system_parts.append(PHOTO_RESPONSE_RULES)
        if route == "chat" and not rag_results:
            system_parts.append(CHAT_NO_HEALTH_ADVICE_INSTRUCTION)
            if photo_context is None:
                system_parts.append(CHAT_STYLE_INSTRUCTION)
            lonely = photo_context is None and (mentions_loneliness(user_text) if lonely is None else lonely)
            if mentions_current_concern(user_text) and not lonely:
                system_parts.append(CHAT_CONCERN_INSTRUCTION)
            if lonely:
                system_parts.append(CHAT_LONELY_INSTRUCTION)
            if asks_about_capabilities(user_text):
                system_parts.append(CHAT_CAPABILITY_INSTRUCTION)
            if mentions_fall(user_text):
                system_parts.append(CHAT_FALL_INSTRUCTION)
            if time_context:
                system_parts.append(time_context)
            if care_instruction:
                system_parts.append(care_instruction)
            if asks_personal_recall(user_text):
                said = AgentExecutor._said_in_this_conversation(history_turns, earlier_statements)
                if said:
                    system_parts.append(said)
        if route == "health_state":
            system_parts.append(HEALTH_STATE_NO_ADVICE_INSTRUCTION)
            if asks_personal_recall(user_text):
                system_parts.append(HEALTH_STATE_RECALL_INSTRUCTION)
                said = AgentExecutor._said_in_this_conversation(history_turns, earlier_statements)
                if said:
                    system_parts.append(said)
        if safety_instruction:
            system_parts.append(safety_instruction)  # last, so no companion instruction comes after it
        return [
            {"role": "system", "content": "\n\n".join(system_parts)},
            *(dict(turn) for turn in history_turns),
            {"role": "user", "content": user_text},
        ]
