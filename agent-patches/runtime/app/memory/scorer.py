"""Type-aware acceptance policy; scores remain useful supporting evidence."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
import re


MEMORY_THRESHOLD = 4


@dataclass(frozen=True, slots=True)
class MemoryDecision:
    total_score: int
    should_store: bool
    category: str = "core"
    reason: str = "score"


_REFUSE = re.compile(
    r"(?:不要|別|别|不用|不准|不可|不可以|不想|不希望|不能).{0,8}"
    r"(?:記住|记住|記下|记下|記錄|记录|保存|儲存|储存)|"
    r"(?:do\s+not|don't|never)\s+(?:\w+\s+){0,3}(?:remember|store|save|record)|"
    r"忘掉|忘記這|忘记这", re.I,
)
_REMEMBER = re.compile(
    r"(?:^|[，,。！？!?；;\n])\s*"
    # 你幫我 right after 請/请/麻煩 is already read as 請你/请你/麻煩你 + 幫我; the
    # lookbehind drops that second reading, which made long inputs backtrack exponentially.
    r"(?:(?:請你|请你|請|请|麻煩你|麻煩|麻烦|我希望你|希望你|(?<![請请煩])你幫我|幫我|帮我|幫忙|要|務必|一定要|please)\s*)*"
    r"(?:記住|记住|記下|记下|remember\b)", re.I,
)
_UNCERTAIN_HEALTH = re.compile(r"好像|可能|不太確定|是不是|會不會|我猜|怀疑|懷疑")
_DIAGNOSIS = re.compile(r"確診|确诊|診斷|诊断|罹患|患有")
_DIAGNOSIS_UNCERTAINTY = re.compile(r"擔心|担心|懷疑|怀疑|疑慮|是否|是不是|會不會|可能|好像|不確定|不确定")
_DIAGNOSIS_NEGATION = re.compile(r"(?:沒有|没有|尚未|還沒|还没|並未|并未|不是|否認|未)(?:被|曾|已|正式|醫師|醫生|經|由|過)*$")  # 已經 = 已 + 經; listing it too backtracked exponentially
_HYPOTHESIS_DISCLAIMER = re.compile(
    r"(?:只是|純粹|纯粹).{0,6}(?:假設|假设|假想|舉例|举例|例子|比方)"
    r"|不是真的(?:計畫|计划|打算)|沒有(?:這個|這樣的)(?:計畫|打算)"
)
_CONDITIONAL = re.compile(r"如果|假如|假設|假设|倘若|要是")
_SPECULATIVE_FUTURE = re.compile(r"(?:可能|也許|也许|或許|或许).{0,6}(?:會|会|要|想|考慮|考虑)")
_UNKNOWN_PHOTO_DETAIL = re.compile(
    r"^(?:我)?(?:不記得|不记得|不清楚|不知道|想不起來|想不起来|記不清楚|记不清楚)"
    r"(?:了)?[，,\s]*(?:這|这|那)(?:張|张|幅)(?:照片|相片|相紙|相纸|圖片|图片)"
    r"[^，,。；;！？!?\n]{0,40}[。！？!?]?$"
)


def hypothetical_only(candidate: dict[str, Any], source_text: str) -> bool:
    """Veto imagined claims using the original evidence, preserving unrelated facts.

    A conditional habit or an actual aspiration is not automatically imaginary.
    Current production candidates carry a literal evidence_quote; bind it to
    its sentence so a hypothetical elsewhere cannot veto a genuine statement.
    """
    sections = [part.strip() for part in re.split(r"[。！？!?；;\n]+", source_text) if part.strip()]
    quote = candidate.get("evidence_quote")
    if isinstance(quote, str) and quote.strip():
        relevant = [part for part in sections if quote in part]
        # A quote spanning sentence boundaries is still literal evidence.
        if not relevant and quote in source_text:
            relevant = [quote]
    else:
        # Legacy/injected extractors lack quotes. Do not guess a claim's scope
        # when an utterance contains several independently stated sentences.
        relevant = sections if len(sections) == 1 else []
    def imagined(part: str) -> bool:
        if isinstance(quote, str) and quote and quote in part:
            start, end = part.index(quote), part.index(quote) + len(quote)
            condition = _CONDITIONAL.search(part)
            if condition and end <= condition.start() and not _HYPOTHESIS_DISCLAIMER.search(part[:end]):
                return False  # a genuine statement before a separate conditional clause
            # An explicitly asserted contrast starts a new claim inside a sentence.
            for boundary in re.finditer(
                r"實際上|实际上|事實上|事实上|(?:但(?:是)?|不過|不过)(?=我(?:每天|平常|確實|确实|真的|已經|已经|一直))", part,
            ):
                if start >= boundary.end():
                    part = part[boundary.end():]
                    break
        # "不只是隨口假設" / "不是沒有這個打算" assert a real intention.
        # Do not treat a negated disclaimer as the disclaimer itself.
        part = re.sub(r"(?:不是|並非|并非|並不|并不|不)(?:只是|純粹|纯粹).{0,6}(?:假設|假设|假想|舉例|举例|例子|比方)", "", part)
        part = re.sub(r"(?:不是|並非|并非)沒有(?:這個|這樣的)(?:計畫|打算)", "", part)
        return bool(_HYPOTHESIS_DISCLAIMER.search(part) or
                    (_CONDITIONAL.search(part) and _SPECULATIVE_FUTURE.search(part)))
    return bool(relevant) and all(imagined(part) for part in relevant)


def _diagnosis_qualifier(text: str, position: int) -> str:
    # Scope uncertainty to the same clause: "擔心頭暈，已確診失智症" still
    # asserts a diagnosis in the second clause and must not bypass the guard.
    prefix = re.split(r"[，,。；;！？!?\n]", text[:position])[-1][-24:]
    if _DIAGNOSIS_NEGATION.search(prefix):
        return "negated"
    return "uncertain" if _DIAGNOSIS_UNCERTAINTY.search(prefix) else "asserted"


def ground_candidate(candidate: dict[str, Any], user_text: str) -> dict[str, Any]:
    """Conservative safeguards in addition to the analyzer's evidence prompt."""
    result = dict(candidate)
    if candidate.get("sensitive") == "health":
        asserted_source = any(_diagnosis_qualifier(user_text, match.start()) == "asserted"
            for match in _DIAGNOSIS.finditer(user_text))
        for match in _DIAGNOSIS.finditer(candidate["content"]):
            qualifier = _diagnosis_qualifier(candidate["content"], match.start())
            if qualifier == "asserted" and not asserted_source:
                raise ValueError("A symptom mention cannot establish a medical diagnosis")
            if qualifier == "uncertain":
                if not _UNCERTAIN_HEALTH.search(user_text) and not _DIAGNOSIS_UNCERTAINTY.search(user_text):
                    raise ValueError("A medical concern must be supported by the user's words")
                result["confidence"] = "low"
        if _UNCERTAIN_HEALTH.search(user_text):
            result["confidence"] = "low"
    return result


def refuses_memory(text: str) -> bool:
    """A conservative turn-level veto, evaluated only on the user's words."""
    return bool(_REFUSE.search(text))


def requests_memory(text: str) -> bool:
    return not refuses_memory(text) and bool(_REMEMBER.search(text))


def confirmation_response(text: str) -> str | None:
    """Classify only whole, short acknowledgements; never infer story details."""
    normalized = re.sub(r"[\s，,。.!！?？、]", "", text).casefold()
    if normalized in {"是", "是的", "對", "沒錯", "對沒錯", "確定", "yes", "correct"}:
        return "explicit"
    if normalized in {"嗯", "嗯嗯", "哦", "喔", "好", "好的", "不記得", "我不記得",
            "不確定", "不太確定", "記不清楚", "不知道", "我不知道", "想不起來"}:
        return "ambiguous"
    return None


def memory_category(candidate: dict[str, Any]) -> str:
    # A historical illness in a story is not a current health observation.
    if candidate.get("type") == "life_story":
        return "life_story"
    if candidate.get("sensitive") == "health":
        return "health"
    if candidate.get("type") == "event":
        return "episodic"
    return "core"


def _read_score(candidate: dict[str, Any], dimension: str) -> int:
    try:
        score = candidate[dimension]["score"]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"Missing {dimension}.score") from exc
    if type(score) is not int or not 0 <= score <= 2:
        raise ValueError(
            f"{dimension}.score must be an integer between 0 and 2"
        )
    return score


def calculate_memory_score(candidate: dict[str, Any], *, source_text: str = "") -> MemoryDecision:
    """Prioritize explicit requests and stable personal traits, never privacy bypasses.

    Health/financial candidates retain the existing score rule; a request to
    remember cannot grant consent or turn a weak health inference into evidence.
    Confidence never changes the numeric score. Only clearly reported content
    qualifies for the stable-trait shortcut.
    """
    scores = (
        _read_score(candidate, "personalization"),
        _read_score(candidate, "future_relevance"),
        _read_score(candidate, "persistence"),
    )
    total_score = sum(scores)
    category = memory_category(candidate)
    if refuses_memory(source_text):
        return MemoryDecision(total_score, False, category, "user_refused")
    if _UNKNOWN_PHOTO_DETAIL.fullmatch(source_text.strip()) and not requests_memory(source_text):
        return MemoryDecision(total_score, False, category, "unknown_photo_detail")
    if hypothetical_only(candidate, source_text):
        return MemoryDecision(total_score, False, category, "hypothetical_only")
    if not str(candidate.get("content", "")).strip():
        return MemoryDecision(total_score, False, category, "invalid_content")
    personal, future, persistence = scores
    protected = candidate.get("sensitive") in {"health", "financial"}
    if not protected and personal > 0 and requests_memory(source_text):
        return MemoryDecision(total_score, True, category, "explicit_request")
    if (not protected and category in {"core", "life_story"}
            and candidate.get("confidence") == "high" and personal > 0
            and persistence == 2):
        return MemoryDecision(total_score, True, category, "stable_personal_information")
    if (category == "episodic" and not protected and personal > 0 and future > 0
            and persistence > 0 and candidate.get("event_time") is not None
            and candidate.get("confidence") == "high"):
        return MemoryDecision(total_score, True, category, "dated_relevant_event")
    return MemoryDecision(total_score, personal > 0 and total_score >= MEMORY_THRESHOLD, category, "score")
