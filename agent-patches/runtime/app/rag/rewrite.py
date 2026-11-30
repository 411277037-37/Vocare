"""A second search wording for a health question whose own words found no evidence.

Only called after the raw question returned nothing (eval/data/rag_rewrite_rule.md),
so everything the raw question finds keeps exactly the same evidence. The rewritten
question goes through the same retriever and the same gates; this module never
admits evidence by itself.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Any


logger = logging.getLogger(__name__)

# Off since 2026-11-13 (the person's decision), as the 2026-10-24 pre-registered round left it (DEV not feasible).
# It had been switched on 2026-11-09 for 「那浴室呢？」 without a DEV or held-out run; the 2026-11-12 audit found
# single questions answered from unrelated pages (DEV out-of-scope +6, none from a correct page) against more
# follow-ups answered (DEV +5, 3 from a gold page). eval/README.md, "Follow-up-only query rewrite".
USE_HEALTH_RAG_REWRITE = False
# With the rewrite off, the same rewording is offered to the person for a health follow-up without a topic
# (「你是想問『…』嗎？」) and only searched after they say yes (app/agent/executor.py, 2026-11-13).
USE_FOLLOWUP_PROPOSAL = True
DEFAULT_REWRITE_MODEL = "openai/gpt-oss-20b"
MAX_REWRITE_EXCHANGES = 3
MAX_HISTORY_CHARS = 200
MAX_QUERY_CHARS = 60
REWRITE_TIMEOUT_SECONDS = 8.0
# Returned instead of None when the model completed normally and answered {"query": null}: by its
# instructions the sentence is not a health-education question. In a live sample (2026-11-11) no
# health question got this answer (0/80) and about half of everyday questions did (26/48).
NOT_A_HEALTH_QUESTION = ""
_HAN = re.compile(r"[一-鿿]")

# Examples are deliberately not taken from any evaluation set.
HEALTH_QUERY_REWRITE_PROMPT = """
你負責把長輩說的話，改寫成查詢衛教資料庫用的一個完整問題。原句已經查不到資料；
你寫的問題會用同一個資料庫再查一次，查到的段落仍要通過同樣的相關性門檻。
資料庫是給長輩和照顧者看的衛教文章，文章多半用「長輩…怎麼辦？」「…要注意什麼？」
「怎麼預防…？」這類平實的問法。

規則：
- 只改寫「要改寫的話」。前文只用來補上被省略的主題和情況，例如前面在談腦中風，
  「那會再發生嗎？」→「長輩腦中風以後會再復發嗎？」。補的時候要把前文說到的病名或
  情況一起寫進去，問題單獨拿出來也看得懂。前文沒有提到的主題不要補。
- 問題的主角寫成「長輩」（說話的人通常是長輩自己或照顧長輩的家人，「我」也寫成「長輩」）。
- 把口語、台語或家常說法換成衛教文章常見的平實說法，不要寫成文言或公文用語
  （不要用「是否」「應否」「患有」「攝取」這類字眼）。
- 問的事情不能變：不可把具體的問題放寬成整個大主題，也不可換成另一種病、另一個身體
  部位或另一件事。不可加入原句和前文都沒有的症狀、疾病、數字或答案。
- 繁體中文，一句話，40 字以內，以「？」結尾。
- 不是健康衛教問題（閒聊、提醒、查自己的紀錄等），或看不出在問什麼：query 輸出 null。

只輸出 JSON：{"query": "改寫後的問題"} 或 {"query": null}
""".strip()


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# Follow-ups only (eval/data/rag_rewrite_followup_rule.md) — NOT adopted: on the held-out set the follow-ups were
# 1/6 for no rewrite, rewrite-all and follow-up-only alike, so the gain it needed did not show; every question
# without evidence is still reworded, as since 2026-11-09. Kept off: on single questions the rewrite often finds an
# unrelated page (audit 2026-11-12: DEV out-of-scope +6 answered, none from a correct page; held-out colloquial
# 5/10 -> 9/10 but one more out-of-scope question answered), eval/results/rag_rewrite_followup_choice_20261112.json.
USE_FOLLOWUP_ONLY_REWRITE = False
_FOLLOWUP_OPENING = re.compile(r"^(?:那麼|那|還有|另外|然後|如果是)")
_SHORT_FOLLOWUP = re.compile(r"^.{1,8}呢[？?。！!\s]*$")


def is_followup_question(question: str) -> bool:
    text = question.strip()
    return bool(_FOLLOWUP_OPENING.match(text) or _SHORT_FOLLOWUP.match(text))


def should_rewrite(question: str, history: Sequence[dict[str, str]]) -> bool:
    """Whether a question the raw search answered with no evidence is reworded."""
    if not USE_FOLLOWUP_ONLY_REWRITE:
        return True
    return bool(history) and is_followup_question(question)


def rewrite_messages(question: str, history: Sequence[dict[str, str]] = ()) -> list[dict[str, str]]:
    turns = [t for t in history if t.get("role") in ("user", "assistant") and str(t.get("content", "")).strip()]
    turns = turns[-2 * MAX_REWRITE_EXCHANGES:]
    lines = []
    if turns:
        lines.append("前文：")
        for turn in turns:
            who = "長輩" if turn["role"] == "user" else "助理"
            lines.append(f"{who}：{_clip(str(turn['content']), MAX_HISTORY_CHARS)}")
        lines.append("")
    else:
        lines.append("前文：（沒有）\n")
    lines.append(f"要改寫的話：{question.strip()}")
    return [
        {"role": "system", "content": HEALTH_QUERY_REWRITE_PROMPT},
        {"role": "user", "content": "\n".join(lines)},
    ]


def declined_rewrite(raw: str | None) -> bool:
    """Whether a completed reply is exactly {"query": null}."""
    try:
        return json.loads(raw or "") == {"query": None}
    except (json.JSONDecodeError, TypeError):
        return False


def parse_rewrite(raw: str | None, question: str) -> str | None:
    """The rewritten question, or None when it is missing, unusable or the same as the raw one."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    query = parsed.get("query")
    if not isinstance(query, str):
        return None
    query = " ".join(query.split())
    if not 2 <= len(query) <= MAX_QUERY_CHARS or not _HAN.search(query):
        return None
    if query.rstrip("？?") == question.strip().rstrip("？?"):
        return None
    return query


class HealthQueryRewriter:
    """One Groq call; any failure means no second search (the no-evidence reply stays).

    NOT_A_HEALTH_QUESTION also means no second search, and lets the executor answer as chat.
    """

    def __init__(self, client: Any, *, model: str = DEFAULT_REWRITE_MODEL,
                 timeout: float = REWRITE_TIMEOUT_SECONDS) -> None:
        self.client = client
        self.model = model
        self.timeout = timeout

    def __call__(self, question: str, history: Sequence[dict[str, str]] = ()) -> str | None:
        options: dict[str, Any] = {}
        if self.model.startswith("openai/gpt-oss-"):
            options.update(reasoning_effort="low", reasoning_format="hidden")
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                temperature=0,
                max_completion_tokens=400,
                response_format={"type": "json_object"},
                messages=rewrite_messages(question, history),
                timeout=self.timeout,
                **options,
            )
            choices = getattr(response, "choices", None)
            if (not isinstance(choices, (list, tuple)) or len(choices) != 1
                    or getattr(choices[0], "finish_reason", None) != "stop"):
                logger.warning("Health question rewrite did not complete normally")
                return None
            message = getattr(choices[0], "message", None)
            if getattr(message, "refusal", None) or getattr(message, "tool_calls", None):
                logger.warning("Health question rewrite returned a refusal or tool call")
                return None
            raw = getattr(message, "content", None)
            return NOT_A_HEALTH_QUESTION if declined_rewrite(raw) else parse_rewrite(raw, question)
        except Exception as exc:
            logger.warning("Health question rewrite failed: %s", type(exc).__name__)
            return None


# A second opinion for a planned health question that found no evidence: everyday questions
# ("明天去市場要買什麼菜好呢？") were planned as health education about one time in five after
# health and reminder turns and got the no-evidence reply (2026-11-11). Asked only then.
USE_EVERYDAY_QUESTION_FALLBACK = True
# Not the planner's model, so the two judgements do not share one model's habit.
DEFAULT_JUDGE_MODEL = "qwen/qwen3.8-27b"

HEALTH_QUESTION_PROMPT = """
你負責判斷長輩或照顧者最新說的這句話，是不是在問健康方面的知識或做法。
算是：疾病、症狀、身體狀況、照護方法、飲食營養與疾病或保健的關係、用藥、運動保健、預防保健、就醫。
不算：日常安排（等一下做什麼、去哪裡玩）、採買和煮什麼菜、家務、娛樂、送禮、天氣、閒聊、提醒事項。
前文只用來理解被省略的主題：前面在談某個健康問題而這句是承接的追問（例如前面談跌倒，「那浴室呢？」），算是；
這句本身就是完整的生活問題時，不要因為前文談過健康就當成健康問題。
只輸出 JSON：{"health_question": true} 或 {"health_question": false}
""".strip()


def judge_messages(question: str, history: Sequence[dict[str, str]] = ()) -> list[dict[str, str]]:
    turns = [t for t in history if t.get("role") in ("user", "assistant") and str(t.get("content", "")).strip()]
    lines = ["前文："] if turns else ["前文：（沒有）"]
    for turn in turns[-2 * MAX_REWRITE_EXCHANGES:]:
        who = "長輩" if turn["role"] == "user" else "助理"
        lines.append(f"{who}：{_clip(str(turn['content']), MAX_HISTORY_CHARS)}")
    lines.append(f"\n最新這句話：{question.strip()}")
    return [
        {"role": "system", "content": HEALTH_QUESTION_PROMPT},
        {"role": "user", "content": "\n".join(lines)},
    ]


class HealthQuestionJudge:
    """True unless the model completed and said the sentence is not a health question.

    A failed or unusable call keeps the no-evidence reply; it never turns a health question into chat.
    """

    def __init__(self, client: Any, *, model: str = DEFAULT_JUDGE_MODEL,
                 timeout: float = REWRITE_TIMEOUT_SECONDS) -> None:
        self.client = client
        self.model = model
        self.timeout = timeout

    def __call__(self, question: str, history: Sequence[dict[str, str]] = ()) -> bool:
        options: dict[str, Any] = {}
        if self.model.startswith("openai/gpt-oss-"):
            options.update(reasoning_effort="low", reasoning_format="hidden")
        elif self.model.startswith("qwen/"):
            options.update(reasoning_effort="none")
        try:
            # JSON mode, not a strict schema: this model's strict mode rejected about a quarter of
            # these one-field answers as json_validate_failed (2026-11-11); JSON mode rejected none.
            response = self.client.chat.completions.create(
                model=self.model,
                temperature=0,
                max_completion_tokens=100,
                response_format={"type": "json_object"},
                messages=judge_messages(question, history),
                timeout=self.timeout,
                **options,
            )
            choices = getattr(response, "choices", None)
            if (not isinstance(choices, (list, tuple)) or len(choices) != 1
                    or getattr(choices[0], "finish_reason", None) != "stop"):
                logger.warning("Health question judgement did not complete normally")
                return True
            message = getattr(choices[0], "message", None)
            if getattr(message, "refusal", None) or getattr(message, "tool_calls", None):
                logger.warning("Health question judgement returned a refusal or tool call")
                return True
            return json.loads(getattr(message, "content", None) or "") != {"health_question": False}
        except Exception as exc:
            logger.warning("Health question judgement failed: %s", type(exc).__name__)
            return True
