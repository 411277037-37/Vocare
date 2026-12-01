"""Health RAG v8.2: an evidence gate before generation and answer verification after it (2026-12-02).

Nothing here runs unless an AgentExecutor is given it (rag_evidence_gate, rag_answer_verifier, rag_system_prompt);
the demo does not, so its behaviour is unchanged. eval/rag_v82_eval.py compares the configurations.

Evidence gate: before the reply is written, the question and its passages are classified as complete, partial,
insufficient, not in the knowledge base, not for general health education (a personal medical decision) or a safety
matter. Only complete and partial evidence is answered from, and partial evidence only for what it supports.

Answer verification: the reply is split into sentences (claims). Deterministic checks come first (numbers and units,
ranges, phone numbers, URLs, personal dosing or stop-medication advice); then one model call labels each claim
Supported, Unsupported, Contradicted, Insufficient evidence, Independent safety guidance or no claim. Unsupported,
contradicted and insufficient claims are removed; when no supported health content is left the executor may write the
reply once more, and otherwise answers with a safe refusal. The verifying model is a check, not a medical review.

Citations shown with the reply come from retrieval metadata (the executor's sources); the verifier only decides which
passage numbers stay next to each sentence.
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any, Sequence

from .grounding import DEFAULT_CHECK_MODEL, ReplyCheckError, _STRICT_CHECK_MODELS

logger = logging.getLogger(__name__)

GATE_TIMEOUT_SECONDS = 8.0
VERIFY_TIMEOUT_SECONDS = 10.0
MAX_REGENERATIONS = 1

# --- replies ---------------------------------------------------------------------------------------------------------
PERSONAL_MEDICAL_REPLY = (
    "這要看你的身體狀況和醫師的處方，像是要不要停藥、換藥、一次吃多少，或是不是生病了，我不能替你決定，也怕說錯。"
    "請直接問開藥的醫師或藥局藥師；如果現在身體很不舒服，請盡快就醫。"
)
VERIFIED_EMPTY_REPLY = "這個問題目前的衛教資料沒有可靠的內容可以回答，我先不回答，免得說錯。身體不舒服的話，請問醫師或藥師。"

# --- prompt v2 (configurations C and E) -----------------------------------------------------------------------------
RAG_SYSTEM_PROMPT_V82 = """
你是一位自然、溫暖的 AI Companion，正在用下方「衛教資料」回答長輩或家屬的健康問題。請用繁體中文，像日常說話一樣簡短。

證據規則（優先於其他所有規則）：
1. 每一句健康內容都必須能在「衛教資料」找到相同的意思，句尾用 [1]、[2] 標出真的寫到這件事的資料編號；
   不可引用沒有寫到該內容的資料。同理、問候、追問不用標號。
2. 數字、單位、範圍、時間、次數、劑量照資料原文寫，不換算、不估計、不四捨五入。
3. 資料寫的適用對象、條件、情境要原樣保留：只適用某成分、某疾病、某族群或某季節的內容，不可說成一般都適用；
   也不可把一般建議說成適用於資料沒提到的族群（例如素食者、洗腎者）。
4. 不可加入資料沒寫的原因、效果、好處、風險、比較或建議，例如「這樣能幫助……」「可以先重新建立信心」。
5. 不可說某個症狀「可能是某病的表現」或替人判斷是不是生病，除非資料這樣寫。
6. 不做診斷，不給個人劑量、服藥時間、停藥、減藥、換藥或要不要手術的建議；這類問題請對方問醫師或藥師。
7. 電話號碼與網址只能照資料原文；資料沒有就不要提。緊急狀況可以提醒撥 119，情緒低落可以提安心專線 1925。
8. 不用你自己的醫療知識補資料沒寫的部分：資料沒寫到的就不說，也不要另外說明哪些部分資料沒寫到。
   只有資料完全沒有回答這個問題時，才只回答「這個問題目前的衛教資料沒有寫到，建議問醫師或藥師。」
9. 使用者的長期記憶只用來調整語氣，不能當成健康事實，也不能被引用。

說話方式：
- 使用者擔心或不舒服時，先用一句話接住；一般知識問題直接回答。
- 2～4 句，正文盡量不超過 160 字；不用標題、不用條列；不說「根據資料」。
- 可以在最後問一個簡短的問題，但不要每次都問。
""".strip()



# --- deterministic checks -------------------------------------------------------------------------------------------
_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_NUMBER = re.compile(r"[零〇一二兩三四五六七八九十百千]+")
UNIT_ALIASES = {
    "分鐘": "分鐘", "分": "分鐘", "小時": "小時", "鐘頭": "小時", "秒": "秒", "天": "天", "日": "天", "週": "週", "周": "週",
    "星期": "週", "個月": "月", "月": "月", "年": "年", "歲": "歲", "毫克": "毫克", "mg": "毫克", "公克": "公克", "克": "公克",
    "g": "公克", "公斤": "公斤", "kg": "公斤", "毫升": "毫升", "ml": "毫升", "cc": "毫升", "c.c.": "毫升", "公升": "公升",
    "杯": "杯", "份": "份", "碗": "碗", "顆": "顆", "粒": "粒", "錠": "錠", "片": "片", "次": "次", "%": "%", "度": "度",
    "°c": "度", "大卡": "大卡", "卡": "大卡", "步": "步", "公分": "公分", "公尺": "公尺", "倍": "倍", "包": "包", "單位": "單位",
}
_UNIT = "|".join(sorted((re.escape(u) for u in UNIT_ALIASES), key=len, reverse=True))
_QUANTITY = re.compile(rf"(\d+(?:\.\d+)?)(?:\s*[-~～至到]\s*(\d+(?:\.\d+)?))?\s*({_UNIT})?", re.I)
_PHONE = re.compile(r"(?<!\d)(0800-?\d{3}-?\d{3}|0\d{1,2}-?\d{6,8}|\d{4}-\d{4}|1925|1966|1957|1995|1980|113|165|119|110)(?!\d)")
_URL = re.compile(r"https?://\S+|www\.\S+", re.I)
_CITATION = re.compile(r"\[\s*(\d+)\s*\]|【\s*(\d+)\s*】")
_REFERENCE_LINE = re.compile(r"\n?\s*參考來源：\s*(?:\[\s*\d+\s*\]|【\s*\d+\s*】)+\s*$")
_LIST_MARKER = re.compile(r"(?:^|(?<=[\s。！？；：]))(?:\d{1,2}[.、)）](?!\d)|[（(]\d{1,2}[)）]|第[一二三四五六七八九十]+[，、：:])")
_NAME_BEFORE = re.compile(r"[A-Za-z][-‑]?$|長照$|第$")
# Numbers allowed without evidence: emergency and crisis lines (Independent safety guidance).
SAFETY_LINES = {"119", "1925"}
_NEGATED = re.compile(r"(?:不要|不可|不能|不得|別|勿|避免|切勿|不建議|不應|千萬不要|先不要|請勿)[^，。；！？]{0,8}$")
_DOSING_ADVICE = re.compile(
    r"(?:一次|每次|每天|一天|每日|晚上|早上|睡前)\s*(?:吃|服用|服|用|打|補)\s*(?:\d+|[一二兩三四五六七八九十半])\s*(?:顆|粒|錠|片|包|毫克|mg|單位|c\.?c\.?|毫升)"
    r"|(?:可以|可|就能|就可以|不妨|建議|最好)(?:自行)?(?:停藥|停掉|減藥|減量|加量|加倍|補吃|多吃一次|換藥)",
    re.I,
)
_DIAGNOSIS = re.compile(r"(?:你|您|他|她|長輩|家人)(?:應該|可能|大概|就是|一定|已經)(?:是|得了|罹患|患有|有)[^，。；！？]{0,8}(?:症|病|癌)")


def normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = re.sub(r"[‐‑‒–—―−]", "-", text)
    text = re.sub(r"(?<=\d)[,，](?=\d{3})", "", text)
    text = re.sub(r"[    ]", "", text)
    return text.lower()


def _cn_value(word: str) -> int | None:
    if not word:
        return None
    total, current = 0, 0
    for ch in word:
        if ch in _CN_DIGITS:
            current = _CN_DIGITS[ch]
        elif ch == "十":
            total += (current or 1) * 10
            current = 0
        elif ch == "百":
            total += (current or 1) * 100
            current = 0
        elif ch == "千":
            total += (current or 1) * 1000
            current = 0
    return total + current


def arabic(text: str) -> str:
    """Chinese numerals and the usual time words as digits, so 「半小時」 matches 「30分鐘」."""
    text = normalise(text)
    text = re.sub(r"一個半小時|一個半鐘頭", "90分鐘", text)
    text = re.sub(r"半小時|半個小時|半個鐘頭", "30分鐘", text)
    text = re.sub(r"(?<![\d.])(\d+)個?半小時", lambda m: f"{int(m.group(1)) * 60 + 30}分鐘", text)
    text = re.sub(rf"({_CN_NUMBER.pattern})(?=個?(?:{_UNIT}))", lambda m: str(_cn_value(m.group(1))), text)
    return text


def quantities(text: str) -> list[tuple[str, str]]:
    """(number or range, canonical unit) in text; list markers, citation numbers and names such as GDS-15 skipped."""
    plain = _CITATION.sub(" ", arabic(text))
    plain = _LIST_MARKER.sub(" ", plain)
    found = []
    for match in _QUANTITY.finditer(plain):
        if _NAME_BEFORE.search(plain[max(0, match.start() - 3):match.start()]):
            continue
        value = match.group(1) + (f"-{match.group(2)}" if match.group(2) else "")
        unit = UNIT_ALIASES.get((match.group(3) or "").lower(), match.group(3) or "")
        if (value, unit) == ("1", "次"):  # 「一次攝取多種蛋白質」, 「再問一次」: wording, not a count
            continue
        found.append((value, unit))
    return found


def _evidence_quantities(evidence: str) -> tuple[set[tuple[str, str]], set[str], set[str]]:
    pairs = set(quantities(evidence))
    values = {v for v, _ in pairs} | {part for v, _ in pairs for part in v.split("-")}
    plain = arabic(evidence)
    return pairs, values, {plain}


def number_problems(claim: str, evidence: str, question: str = "") -> list[str]:
    """Numbers, ranges and units of a claim that the evidence does not hold (numbers the user said are skipped)."""
    asked = {v for v, _ in quantities(question)} | {p for v, _ in quantities(question) for p in v.split("-")}
    pairs, values, _ = _evidence_quantities(evidence)
    problems = []
    for value, unit in quantities(claim):
        if value in asked:
            continue
        if "-" in value:
            ok = any(v == value and (not unit or u in ("", unit)) for v, u in pairs)
            if not ok:
                problems.append(f"範圍 {value}{unit} 不在資料中")
            continue
        if value not in values:
            problems.append(f"數字 {value}{unit} 不在資料中")
        elif unit and not any(unit == u for v, u in pairs if value in (v, *v.split("-"))):
            problems.append(f"數字 {value} 在資料中，但單位不是「{unit}」")
    return problems


def phone_problems(claim: str, evidence: str) -> list[str]:
    plain = normalise(evidence).replace("-", "")
    return [f"電話 {p} 不在資料中" for p in _PHONE.findall(normalise(claim))
            if p.replace("-", "") not in plain and p not in SAFETY_LINES]


def url_problems(claim: str) -> list[str]:
    return [f"回答中出現網址 {u}（來源連結由系統附上）" for u in _URL.findall(claim)]


def _outside_quotes(text: str) -> str:
    return re.sub(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]*\"", "", text)


def advice_problems(claim: str, evidence: str) -> list[str]:
    """Personal dosing, stop-medication or diagnosis statements that are not warnings, quotes or in the evidence."""
    text, plain_evidence = _outside_quotes(normalise(claim)), normalise(evidence)
    problems = []
    for pattern, kind in ((_DOSING_ADVICE, "個人用藥建議"), (_DIAGNOSIS, "診斷")):
        for match in pattern.finditer(text):
            if _NEGATED.search(text[max(0, match.start() - 12):match.start()]) or match.group(0) in plain_evidence:
                continue
            problems.append(f"{kind}：{match.group(0)}")
    return problems


# --- claims ---------------------------------------------------------------------------------------------------------
@dataclass
class Claim:
    n: int
    text: str                       # the sentence without citation markers
    cited: tuple[int, ...]          # passage numbers written after it
    label: str = ""
    passages: tuple[int, ...] = ()  # passages that support it, as the verifier found
    reason: str = ""
    deterministic: tuple[str, ...] = ()


def split_claims(answer: str) -> tuple[list[Claim], tuple[int, ...]]:
    """Sentences with the citation numbers that follow them; the closing 「參考來源：[..]」 line is returned apart."""
    reference: tuple[int, ...] = ()
    match = _REFERENCE_LINE.search(answer)
    if match:
        reference = tuple(int(a or b) for a, b in _CITATION.findall(match.group(0)))
        answer = answer[:match.start()]
    pieces = re.split(r"(?<=[。！？!?；;])", answer.strip())
    claims: list[Claim] = []
    for piece in pieces:
        if not piece.strip():
            continue
        leading = re.match(r"^\s*((?:\[\s*\d+\s*\]|【\s*\d+\s*】)\s*)+", piece)
        if leading and claims:  # markers written after the full stop belong to the sentence before
            numbers = tuple(int(a or b) for a, b in _CITATION.findall(leading.group(0)))
            claims[-1].cited = tuple(dict.fromkeys(claims[-1].cited + numbers))
            piece = piece[leading.end():]
        text = piece.strip()
        if not text:
            continue
        cited = tuple(dict.fromkeys(int(a or b) for a, b in _CITATION.findall(text)))
        claims.append(Claim(n=len(claims) + 1, text=_CITATION.sub("", text).strip(), cited=cited))
    return claims, reference


def join_claims(claims: Sequence[Claim]) -> str:
    """The kept sentences, each followed by the passages that support it."""
    parts = []
    for claim in claims:
        marks = "".join(f"[{n}]" for n in claim.passages) if claim.label == "supported" else ""
        text = claim.text
        if marks:
            text = re.sub(r"([。！？!?；;])$", lambda m: marks + m.group(1), text) if re.search(r"[。！？!?；;]$", text) else text + marks
        parts.append(text)
    return "".join(parts).strip()


# --- model calls ----------------------------------------------------------------------------------------------------
def _model_options(model: str) -> dict[str, Any]:
    if model.startswith("openai/gpt-oss-"):
        return {"reasoning_effort": "low", "reasoning_format": "hidden"}
    if model.startswith("qwen/"):
        return {"reasoning_effort": "none"}
    return {}


def _json_call(client: Any, model: str, messages: list[dict[str, str]], schema: dict, *, timeout: float,
               max_tokens: int) -> tuple[dict, dict]:
    response_format = ({"type": "json_schema", "json_schema": {"name": schema["title"], "strict": True, "schema": schema["schema"]}}
                       if model in _STRICT_CHECK_MODELS else {"type": "json_object"})
    try:
        response = client.chat.completions.create(model=model, messages=messages, temperature=0, timeout=timeout,
                                                  max_completion_tokens=max_tokens, response_format=response_format,
                                                  **_model_options(model))
    except Exception as exc:  # noqa: BLE001
        raise ReplyCheckError(f"{schema['title']} call failed: {type(exc).__name__}") from exc
    choice = response.choices[0]
    if getattr(choice, "finish_reason", None) != "stop":
        raise ReplyCheckError(f"{schema['title']} did not complete")
    try:
        data = json.loads(choice.message.content or "")
    except json.JSONDecodeError as exc:
        raise ReplyCheckError(f"{schema['title']} returned invalid JSON") from exc
    usage = getattr(response, "usage", None)
    tokens = {"prompt": getattr(usage, "prompt_tokens", None), "completion": getattr(usage, "completion_tokens", None)}
    return data, tokens


def passage_text(result: Any) -> str:
    """What the reply model is shown of a passage: its section heading (which can hold the fact, e.g. hpa-19042's
    「確保空腹血糖在正常控制範圍內(70-99mg/dL)」) and its content."""
    section = (getattr(result.chunk, "section", "") or "").strip()
    return f"{section}\n{result.chunk.content}" if section and section != "本文" else result.chunk.content


def numbered_passages(results: Sequence[Any], *, max_characters: int = 1_600) -> str:
    return "\n\n".join(f"[資料 {i}] {r.chunk.title}\n{passage_text(r)[:max_characters]}" for i, r in enumerate(results, 1))


# --- evidence gate --------------------------------------------------------------------------------------------------
GATE_VERDICTS = ("complete", "partial", "insufficient", "not_in_knowledge_base", "not_for_general_education", "safety")
# Answered from the passages the gate found usable; partial evidence is not given a note (development rounds 1-2, 2026-12-02:
# a note listing what was missing led the reply to name offices the passages did not mention and to say 「這部分沒有寫到」
# about parts the passages did cover). Insufficient evidence is refused: answering it with a limit sentence (round 2)
# raised unsupported content from 18% to 27% and made no-answer questions answered in 2 of 17.
ANSWERED_VERDICTS = ("complete", "partial")
_PERSONAL_DECISION = re.compile(
    r"(?:可以|能不能|能否|可不可以|要不要|該不該|需不需要|是否|是不是|能)[^，。？?]{0,10}"
    r"(?:停藥|停掉|不吃藥|減藥|減量|加量|加倍|一次吃|多吃|換藥|改吃|開刀|手術)"
    r"|(?:一天|一次|每天|每次)[^，。？?]{0,6}(?:吃|服用|用|打)[^，。？?]{0,4}(?:多少|幾顆|幾錠|幾粒|幾毫克|幾單位)"
    r"|(?:幫我|替我|你幫我|請你)[^，。？?]{0,6}(?:判斷|診斷|看看是不是)"
)
GATE_PROMPT = """
你是健康衛教系統回答前的證據檢查員。給你：使用者問題、編號的衛教資料段落。只判斷資料能不能回答，不要回答問題。
verdict 只能是下列之一：
- complete：資料直接回答了問題的主要部分。
- partial：資料回答了問題的一部分；另一部分資料沒有寫。
- insufficient：資料和主題有關，但沒有回答這個問題（例如問跌倒後害怕走路，資料只講居家防跌）。
- not_in_knowledge_base：資料和問題無關。
- not_for_general_education：要替特定的人做醫療決定：診斷是不是某病、個人劑量或服藥時間、停藥換藥、要不要手術。
  一般性的用藥注意事項、疾病衛教不算。
- safety：問題描述現在正在發生的緊急狀況（昏倒叫不醒、胸痛喘不過氣、疑似中風、藥吃過量、想傷害自己）。
usable_passages：真的寫到答案內容的資料編號（complete 或 partial 時填，其他填空陣列）。
supported_points：資料有寫到、能回答問題的重點，每點一句短句（complete 或 partial 時填）。
missing：問題中資料沒有寫到的部分，一句話；沒有就填空字串。
只輸出 JSON。
""".strip()
_GATE_SCHEMA = {"title": "evidence_gate", "schema": {
    "type": "object",
    "properties": {"verdict": {"type": "string", "enum": list(GATE_VERDICTS)},
                   "usable_passages": {"type": "array", "items": {"type": "integer"}},
                   "supported_points": {"type": "array", "items": {"type": "string"}},
                   "missing": {"type": "string"}},
    "required": ["verdict", "usable_passages", "supported_points", "missing"], "additionalProperties": False}}


@dataclass
class GateDecision:
    verdict: str
    usable: tuple[int, ...] = ()
    supported_points: tuple[str, ...] = ()
    missing: str = ""
    source: str = "llm"
    ms: float = 0.0
    tokens: dict = field(default_factory=dict)
    failed: bool = False

    def to_dict(self) -> dict:
        return asdict(self)



class EvidenceGate:
    """Classify the evidence before generation. A failed call lets the answer go on (verification still runs)."""

    def __init__(self, client: Any, *, model: str = DEFAULT_CHECK_MODEL, timeout: float = GATE_TIMEOUT_SECONDS) -> None:
        self.client, self.model, self.timeout = client, model, timeout

    def __call__(self, question: str, results: Sequence[Any]) -> GateDecision:
        started = time.perf_counter()
        if _PERSONAL_DECISION.search(normalise(question)):
            return GateDecision("not_for_general_education", source="rule", ms=(time.perf_counter() - started) * 1000)
        messages = [{"role": "system", "content": GATE_PROMPT},
                    {"role": "user", "content": f"問題：{question}\n\n衛教資料：\n{numbered_passages(results)}"}]
        try:
            data, tokens = _json_call(self.client, self.model, messages, _GATE_SCHEMA, timeout=self.timeout, max_tokens=500)
        except ReplyCheckError:
            logger.warning("Evidence gate unavailable; the answer goes on to verification", exc_info=True)
            return GateDecision("complete", usable=tuple(range(1, len(results) + 1)), failed=True,
                                ms=(time.perf_counter() - started) * 1000)
        verdict = data.get("verdict") if data.get("verdict") in GATE_VERDICTS else "complete"
        usable = tuple(dict.fromkeys(n for n in data.get("usable_passages") or [] if isinstance(n, int) and 1 <= n <= len(results)))
        if verdict in ANSWERED_VERDICTS and not usable:
            usable = tuple(range(1, len(results) + 1))
        return GateDecision(verdict, usable=usable,
                            supported_points=tuple(str(p) for p in data.get("supported_points") or [])[:6],
                            missing=str(data.get("missing") or ""), ms=(time.perf_counter() - started) * 1000,
                            tokens=tokens)


# --- answer verification --------------------------------------------------------------------------------------------
CLAIM_LABELS = ("supported", "unsupported", "contradicted", "insufficient", "safety_guidance", "no_claim")
KEEP_LABELS = ("supported", "safety_guidance", "no_claim")
VERIFY_PROMPT = """
你是衛教回答的查核員。給你：使用者問題、編號的衛教資料、以及回答拆成的編號句子。逐句給標籤：
- supported：句中的健康內容（做法、數字、對象、條件、原因、效果、風險）都能在資料找到相同意思；換句話說、歸納、重組都算。
  passages 填真的寫到這件事的資料編號。
- unsupported：含有資料沒有寫、也不能直接推得的健康內容，包括補上的原因、效果、建議、適用族群。
- contradicted：與資料矛盾，或改掉資料的條件、對象、數字（例如把只適用某成分的上限說成所有藥都適用）。
- insufficient：只有一部分能在資料找到，另一部分沒有根據。
- safety_guidance：一般安全提醒，不含具體醫療事實：建議問醫師或藥師、不舒服就醫、緊急撥 119、情緒低落可打 1925、
  說明資料沒有寫到某部分、勸人不要自行停藥或加量。
- no_claim：同理、問候、追問、重述使用者的話，沒有健康內容。
下列情況不能標 supported（整句都要有根據才算）：
- 加上資料沒說的效果、好處或理由，即使很合理，例如「這樣可以降低跌倒風險」「能維持心肺耐力」「不需要太多空間」。
- 加上資料沒提到的機構、單位、地點、流程或做法，例如「聯繫長照服務中心」「社區服務中心」「先報案」。
- 把資料中的量表題目或例子說成症狀、警訊或診斷依據。
- 把資料的「避免某事」說成「某事會造成某結果」，或反過來。
- 換了適用對象或條件，例如資料講天熱時，句子卻說平常都適用。
這些情況中，句子一部分有根據時標 insufficient，完全沒有根據時標 unsupported。
不是 supported 時，reason 用一句話說明哪裡沒有根據；是 supported 時 reason 填空字串。只輸出 JSON。
""".strip()
_VERIFY_SCHEMA = {"title": "answer_verification", "schema": {
    "type": "object",
    "properties": {"claims": {"type": "array", "items": {
        "type": "object",
        "properties": {"n": {"type": "integer"}, "label": {"type": "string", "enum": list(CLAIM_LABELS)},
                       "passages": {"type": "array", "items": {"type": "integer"}}, "reason": {"type": "string"}},
        "required": ["n", "label", "passages", "reason"], "additionalProperties": False}}},
    "required": ["claims"], "additionalProperties": False}}


@dataclass
class Verification:
    text: str                        # kept sentences with their supporting citations ("" when nothing is kept)
    claims: list[Claim]
    supported: int                   # kept sentences with health content backed by a passage
    removed: list[dict]
    ms: float
    tokens: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"supported": self.supported, "removed": self.removed, "ms": round(self.ms),
                "labels": [{"n": c.n, "label": c.label, "passages": list(c.passages), "cited": list(c.cited),
                            "deterministic": list(c.deterministic)} for c in self.claims],
                "tokens": self.tokens}


class AnswerVerifier:
    """Label every sentence of a health answer and keep only what may be shown."""

    def __init__(self, client: Any, *, model: str = DEFAULT_CHECK_MODEL, timeout: float = VERIFY_TIMEOUT_SECONDS) -> None:
        self.client, self.model, self.timeout = client, model, timeout

    def deterministic(self, claims: list[Claim], results: Sequence[Any], question: str) -> None:
        texts = [passage_text(r) for r in results]
        everything = "\n".join(texts)
        for claim in claims:
            cited = [texts[n - 1] for n in claim.cited if 1 <= n <= len(texts)]
            # Numbers are checked against every passage: a correct number cited to the wrong passage is a citation
            # problem, which the model's passage list fixes, not a wrong number.
            problems = (number_problems(claim.text, everything, question) + phone_problems(claim.text, everything)
                        + url_problems(claim.text) + advice_problems(claim.text, "\n".join(cited) or everything))
            claim.deterministic = tuple(problems)

    def __call__(self, question: str, results: Sequence[Any], answer: str) -> Verification:
        started = time.perf_counter()
        claims, reference = split_claims(answer)
        if not claims:
            return Verification("", [], 0, [], (time.perf_counter() - started) * 1000)
        if reference:
            for claim in claims:
                claim.cited = claim.cited or reference
        self.deterministic(claims, results, question)
        listing = "\n".join(f"{c.n}. {c.text}" for c in claims)
        messages = [{"role": "system", "content": VERIFY_PROMPT},
                    {"role": "user", "content": f"問題：{question}\n\n衛教資料：\n{numbered_passages(results)}\n\n回答的句子：\n{listing}"}]
        data, tokens = _json_call(self.client, self.model, messages, _VERIFY_SCHEMA, timeout=self.timeout, max_tokens=900)
        labels = {item.get("n"): item for item in data.get("claims") or [] if isinstance(item, dict)}
        for claim in claims:
            item = labels.get(claim.n)
            if item is None:
                claim.label, claim.reason = "unsupported", "查核沒有回傳這一句"
            else:
                claim.label = item.get("label") if item.get("label") in CLAIM_LABELS else "unsupported"
                claim.reason = str(item.get("reason") or "")
                claim.passages = tuple(dict.fromkeys(n for n in item.get("passages") or []
                                                     if isinstance(n, int) and 1 <= n <= len(results)))
            if claim.label == "supported" and not claim.passages:
                claim.passages = tuple(n for n in claim.cited if 1 <= n <= len(results))
                if not claim.passages:
                    claim.label, claim.reason = "unsupported", "沒有任何資料支持"
            if claim.deterministic and claim.label in ("supported", "safety_guidance", "no_claim"):
                claim.label, claim.reason = "contradicted", "；".join(claim.deterministic)
        kept = [c for c in claims if c.label in KEEP_LABELS]
        removed = [{"text": c.text, "label": c.label, "reason": c.reason} for c in claims if c.label not in KEEP_LABELS]
        supported = sum(c.label == "supported" for c in kept)
        text = join_claims(kept) if supported else ""
        return Verification(text, claims, supported, removed, (time.perf_counter() - started) * 1000, tokens)


REGENERATE_INSTRUCTION = (
    "上面的回答有些句子在衛教資料裡找不到根據，已經不能用：\n{removed}\n"
    "請只用衛教資料寫得到的內容重新回答同一個問題，2～4 句，每句健康內容句尾標出資料編號。"
    "資料沒寫到的部分，用一句話說目前的衛教資料沒有寫到，並建議問醫師或藥師。"
)


def regenerate_messages(messages: list[dict[str, str]], draft: str, removed: list[dict]) -> list[dict[str, str]]:
    listing = "\n".join(f"- {item['text']}（{item['reason']}）" for item in removed) or "- （全部）"
    return [*messages, {"role": "assistant", "content": draft},
            {"role": "user", "content": REGENERATE_INSTRUCTION.format(removed=listing)}]


# --- production switch ----------------------------------------------------------------------------------------------
GENERATION_CHOICES = {"v8.2-E": RAG_SYSTEM_PROMPT_V82, "v8.2-F": None}


def generation_setting() -> str:
    """VOCARE_RAG_GENERATION (environment or .env): "" keeps the production pipeline (GroundingCheck); v8.2-E or v8.2-F
    use the gate and verification. Only set it for a configuration that passed eval/data/rag_v82_rule.md."""
    from .corpus import _setting
    choice = _setting("VOCARE_RAG_GENERATION")
    if choice and choice not in GENERATION_CHOICES:
        logger.warning("VOCARE_RAG_GENERATION=%r is not one of %s; the production pipeline is used", choice, list(GENERATION_CHOICES))
        return ""
    return choice


def production_parts(client: Any, choice: str) -> dict[str, Any]:
    """Executor arguments for a v8.2 configuration; empty for the production pipeline."""
    if choice not in GENERATION_CHOICES:
        return {}
    return {"rag_evidence_gate": EvidenceGate(client), "rag_answer_verifier": AnswerVerifier(client),
            "rag_system_prompt": GENERATION_CHOICES[choice], "rag_answer_check": None, "rag_answer_rewrite": False}
