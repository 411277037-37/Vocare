"""Delete the parts of a health-education answer that its passages do not support.

Each citation scope lists exact fragments its own passages neither state nor directly imply;
adjacent claims citing the same sources share a call. The check only returns verbatim deletions
(eval/data/rag_grounding_rule.md); the executor validates rewrites and edited text before delivery.
Failed checks are distinct from checks that found no unsupported fragments.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.llm.groq_provider import is_groq_json_generation_error


logger = logging.getLogger(__name__)

# On since 2026-10-25: DEV and the one held-out confirmation passed (eval/data/rag_grounding_rule.md,
# eval/results/rag_grounding_choice_20261025.json).
USE_RAG_ANSWER_CHECK = True
# Rewrite once before deleting; on since 2026-10-25, after DEV and the one held-out confirmation passed
# (eval/data/rag_fluency_rule.md, eval/results/rag_fluency_choice_20261025.json).
USE_RAG_ANSWER_REWRITE = True
# A cited tip in chat turns; off until its confirmation passes (eval/data/chat_health_tip_rule.md).
USE_CHAT_HEALTH_TIPS = False
# Check chat replies for self-made health advice; on since 2026-10-27, after DEV and the one held-out
# confirmation passed (eval/data/chat_advice_check_rule.md, eval/results/chat_advice_check_choice_20261027.json).
# With it on, chat replies are generated whole and checked before they are shown or spoken.
USE_CHAT_ADVICE_CHECK = True
# A different model from the Final LLM (gpt-oss-20b): it does not share that model's rate limit, does
# not spend time on hidden reasoning, and answered the DEV checks in about 350 ms.
DEFAULT_CHECK_MODEL = "qwen/qwen3.8-27b"
CHECK_TIMEOUT_SECONDS = 8.0
# https://console.groq.com/docs/structured-outputs#supported-models
_STRICT_CHECK_MODELS = {"qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"}
_CHECK_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "reply_check",
        "strict": True,
        "schema": {
            "type": "object",
            "properties": {"remove": {"type": "array", "items": {"type": "string"}}},
            "required": ["remove"],
            "additionalProperties": False,
        },
    },
}
_CITATION = re.compile(r"\[\s*\d+\s*\]|【\s*\d+\s*】")
_HAN = re.compile(r"[一-鿿]")

ANSWER_CHECK_PROMPT = """
你是衛教回答的查核員。給你：問題、衛教資料、回答。找出回答中衛教資料沒有寫、也不能從資料直接推得的內容：
醫療事實、數字、時間、溫度、份量、原因、好處、效果或效果強弱、風險、比較、建議做法、系統做不到的服務。
下列不算：同理或問候、重述問題、建議詢問醫師或藥師、提醒撥打 119、說這部分沒有可靠資訊、引用編號。
意思相同只是換句話說的，算有根據。
資料中的適用對象、情境與前提不能省略或移用到別的情境；不符合本輪問題的照護措施也要列出。
位置、對象與條件都必須有明文依據，不能因為合理就自行補上；半句資料缺少的地點或動作也不能猜。
健康敘述有句中引用時，只能用該句引用的資料支持它，不可拿其他段落替錯誤引用補證據。
即使敘述出現在問題中，只要標示了衛教引用，也必須核對所引資料，不能用「重述問題」免查。
只有文末「參考來源」總列、句中沒有引用的敘述，才使用總列的資料範圍核對。
引用不支持內容時，列出該句的實質敘述，不要只列引用編號；同句其他有根據的內容可保留。
每一項都要逐字複製回答裡的片段（最短、能完整刪掉那個說法的連續文字，例如句中的「，這樣可以有效降低風險」
或整句），不要改字。沒有就回傳空陣列。
只輸出 JSON：{"remove": ["回答中的原文片段", ...]}
沒有問題也必須輸出 {"remove": []}，不可省略 remove 或只輸出 {}。
""".strip()


# Chat turns have no passages, so health content in a chat reply is the model's own.
# Also reject claims of physical presence or actions this chat cannot perform.
CHAT_ADVICE_CHECK_PROMPT = """
你是聊天回覆的查核員。這是一般聊天，沒有任何衛教資料可以當根據。給你：使用者說的話、回覆。
找出回覆中 AI 自己加上的健康內容：
- 健康、飲食、喝水、用藥、睡眠或保暖、避暑方面的建議、提醒或做法，包括用問句或選項提出的
  （「要不要…」「有沒有試過…」「有沒有想過…」「你會穿厚外套還是開暖氣？」「想嘗試哪種蔬菜料理？」）；
- 主動說要提供這類方法，即使沒說出內容（「我可以陪你聊聊怎麼…」「我們一起想想怎麼調整」「想知道一些簡單的方法嗎？」
  「我可以幫你想想什麼時候吃比較好」「想要建議的話我可以一起想」）；
- 食物、飲料、營養品、藥、睡眠或休息對身體的好處、作用、重要性或營養說法（「很營養」「很健康」「富含維生素C」「休息很重要」）；
- 對身體狀況或病因的推測（「可能是缺水」「可能跟壓力有關」）。
也要找出使用者或已提供背景沒有說過、回覆卻當成事實的人物、行為、物件特徵、場景、時間或共同經歷。
問句中的預設也算：使用者只說孫子在學校做卡片，不能問成「你們一起做卡片的時候…」；
只說看見小鳥，不能自行說牠飛來飛去或在唱歌。列出整個錯誤預設，不要只列人稱代詞。
允許自然回應使用者已明說的感受、轉述已提供的事情，以及開放詢問尚未提供的細節
（例如「牠是什麼樣子？」）；一般性的鼓勵不算虛構情節。
先前助理自行猜測的內容不算使用者確認的事實；背景標示未確認時，不可當成本人確定的經歷。
使用者只是分享、沒有要求辨認時，若回覆反過來要求對方辨認物種、精確年份或人名，也列出該問句；
例如「牠是什麼種類的鳥？」。詢問外觀、經過或想分享的事情，不算考知識或記憶，不要刪除。
也要檢查接話方式：
- 一次最多問一個容易回答的問題；有多個問題時，保留最貼近本輪分享、尚未回答的那個，列出其餘完整問句。
  轉述使用者提供的問句不算新的提問；同一個問題提供兩個簡單選項也不算多問。
- 二選一若把不同面向的特徵、行為或主詞當成對立選項，列出完整問句；外觀與動作不能互相比較。
  例如「杯子是白色，還是正放在桌上？」把顏色與位置這兩個可同時成立的事實混成二選一，必須列出整句。
  邀請選擇「想聊哪個主題」可以提供不同話題，不屬於這種錯誤。
- 請使用者描述實際場景時採開放提問，不要替畫面或他人行為編出兩個選項讓對方選；列出該引導問句。
  詢問使用者自己的偏好、意願或想聊的話題，可以提供選項。
- 使用者本輪或先前已明說的感受、喜好或經過，不要再問一次；列出該重複問句。
  使用者已說很開心時，可以詢問尚未提供的外觀或故事；開放邀請多聊，不算重問感受。
- 若主詞或受詞錯置，導致誰喜歡什麼、誰有某種感受不清楚，列出該錯誤片段，供重寫恢復自然語序。
  例如「你說這本相簿很喜歡」省略了喜歡的人，必須列出該片段，讓重寫改成「你很喜歡這本相簿」。
  即使可以猜出意思，這種「你說／你提到＋物件＋很喜歡」的語序仍須修正；問候與感嘆不要列出。
下列不算，不要列出：同理、關心、問候；稱讚使用者本人（「你很注重健康」）；重述使用者的話（「你今天忘了喝水」）；
詢問尚未提供的狀況、經過或喜好（什麼時候開始、持續多久、喝了多少、吃了什麼、喜歡哪種、有沒有其他感覺）；
建議告訴家人、詢問醫師、藥師或牙醫、撥打 119；邀請休息一下或坐下來；
建議使用者自己或和親友散步、聽音樂、聊天等活動。
另外必須列出 AI 虛構自己能做到的事情：實體到場、陪同外出、在身旁扶人或拿東西、
即時看見或聽見使用者現場、替使用者播放音樂、打電話或聯絡家人。
「我們一起去散步」「我陪你出門」「我現在幫你播放音樂」都算做不到的承諾，連同完整承諾片段列出。
「我在這裡聽你說」「我可以陪你聊散步的見聞」、詢問使用者看到或聽到什麼、
明確說明自己「不能／無法」實體陪同或播放音樂，以及引述他人的話或明確假設的創作情境，
不算虛構實體能力，不要列出。
每一項都要逐字複製回覆裡的片段（最短、能完整刪掉那個說法的連續文字，例如句中的「，順便補充水分」或整句），
不要改字。算數的說法和不算的內容在同一句時，只列算數的那一段：「要不要先休息一下，讓身體好好恢復？」只列
「，讓身體好好恢復」。沒有就回傳空陣列。
只輸出 JSON：{"remove": ["回覆中的原文片段", ...]}
沒有問題也必須輸出 {"remove": []}，不可省略 remove 或只輸出 {}。
""".strip()


def chat_check_messages(question: str, passages: str, answer: str) -> list[dict[str, str]]:
    prompt = CHAT_ADVICE_CHECK_PROMPT
    try:
        context = json.loads(passages)
    except (json.JSONDecodeError, TypeError):
        context = None
    if (isinstance(context, dict) and context.get("context_type") == "photo_chat"
            and isinstance(context.get("photo"), dict)):
        from app.reminiscence.context import PHOTO_CHECK_RULES
        prompt += "\n\n" + PHOTO_CHECK_RULES
    return [{"role": "system", "content": prompt},
            {"role": "user", "content": f"使用者說：{question}\n\n"
             f"已提供的對話／背景（只供比對事實，沒有衛教資料）：\n{passages or '無'}\n\n回覆：\n{answer}"}]


def check_messages(question: str, passages: str, answer: str) -> list[dict[str, str]]:
    return [{"role": "system", "content": ANSWER_CHECK_PROMPT},
            {"role": "user", "content": f"問題：{question}\n\n{passages}\n\n回答：\n{answer}"}]


class ReplyCheckError(RuntimeError):
    """The draft was not validated; callers must not treat this as a pass."""


def parse_fragments(raw: str | None, answer: str, *, strict: bool = False) -> list[str]:
    """Fragments that occur verbatim in the answer and carry text, longest first."""
    try:
        values = json.loads(raw or "")
    except (json.JSONDecodeError, TypeError) as exc:
        if strict:
            raise ReplyCheckError("Reply check returned invalid JSON") from exc
        return []
    if strict and isinstance(values, dict) and set(values) != {"remove"}:
        raise ReplyCheckError("Reply check returned missing or unexpected fields")
    items = values.get("remove") if isinstance(values, dict) else None
    return normalize_fragments(items, answer, strict=strict)


def normalize_fragments(items: object, answer: str, *, strict: bool = False) -> list[str]:
    """Apply the same verbatim-fragment contract to SDK and callable checks."""
    if not isinstance(items, list):
        if strict:
            raise ReplyCheckError("Reply check returned no fragment list")
        return []
    if strict and any(not isinstance(item, str) for item in items):
        raise ReplyCheckError("Reply check returned invalid fragments")
    found = {_align_fragment(_trim(item), answer) for item in items if isinstance(item, str)}
    usable = {item for item in found if item and item in answer
              and any(char.isalnum() for char in _CITATION.sub("", item))}
    if strict and usable != found:
        raise ReplyCheckError("Reply check flagged fragments that cannot be applied")
    return sorted(usable, key=len, reverse=True)


def _trim(fragment: str) -> str:
    """Never cut a citation in half: drop a partial [n] / 【n】 at either edge of a fragment."""
    fragment = fragment.strip()
    fragment = re.sub(r"^[\d\s]*[\]】]", "", fragment)
    fragment = re.sub(r"[\[【][\d\s]*$", "", fragment)
    return fragment.strip()


_EDGE = r"(?:[，、；。：！？\s]|\[\s*\d+\s*\]|【\s*\d+\s*】)+"
_LEADING_EDGE, _TRAILING_EDGE = re.compile("^" + _EDGE), re.compile(_EDGE + "$")
_BLANK = r"[\s\u200b]"
# Shorter recovered text could sit inside an unrelated word ("好" in "睡不好").
_MIN_ALIGNED_CHARS = 4


def _only_span(text: str, answer: str) -> str | None:
    """The one span of the answer that reads as text when blank characters are ignored."""
    chars = [char for char in text if not re.fullmatch(_BLANK, char)]
    if not chars:
        return None
    spans = re.findall((_BLANK + "*").join(map(re.escape, chars)), answer)
    return spans[0] if len(spans) == 1 else None


def _align_fragment(fragment: str, answer: str) -> str:
    """Recover the one verbatim span when the check copied a fragment almost, but not exactly.

    Each of these was live on 2026-11-10 and withheld a whole answer: "、平衡能力" for
    "肌力與平衡能力"; "，這樣能降低…的機率" for "。這樣能降低…的機率。"; "…的成分[5]" for
    "…的成分[3][5]"; and an ordinary space where the reply has U+202F. Only marks, citations and
    blanks at the fragment's edges and blanks inside it may differ, and the text must occur
    exactly once; anything ambiguous, absent or very short stays unusable.
    """
    if fragment in answer:
        return fragment
    trailing, leading = _TRAILING_EDGE.sub("", fragment), _LEADING_EDGE.sub("", fragment)
    for text in dict.fromkeys((fragment, trailing, leading, _TRAILING_EDGE.sub("", leading))):
        span = _only_span(text, answer)
        if span is None:
            continue
        start = answer.index(span)
        if fragment.startswith("、") and start and answer[start - 1] in "與和及、":
            return answer[start - 1] + span
        if sum(not re.fullmatch(_BLANK, char) for char in span) >= _MIN_ALIGNED_CHARS:
            return span
    return fragment


_CHAT_QUOTE = re.compile(r'「[^」]*」|『[^』]*』|“[^”]*”|"(?:\\.|[^"\\])*"', re.S)
_CHAT_QUESTION = re.compile(r"[^。！？?!\n]*[？?]+")
_CHAT_CHOICE_INTENT = re.compile(
    r"(?:你|您)(?:還|再|現在|比較|更|最|先|會)?(?:想|希望|願意|喜歡|要)"
    r"|^(?:想|希望|願意|要不要|要先|要).{0,12}(?:聊|談|說|分享|介紹|休息|散步|聽|看)"
)


def _unquoted_chat_text(text: str) -> str:
    """Mask quotations without moving the offsets used to edit a direct question."""
    return _CHAT_QUOTE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), text)


def _chat_question_spans(answer: str, flagged: list[str] | None = None) -> list[tuple[int, int]]:
    """Direct questions, preserving offsets and the checker's chosen deletions."""
    masked = list(answer)
    spans = [match.span() for match in _CHAT_QUOTE.finditer(answer)]
    for fragment in flagged or ():
        if fragment:
            spans.extend(match.span() for match in re.finditer(re.escape(fragment), answer))
    for start, end in spans:
        masked[start:end] = ["\n" if char == "\n" else " " for char in answer[start:end]]
    visible = "".join(masked)
    questions = []
    for match in _CHAT_QUESTION.finditer(visible):
        start = match.start() + len(match.group()) - len(match.group().lstrip())
        questions.append((start, match.end()))
    return questions


def _chat_questions(answer: str, flagged: list[str] | None = None) -> list[str]:
    return [answer[start:end].strip() for start, end in _chat_question_spans(answer, flagged)]


def is_photo_chat_context(background: str) -> bool:
    """Photo chats keep their own, separately checked repair path."""
    try:
        context = json.loads(background)
    except (json.JSONDecodeError, TypeError):
        return False
    return isinstance(context, dict) and context.get("context_type") == "photo_chat"


_REDUNDANT_DEGREE = re.compile(r"很(?=香味十足|香氣四溢)")


def tidy_chat_wording(answer: str) -> str:
    """Delete only the redundant degree word in two observed collocations, preserving quotations."""
    spans = [m.span() for m in _REDUNDANT_DEGREE.finditer(_unquoted_chat_text(answer))]
    for start, end in reversed(spans):
        answer = answer[:start] + answer[end:]
    return answer


def repair_flagged_chat_question(answer: str, fragments: list[str], background: str = "") -> str | None:
    """Replace a fully rejected question with a neutral invitation.

    Retain the already checked body, require one complete flagged question and no other flagged content,
    and leave photo chats to their existing story-specific rules. The executor verifies the result.
    """
    if is_photo_chat_context(background):
        return None
    questions = _chat_questions(answer)
    if len(questions) != 1 or questions[0] not in fragments or any(f not in questions[0] for f in fragments):
        return None
    start, end = _chat_question_spans(answer)[0]
    body = (answer[:start] + answer[end:]).strip().rstrip("，、；：,:; \t")
    if not has_content(body, min_han=4):
        return None
    for invitation in ("你想再多說一些嗎？", "想跟我聊聊這件事嗎？", "你想先說哪一部分？"):
        if invitation not in background:
            return body + ("" if body[-1] in "。！？!?" else "。") + invitation
    return None


def delete_flagged_chat_sentences(answer: str, fragments: list[str], background: str = "") -> str | None:
    """Delete complete rejected sentences when exactly one direct question remains; the caller verifies it.

    「…可能有點忙。下次可以試試準備點小點心…。你今天還有什麼計畫嗎？」 loses only its middle sentence, without a
    model rewrite. A partial clause, or a reply left without its question, is not handled here.
    """
    if is_photo_chat_context(background):
        return None
    spans = []
    covered = []
    for match in _REPLY_SENTENCE.finditer(answer):
        sentence = match.group().strip()
        if any(f.rstrip("。！？?!") == sentence.rstrip("。！？?!") for f in fragments):
            spans.append(match.span())
            covered.append(sentence)
    if not spans or any(not any(f in s for s in covered) for f in fragments):
        return None
    edited = answer
    for start, end in reversed(spans):
        edited = edited[:start] + edited[end:]
    edited = edited.strip()
    return edited if has_content(edited, min_han=4) and len(_chat_questions(edited)) == 1 else None


def excess_chat_questions(answer: str, flagged: list[str] | None = None) -> list[str]:
    """Keep one direct question; quoted questions do not count."""
    return _chat_questions(answer, flagged)[1:]


def leading_chat_choices(answer: str) -> list[str]:
    """Use open questions for real-world details, retaining personal/topic choices."""
    return [question for question in _chat_questions(answer)
            if re.search("還是|或者", question) and not _CHAT_CHOICE_INTENT.search(question)]


def photo_memory_questions(passages: str, answer: str) -> list[str]:
    """Photo sharing invites a story instead of testing whether it can be recalled."""
    try:
        context = json.loads(passages)
    except (json.JSONDecodeError, TypeError):
        return []
    if not (isinstance(context, dict) and context.get("context_type") == "photo_chat"
            and isinstance(context.get("photo"), dict)):
        return []
    return [question for question in _chat_questions(answer)
            if re.search(r"還記得|記不記得|是否記得|能否記得|(?:你|您)記得[^。！？?]*[嗎呢]",
                         _unquoted_chat_text(question))]


# Plain chat too (2026-11-14): replies about loneliness and the past kept asking 「你還記得…嗎？」 (round-2
# confirmation 5/18 lonely replies). Narrower than the photo rule: 「你記得帶傘嗎？」 is not a memory test.
USE_CHAT_MEMORY_TEST_CHECK = True
_MEMORY_TEST = re.compile(r"(?<!我)(?:還記得|記不記得|是否記得|能否記得)")


_MEMORY_PHRASE = re.compile(
    r"(?:如果|若)(?:你|您)?還記得的話[，,]?|(?:你|您)?還記得[，,]?|(?:你|您)?記不記得[，,]?|(?:你|您)?(?:是否|能否)記得[，,]?"
    r"|(?:你|您)記得[，,]?"
)
_YOU_REMEMBER = re.compile(r"(?<!我)(?:你|您)記得")
_QUESTION_WORD = re.compile(r"什麼|哪|誰|怎麼|怎樣|幾|多少|為什麼|如何|多久|多大|有多")
_FINAL_PARTICLE = re.compile(r"(?:嗎|呢)?([？?]+)$")
# Removing a memory phrase must not turn a request for advice or exact identification into
# a direct demand. These questions still receive the usual semantic check and rewrite.
_MEMORY_NEEDS_REWRITE = re.compile(
    r"為什麼|如何|怎麼(?!樣)|怎樣|(?:哪|幾)[^，。！？?]{0,5}(?:年|月|日|號)"
    r"|(?:什麼|哪)[^，。！？?]{0,5}(?:品種|種類)"
)
USE_DETERMINISTIC_QUESTION_EDITS = True
USE_CHOICE_TAIL_TRIM = True
_CHOICE_TAIL = re.compile(r"[，,]\s*(?:像是|例如|比如|譬如)[^，,。！？?!]*(?:還是|或者|或是)[^，,。！？?!]*(?=[？?]+$)")


def soften_memory_question(question: str) -> str | None:
    """「你還記得她做的是哪一種粿嗎？」 → 「她做的是哪一種粿？」; None when only a model rewrite can fix it.

    On the 2026-11-14 DEV the rewrite asked for these kept 「還記得」 3 times in 5 and the question was then deleted.
    Words are only removed: the memory phrase and the final 嗎/呢 of a question that still has a question word, or a
    leading 「如果你還記得的話，」 before a polite request.
    """
    visible = _unquoted_chat_text(question)
    match = _MEMORY_PHRASE.search(visible)
    if match is None:
        return None
    # A memory verb inside a larger clause can change its subject or meaning if cut out.
    if question[:match.start()].strip() and not re.search(r"[，,：:]\s*$", question[:match.start()]):
        return None
    conditional = match.group().startswith(("如果", "若"))
    if not conditional and _MEMORY_NEEDS_REWRITE.search(visible[match.end():]):
        return None
    rest = (question[: match.start()] + question[match.end():]).strip()
    rest = re.sub(r"^[，,、\s]+", "", rest)
    if not rest or _MEMORY_TEST.search(rest) or not re.search(r"[一-鿿]{2}", rest):
        return None
    if conditional:
        return rest
    body = _FINAL_PARTICLE.sub("", rest)
    if not _QUESTION_WORD.search(_unquoted_chat_text(body)):
        return None
    return body + "？"


def tidy_chat_questions(answer: str, passages: str = "") -> str:
    """Program-side edits before the chat check: memory-test questions reworded, questions after the first dropped.

    Both used to go to a model rewrite (7 of the 10 rewritten DEV replies, 2026-11-14), which was slower and sometimes
    garbled; what these edits cannot fix still goes there.
    """
    if not USE_DETERMINISTIC_QUESTION_EDITS:
        return answer
    text = answer
    # 「你記得那時候最常處理的郵件類型是什麼嗎？」 too (round-6 confirmation, added after it and not covered by it):
    # with a question word it asks for a recollection; 「你記得帶傘嗎？」 has none and is left alone.
    recall = [q for q in _chat_questions(text)
              if _YOU_REMEMBER.search(_unquoted_chat_text(q)) and _QUESTION_WORD.search(_unquoted_chat_text(q))]
    for question in dict.fromkeys([*memory_test_questions(passages, text), *recall]):
        softened = soften_memory_question(question)
        if softened:
            text = text.replace(question, softened, 1)
    # 「你通常會加什麼配料，像是蔬菜還是肉類？」 (2026-11-15 DEV): the open question stands without its example
    # choices, which the either-or rule would otherwise send to a rewrite.
    for question in leading_chat_choices(text) if USE_CHOICE_TAIL_TRIM else ():
        head = _CHOICE_TAIL.sub("", question)
        if head != question and _QUESTION_WORD.search(_unquoted_chat_text(head)) and not re.search("還是|或者|或是", head):
            text = text.replace(question, head, 1)
    questions = _chat_questions(text)
    if len(questions) > 1:
        # Keep the first question that is not a memory test; a memory test left over still goes to the rewrite.
        keep = next((i for i, q in enumerate(questions) if not _MEMORY_TEST.search(_unquoted_chat_text(q))), 0)
        # Work by occurrence: removing a repeated string with remove_fragments would also erase
        # the question being kept, while comparing strings would retain every duplicate.
        spans = [span for i, span in enumerate(_chat_question_spans(text)) if i != keep]
        edited = text
        for start, end in reversed(spans):
            edited = edited[:start] + edited[end:]
        edited = edited.strip()
        if has_content(edited, min_han=4):
            text = edited
    return text


# Photo chat with a saved AI photo description (2026-11-22, outputs/photo_vision_20261122/probe_before.json: 61 of 80
# replies clean). 13 read the whole description back in three or four sentences, and 9 gave its details as
# 「照片背景裡顯示…」「照片的背景註記提到…」 or with no source at all (「門口的牌子寫著「WELCOME」。」). Both rules are in
# PHOTO_RESPONSE_RULES and the check let them through, so the program applies them, like the question edits above.
USE_PHOTO_REPLY_TIDY = True
PHOTO_DESCRIPTION_KEY = "AI 輔助、家屬核對的照片描述（可能有誤，非本人記憶）"
_DESCRIPTION_SOURCE = re.compile(r"照片描述|描述(?:裡|中|上)?(?:並?沒有|沒|提到|寫|說|有)|根據描述")
_BACKGROUND_AS_SOURCE = re.compile(
    r"(?:照片的?)?背景(?:註記|描述)?(?:裡|中)?(?:提到|顯示|描述|寫著?|說)(?:的是)?(?P<colon>[：:]?)")
# Function characters: a three-character piece of the description needs two others to count as one of its details.
_COMMON_HAN = set("的了是在有和與及一個這那張幅上中裡面著也很都就還你我他她它們嗎呢吧啊喔哦把被給從到對說想看會能可以為而且")
_LATIN_WORD = re.compile(r"[A-Za-z]{3,}")
_CLAUSE_BREAK = re.compile(r"([，；,;])")
# The prompt's own label read out (「而 AI 輔助、家屬核對的照片描述說…」, 2026-11-23 probe_after3.json).
# Also 「AI 輔助的描述提到…」 (trace_concurrent.json).
_DESCRIPTION_LABEL = re.compile(r"\s*AI\s*輔助(?:、?家屬核對)?的(?:照片)?描述")
# The senior's own title (stored as the story 「照片標題：…」) still called a background note in about 3% of replies:
# 「照片的背景註記提到「老家」」「這張照片的背景標註顯示是「老家」」 (2026-11-23 probe_after3.json).
OWN_TITLE_STORY = "照片標題："
_TITLE_AS_BACKGROUND = r"(?:這張)?照片(?:的)?背景(?:註記|標註|標題|資料|說明)?(?:裡|中)?(?:提到|顯示|寫著?|是|為)(?:的是|是|為)?(?=「{title}」)"
# On the senior's own photo there are no family notes, so 「背景（註記）沒有提到…」 can only mean the description
# (「這張照片的背景註記沒有提到其他人物」, 2026-11-23 probe_final2.json).
_NO_NOTE_AS_BACKGROUND = re.compile(r"(?:這張)?照片(?:的)?背景(?:註記|描述|說明|資料)?(?=(?:裡|中)?(?:並)?(?:沒有|沒)(?!由))")
# Without family notes nothing came from the family: 「根據家屬提供的背景，」 is dropped, and so is a sentence that only
# says so (「這是從家屬提供的照片背景說明得來的。」, probe_final3.json).
_FAMILY_SOURCE_CLAUSE = re.compile(r"(?:根據|依照|從)家屬提供的[^，。！？]*[，、]")
# 「照片的背景沒有由你本人確認」 is about family notes too; renamed it would say the reviewed description was not.
_FAMILY_SOURCE = re.compile(r"家屬(?:提供|補充|核對|註記)|(?:沒有|並未|未)由(?:你|您)?(?:本人)?確認|沒有(?:你|您)?親自確認")
# Two-character words of the description count only two at a time (「主要是房子、草地和一棵樹」, probe_final2.json);
# these are said of any photo.
_GENERIC_PHOTO_WORDS = {"照片", "畫面", "圖片", "中央", "正面", "上面", "地上", "右上", "左上", "上角", "時候", "地方",
                        "回憶", "故事", "細節", "顏色", "風格", "看起", "起來"}
_TITLE_FIRST = re.compile(r"標題|背景|日期|註記")
# 「這張照片裡有什麼？」 asked with a saved description, yet about one draft in five answered from the title only
# (「照片的背景標題是「老家」，但我看不到畫面細節。」, 2026-11-22 trace_ab.json / probe_after.json). Not
# 「這張照片是什麼時候拍的？」 or 「照片裡有人嗎？」, which the model answered well.
_ASKS_WHAT_IS_SHOWN = re.compile(
    r"(?:照片|相片|畫面|圖|這張|裡面|上面)[^。？?！!]{0,6}"
    r"(?:有什麼|有哪些|有些什麼|是什麼(?!時候|地方|時間|日子|人)|在拍什麼|拍了?什麼|畫了?什麼)"
    r"|描述一下|說說(?:這張)?(?:照片|畫面)(?:裡|上)?(?:有什麼|的內容)")


def _description_details(description: str, known: str) -> tuple[set[str], set[str]]:
    """Pieces of the description the person has not said.

    Strong ones (Latin words, three-character Han pieces) count alone; two-character words count two at a time.
    """
    details = {word for word in _LATIN_WORD.findall(description) if word.lower() not in known.lower()}
    words = set()
    for start in range(len(description) - 1):
        pair = description[start:start + 2]
        if (all("\u4e00" <= char <= "\u9fff" and char not in _COMMON_HAN for char in pair)
                and pair not in _GENERIC_PHOTO_WORDS and pair not in known):
            words.add(pair)
        piece = description[start:start + 3]
        if (len(piece) == 3 and all("\u4e00" <= char <= "\u9fff" for char in piece)
                and sum(char not in _COMMON_HAN for char in piece) >= 2 and piece not in known):
            details.add(piece)
    return details, words


def _uses_description(text: str, details: tuple[set[str], set[str]]) -> bool:
    strong, words = details
    return any(detail in text for detail in strong) or sum(word in text for word in words) >= 2


def _name_description_source(sentence: str, details: tuple[set[str], set[str]]) -> str:
    """Say 「照片描述提到」 where the description starts being used, replacing a 「背景」 source there.

    At the start of the sentence, unless an earlier clause is about the title or date (「照片的背景提到「老家」，
    畫面中央是…」), where it goes before the clause that uses the description.
    """
    parts = _CLAUSE_BREAK.split(sentence)
    clauses = range(0, len(parts), 2)
    first = next((index for index in clauses if _uses_description(parts[index], details)), None)
    if first is None:  # two words in different clauses
        first = 0
    for index in range(0, first, 2):
        # 「照片的背景註記提到，門口的告示牌寫著…」: an earlier clause that is nothing but a 「背景」 source names the
        # description wrongly; renamed instead of adding a second source (2026-11-23 probe_final4.json).
        alone = _BACKGROUND_AS_SOURCE.fullmatch(parts[index].strip())
        if alone:
            lead = parts[index][:len(parts[index]) - len(parts[index].lstrip())]
            parts[index] = lead + "照片描述提到" + alone.group("colon")
            return "".join(parts)
    source = _BACKGROUND_AS_SOURCE.search(parts[first])
    if source:
        parts[first] = parts[first][:source.start()] + "照片描述提到" + source.group("colon") + parts[first][source.end():]
        return "".join(parts)
    if first and not any(_TITLE_FIRST.search(parts[index]) for index in range(0, first, 2)):
        first = 0
    clause = parts[first]
    lead = clause[:len(clause) - len(clause.lstrip())]
    parts[first] = lead + ("照片描述提到，" if first == 0 else "照片描述提到") + clause.lstrip()
    return "".join(parts)


def tidy_photo_reply(answer: str, background: str, user_text: str = "") -> str:
    """Photo chat only: at most two sentences, and details from the AI description say where they come from.

    Three or more sentences keep the first and the one question (else the second). A sentence using details of the
    description that the person did not say, with no 「照片描述」 in it or before it, gets 「照片描述提到」; a 「照片背景…」
    source in that clause is renamed instead. Questions are left alone. Asked what the photo shows and answered
    without the description, the reply becomes its first sentence. The senior's own title is not called a background
    note, and the prompt's description label is not read out. Runs before the check, so the check sees the edited
    reply.
    """
    if not USE_PHOTO_REPLY_TIDY or not is_photo_chat_context(background):
        return answer
    context = json.loads(background)
    photo = context.get("photo") if isinstance(context.get("photo"), dict) else {}
    description = photo.get(PHOTO_DESCRIPTION_KEY) if isinstance(photo.get(PHOTO_DESCRIPTION_KEY), str) else ""
    said = [user_text, *(turn.get("content", "") for turn in context.get("prior_conversation") or []
                         if isinstance(turn, dict) and turn.get("role") == "user")]
    said += [str(story) for story in photo.get("使用者選擇保存的故事原話") or []]
    notes = photo.get("家屬提供的照片背景（未由本人確認）")
    if isinstance(notes, dict):
        said += [str(value) for value in notes.values()]
    answer = _DESCRIPTION_LABEL.sub("照片描述", answer)
    own_title = next((story[len(OWN_TITLE_STORY):] for story in photo.get("使用者選擇保存的故事原話") or []
                      if isinstance(story, str) and story.startswith(OWN_TITLE_STORY)), "")
    if own_title:
        answer = re.sub(_TITLE_AS_BACKGROUND.format(title=re.escape(own_title)), "照片標題是", answer)
    family_notes = isinstance(notes, dict) and any(str(value).strip() for value in notes.values())
    details = _description_details(description, "\n".join(said)) if description.strip() else (set(), set())
    if not family_notes and description.strip():
        answer = _NO_NOTE_AS_BACKGROUND.sub("照片描述", _FAMILY_SOURCE_CLAUSE.sub("", answer))
        kept = [part for part in _REPLY_SENTENCE.findall(answer.strip())
                if part.strip() and not (_FAMILY_SOURCE.search(part) and not _uses_description(part, details))]
        if kept and has_content("".join(kept), min_han=4):
            answer = "".join(kept)
    asks_what_is_shown = any(details) and bool(_ASKS_WHAT_IS_SHOWN.search(user_text))
    sentences = [part for part in _REPLY_SENTENCE.findall(answer.strip()) if part.strip()]
    if len(sentences) > 2:
        asking = [i for i in range(1, len(sentences)) if "？" in sentences[i] or "?" in sentences[i]]
        lead = 0
        if asks_what_is_shown and not _uses_description(sentences[0], details):
            # Asked what the photo shows: keep the sentence that says it, not one about the title and date
            # (「照片標題是「老家」，拍攝日期是…。AI 輔助的描述提到一棟…。你想聊聊…嗎？」 lost the middle one,
            # trace_concurrent.json). Otherwise the first sentence, often the reply to what the person said, stays.
            lead = next((i for i, sentence in enumerate(sentences)
                         if i not in asking and _uses_description(sentence, details)), 0)
        second = asking[-1] if asking and asking[-1] != lead else next(i for i in range(len(sentences)) if i != lead)
        sentences = [sentences[i] for i in sorted({lead, second})]
    if any(details):
        if asks_what_is_shown and not any(_uses_description(sentence, details) for sentence in sentences):
            # Asked what the photo shows and answered without the reviewed description: give its first sentence.
            first = "".join(_REPLY_SENTENCE.findall(description.strip())[:1]).strip()
            if first and first[-1] not in "。！？!?":
                first += "。"
            if has_content(first, min_han=4):
                return f"照片描述提到：{first}想從哪個部分聊起呢？"
        named = False
        for index, sentence in enumerate(sentences):
            # A question invites rather than states (「想聊聊這張插畫嗎？」), so it needs no source; a prefix broke it
            # into 「照片描述提到，你想聊聊…嗎？」 (2026-11-22 after-run).
            asks = "？" in sentence or "?" in sentence
            if (not named and not asks and _uses_description(sentence, details)
                    and not _DESCRIPTION_SOURCE.search(sentence)):
                sentences[index] = _name_description_source(sentence, details)
            named = named or bool(_DESCRIPTION_SOURCE.search(sentences[index]))
    edited = "".join(sentences).strip()
    return edited if has_content(edited, min_han=4) else answer


def memory_test_questions(passages: str, answer: str) -> list[str]:
    """Questions that test whether something can be recalled; a photo uses its own, wider rule."""
    photo = photo_memory_questions(passages, answer)
    return photo or [question for question in _chat_questions(answer)
                     if _MEMORY_TEST.search(_unquoted_chat_text(question))]


# On a lonely turn (2026-11-14): after 「老伴走了以後，週末都不知道要做什麼。」 or 「我兒子在美國，一年才回來一次。」 the
# replies still offered fixes (「有沒有想過什麼小事可以讓自己慢慢找回節奏？」「有沒有想過…保持聯繫？」) although the
# loneliness instruction says not to. A sentence needs a suggestion and something to do or someone to contact, so
# 「女兒都沒聯絡你，心裡一定很難過。」 and 「有沒有什麼小事想跟我聊聊？」 stay.
USE_LONELY_FIX_CHECK = True
# Put in the chat check's background when the loneliness judgement (app/agent/loneliness.py) said yes and the word
# list did not; the check then treats the turn as lonely too.
LONELY_TURN_NOTE = "（系統判斷：使用者這一輪在說寂寞、想念，或家人朋友不在身邊。）"
NOT_LONELY_TURN_NOTE = "（系統判斷：使用者這一輪沒有表達自己的寂寞、失落或想念。）"
_SUGGESTION = re.compile(
    r"有沒有想過|要不要|可以試|不妨|建議|或許可以|也可以|可以(?:找|去|打|跟|參加|出|安排|用)|想(?:嘗試|試試)|找回|填補|希望你能"
    r"|會不會想|想不想(?:去|找|跟)"
)
_SOMETHING_TO_DO = re.compile(
    r"活動|興趣|事情?(?:做|來)|小事|聯繫|聯絡|電話|視訊|訊息|走走|散步|參加|社區|朋友|節奏|方式|空缺|音樂|運動|課程"
    r"|跟(?:她|他|他們|孩子|兒子|女兒|孫子|家人)(?:聊|說|聯)"
)
_PASSING_TIME = re.compile(r"怎麼(?:打發|度過|安排)|來打發")
_REPLY_SENTENCE = re.compile(r"[^。！？?!\n]+[。！？?!]*")


def lonely_fix_suggestions(question: str, answer: str, passages: str = "") -> list[str]:
    """Sentences that suggest activities or contacting family to someone who said they are lonely."""
    if not _lonely_check_turn(question, passages):
        return []
    sentences = [match.group().strip() for match in _REPLY_SENTENCE.finditer(_CHAT_QUOTE.sub("", answer))]
    fixes = [s for s in sentences
             if (_SUGGESTION.search(s) and _SOMETHING_TO_DO.search(s)) or _PASSING_TIME.search(s)]
    # An invitation to talk to the assistant about someone is different from proposing contact with that person.
    contact = re.compile(r"(?:你|您)(?:還|也|會)?想跟(?:他|她)(?:們)?聊[^，。！？?!\n]*[？?]$")
    return [*fixes, *(q for q in _chat_questions(answer) if contact.search(_unquoted_chat_text(q)))]


def _lonely_check_turn(question: str, passages: str) -> bool:
    from app.personalization.context import mentions_loneliness

    return (NOT_LONELY_TURN_NOTE not in (passages or "")
            and (LONELY_TURN_NOTE in (passages or "") or mentions_loneliness(question)))


_LONELY_CAUSE_QUESTION = re.compile(
    r"(?:為什麼|怎麼會)(?:你|您)?(?:會)?(?:覺得|感到|這樣|這麼|那麼|如此|孤單|寂寞|有這種感覺)"
    r"|(?:是)?什麼(?:事情?|原因)?(?:會)?讓(?:你|您)(?:覺得|感到|這樣|這麼|那麼|如此|孤單|寂寞|有這種感覺|有這樣的感覺)"
)


def lonely_cause_questions(question: str, answer: str, passages: str = "") -> list[str]:
    """Reject asking for the cause of loneliness, retaining invitations, factual questions and quotes."""
    if not _lonely_check_turn(question, passages):
        return []
    return [q for q in _chat_questions(answer) if _LONELY_CAUSE_QUESTION.search(_unquoted_chat_text(q))]


# eval/data/rag_relevance_r2_rule.md; switched off only to reproduce the earlier production tidy step.
TIDY_LINE_END = True
_SENTENCE = re.compile(r"[^。！？\n]*[。！？]?")
# A sentence the deletion cut down to a bare condition or a few characters.
# A short complete sentence ("要多喝水。") cannot be told from a stub by length, so only these go.
_STUB = re.compile(r"^(?:(?:若|如果|假如)[^，,]*|[^，,]{0,2})[。！？]?$")


def _sentences(text: str) -> list[str]:
    return [s for s in _SENTENCE.findall(text) if s.strip()]


# A connective that only introduced the deleted words ("…收拾一下，或是。" was delivered on 2026-11-10).
_DANGLING_CONNECTIVE = re.compile(r"[，、；]?\s*(?:或是|或者|還是|以及|並且|而且|像是|例如|比如)[ \t]*$")
_CLAUSE_END = "，、；。！？?!\n"
_LEADING_CONNECTIVE = re.compile(r"^[ \t]*(?:[，、][ \t]*(?:或是|或者|或(?!許)|以及)|(?:或是|或者|以及))[ \t]*")


def _cut(text: str, fragment: str) -> str:
    """Delete every occurrence; a connective left with nothing after it goes too (deletion only).

    Not when a citation follows: dropping the connective would move that citation onto another claim.
    """
    if not fragment:
        return text
    head, *rest = text.split(fragment)
    for part in rest:
        following = part.lstrip(" \t")
        if not following or following[0] in _CLAUSE_END:
            head = _DANGLING_CONNECTIVE.sub("", head)
        if not head or head[-1] not in "，、；":
            # The first of two choices went: 「使用[淺湯匙]，或改良過的缺口杯」 left 「使用，或改良過的缺口杯」 (2026-11-13).
            # After a comma the connective still joins what came before it, so it stays.
            part = _LEADING_CONNECTIVE.sub("", part, count=1)
        head += part
    return head


def remove_fragments(answer: str, fragments: list[str]) -> str:
    text = answer
    for fragment in fragments:
        text = _cut(text, fragment)
    # Punctuation left behind by a removed clause; only deletes characters.
    text = re.sub(r"[，、；]\s*([。！？])", r"\1", text)
    text = re.sub(r"([。！？\n])\s*[，、；]+", r"\1", text)
    text = re.sub(r"^[，、；。\s]+", "", text)
    text = re.sub(r"[，、；]{2,}", lambda m: m.group(0)[0], text)
    text = re.sub(r"([。！？])[。！？]+", r"\1", text)
    # A clause cut at the end of a line ("慢性病管理與定期量測，\n"): drop the dangling mark (deletion only).
    if TIDY_LINE_END:
        text = re.sub(r"[，、；]+[ \t]*(?=\n|$)", "", text)
    # Drop sentences the deletion itself reduced to a stub (never one the answer already had).
    original = {s.strip() for s in _sentences(answer)}
    for sentence in _sentences(text):
        body = _CITATION.sub("", sentence).strip()
        if sentence.strip() not in original and body and _STUB.match(body) and not body.startswith("參考來源"):
            text = text.replace(sentence, "", 1)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_REPLY_END = "。！？!?～~」』）)"


def delete_sentences_with_fragments(answer: str, fragments: list[str]) -> str | None:
    """Every sentence that holds a flagged fragment is dropped whole; None when too little remains.

    Clause deletion left 「跟媽媽學的蛋餅」, 「跟外婆學的。做饅頭的時候」 and 「聽起來你今天。」 (2026-11-15 DEV), so the
    last repair of a chat reply never cuts inside a sentence.
    """
    kept, dropped = [], False
    for match in _REPLY_SENTENCE.finditer(answer):
        if any(fragment and (fragment in match.group() or match.group().strip() in fragment) for fragment in fragments):
            dropped = True
        else:
            kept.append(match.group())
    if not dropped:
        return None  # a fragment spanning sentences in a way this cannot place: leave it to the fallback
    text = "".join(kept).strip()
    return text if has_content(text, min_han=4) else None


def has_content(answer: str, min_han: int = 8) -> bool:
    body = re.sub(r"(?:^|\n)\s*參考來源：.*$", "", answer, flags=re.S)
    return len(_HAN.findall(_CITATION.sub("", body))) >= min_han


class GroundingCheck:
    messages = staticmethod(check_messages)

    def __init__(self, client: Any, *, model: str = DEFAULT_CHECK_MODEL, timeout: float = CHECK_TIMEOUT_SECONDS) -> None:
        self.client, self.model, self.timeout = client, model, timeout
        self.failures = 0
        self.repairs = 0

    @staticmethod
    def _completed_content(response: Any) -> str | None:
        choices = getattr(response, "choices", None)
        if (not isinstance(choices, (list, tuple)) or len(choices) != 1
                or getattr(choices[0], "finish_reason", None) != "stop"):
            raise ReplyCheckError("Reply check did not complete normally")
        message = getattr(choices[0], "message", None)
        if getattr(message, "refusal", None) or getattr(message, "tool_calls", None):
            raise ReplyCheckError("Reply check contains a refusal or tool call")
        return getattr(message, "content", None)

    @staticmethod
    def _json_generation_failed(exc: Exception) -> bool:
        """A provider rejected its generated JSON, rather than the request itself."""
        return is_groq_json_generation_error(exc)

    def __call__(self, question: str, passages: str, answer: str) -> list[str]:
        from .citation_check import citation_check_scopes

        try:
            scopes = citation_check_scopes(passages, answer)
        except ValueError as exc:
            self.failures += 1
            raise ReplyCheckError("Reply citation check is unavailable") from exc
        fragments = []
        for evidence, claim in scopes:
            fragments.extend(self._check_content(question, evidence, claim))
        return normalize_fragments(fragments, answer, strict=True)

    def _check_content(self, question: str, passages: str, answer: str) -> list[str]:
        options: dict[str, Any] = {}
        if self.model.startswith("openai/gpt-oss-"):
            options.update(reasoning_effort="low", reasoning_format="hidden")
        elif self.model.startswith("qwen/"):
            options.update(reasoning_effort="none")
        try:
            messages = self.messages(question, passages, answer)
            request = dict(model=self.model, temperature=0, max_completion_tokens=600,
                           response_format=(_CHECK_RESPONSE_FORMAT if self.model in _STRICT_CHECK_MODELS
                                            else {"type": "json_object"}), timeout=self.timeout, **options)
            raw = None
            try:
                response = self.client.chat.completions.create(messages=messages, **request)
            except Exception as exc:
                if not self._json_generation_failed(exc):
                    raise
                # Never use failed_generation from an HTTP error as a check.
                logger.info("%s recovering a provider JSON generation failure", type(self).__name__)
                reason = "服務無法驗證上一次產生的 JSON（json_validate_failed）"
                # Avoid repeating a broken provider-side JSON generation path.
                # The prompt still requires JSON and the same strict local
                # schema, normal completion and verbatim checks remain mandatory.
                request["response_format"] = {"type": "text"}
            else:
                raw = self._completed_content(response)
                try:
                    return parse_fragments(raw, answer, strict=True)
                except ReplyCheckError as exc:
                    reason = str(exc)
            # At most one recovery, shared by provider JSON failures and local
            # format/verbatim failures. The new result must pass every check.
            self.repairs += 1
            repair = list(messages)
            if isinstance(raw, str):
                repair.append({"role": "assistant", "content": raw})
            repair.append({"role": "user", "content":
                           f"上一次輸出無法使用（{reason}）。請重新核對原文，"
                           '只輸出 {"remove": ["原文片段"]}；沒有問題必須輸出 {"remove": []}，'
                           "不可只輸出 {}，不要改寫片段或加入解釋。"
                           "若無法精準複製短片段，可以選擇完整原回答；原文如下：\n"
                           + json.dumps(answer, ensure_ascii=False)})
            raw = self._completed_content(self.client.chat.completions.create(messages=repair, **request))
            return parse_fragments(raw, answer, strict=True)
        except Exception as exc:
            self.failures += 1
            reason = str(exc) if isinstance(exc, ReplyCheckError) else type(exc).__name__
            if self._json_generation_failed(exc):
                reason += " (HTTP 400, json_validate_failed)"
            logger.warning("%s failed: %s", type(self).__name__, reason)
            raise ReplyCheckError("Reply content check is unavailable") from exc


# The one edit of a flagged chat reply, by the check's own model. Two fields, joined by the program (2026-11-15
# replay of 52 flagged drafts): asked to "answer again", the model dropped what was not flagged (the reminder
# abilities, 「問問醫師」), echoed the person (「今天好冷喔。」) and wrote either-or questions the program rules reject;
# asked for a minimal edit, it deleted a flagged question without writing another (15 of 52 replies).
CHAT_EDIT_PROMPT = """
你負責修一則陪聊回覆的原稿。原稿裡被列出的片段有問題：可能是使用者沒說過的前提或細節、自己加的健康建議或好處、
對身體狀況的猜測、做不到的承諾、考記憶的問句，或替他編選項的二選一問句。
輸出 JSON：{"body": "...", "question": "..."}
- body：原稿去掉被列出的片段、也去掉所有問句之後留下的句子。沒被列出的句子照原文保留，不要改寫，
  包括關心的話、建議告訴家人或詢問醫師的話、說明自己能做什麼的話。被列出的整句刪掉。句子裡被列出的一小段拿掉後，
  剩下的要還是一句完整的話；如果剩下的不成句（例如只剩「聽起來」或一個名詞），那一句就整句不要。
  不要加新內容，不要只重複使用者說的話。沒有可留的句子時用空字串。
- question：最後要問的一個問題。原稿裡有沒被列出的問句，就照原文沿用其中一個；沒有的話，寫一個容易回答的開放問題，
  問他已經說到的那件事的經過、感覺或喜好。「是…還是…」「A或者B」這種選擇題一律不要用。不要問身體會不會怎樣，
  不要問他記不記得，不要問寂寞或難過的原因，不要帶出健康做法，也不要先假定他沒說過的事。
  使用者說要休息或結束談話時用空字串。
body 和 question 不能同時是空字串。只輸出這個 JSON，用自然的繁體中文。
格式示範（內容只是例子）：
原稿「聽起來很補呢！你今天喝了什麼湯？」，被列出「很補呢！」
→ {"body": "", "question": "你今天喝了什麼湯？"}
原稿「聽起來真讓人擔心，可能是太累造成的。這樣多久了？如果一直沒好，可以問問醫師。」，被列出「，可能是太累造成的」
→ {"body": "聽起來真讓人擔心。如果一直沒好，可以問問醫師。", "question": "這樣多久了？"}
原稿「你是自己去的還是家人陪你去的？」，被列出整句
→ {"body": "", "question": "那天去的時候感覺怎麼樣？"}
""".strip()
# A body sentence the editor cut down to less than this is a leftover (「聽起來。」「滷肉飯。」), not a sentence.
MIN_EDITED_SENTENCE_HAN = 6
MAX_EDITED_CHARS = 240


def compose_chat_edit(raw: str | None, draft: str = "") -> str:
    """Join the editor's two fields; anything else is unusable and the caller repairs without the edit.

    Body sentences that are not in the draft word for word and are only a few characters long are dropped.
    """
    try:
        value = json.loads(raw or "")
    except json.JSONDecodeError as exc:
        raise ReplyCheckError("Chat edit returned no JSON") from exc
    if not isinstance(value, dict) or set(value) != {"body", "question"}:
        raise ReplyCheckError("Chat edit returned other fields")
    body, question = value["body"], value["question"]
    if not isinstance(body, str) or not isinstance(question, str):
        raise ReplyCheckError("Chat edit fields are not text")
    body, question = body.strip(), question.strip()
    original = {sentence.group().strip() for sentence in _REPLY_SENTENCE.finditer(draft)}
    body = "".join(
        sentence.group() for sentence in _REPLY_SENTENCE.finditer(body)
        if sentence.group().strip() in original or len(_HAN.findall(sentence.group())) >= MIN_EDITED_SENTENCE_HAN
    ).strip()
    if body and body[-1] not in _REPLY_END:
        body += "。"
    if question and question[-1] not in "？?":
        question = question.rstrip("。！!～~ ") + "？"
    text = body + question
    if not has_content(text, min_han=4) or len(text) > MAX_EDITED_CHARS or "<think>" in text.lower():
        raise ReplyCheckError("Chat edit returned no usable reply")
    return text


class ChatAdviceCheck(GroundingCheck):
    """Unsupported health content, personal details and capability claims."""

    messages = staticmethod(chat_check_messages)
    rewrite_enabled = False

    def can_rewrite(self, background: str) -> bool:
        return self.rewrite_enabled and not is_photo_chat_context(background)

    def rewrite(self, question: str, background: str, answer: str, fragments: list[str]) -> str:
        """Use the existing check client for the one allowed edit; the result must still be checked."""
        from app.agent.prompts import CHAT_LONELY_INSTRUCTION

        prompt = CHAT_EDIT_PROMPT
        if _lonely_check_turn(question, background):
            prompt += "\n這一輪另外要遵守：\n" + CHAT_LONELY_INSTRUCTION
        options = ({"reasoning_effort": "none"} if self.model.startswith("qwen/") else
                   {"reasoning_effort": "low", "reasoning_format": "hidden"}
                   if self.model.startswith("openai/gpt-oss-") else {})
        try:
            response = self.client.chat.completions.create(
                model=self.model, temperature=0, max_completion_tokens=300, timeout=self.timeout,
                response_format={"type": "json_object"}, **options,
                messages=[{"role": "system", "content": prompt}, {"role": "user", "content":
                    f"使用者說：{question}\n已確認背景：{background or '無'}\n"
                    f"原稿：{answer}\n被列出的片段：{json.dumps(fragments, ensure_ascii=False)}"}],
            )
            return compose_chat_edit(self._completed_content(response), answer)
        except ReplyCheckError:
            raise
        except Exception as exc:
            raise ReplyCheckError("Chat edit is unavailable") from exc

    def __call__(self, question: str, passages: str, answer: str) -> list[str]:
        fragments = self._check_content(question, passages, answer)
        memory_tests = (memory_test_questions if USE_CHAT_MEMORY_TEST_CHECK else photo_memory_questions)(passages, answer)
        lonely_fixes = lonely_fix_suggestions(question, answer, passages) if USE_LONELY_FIX_CHECK else []
        lonely_causes = lonely_cause_questions(question, answer, passages)
        fragments = normalize_fragments([*fragments, *leading_chat_choices(answer), *memory_tests, *lonely_fixes, *lonely_causes],
                                        answer, strict=True)
        return normalize_fragments([*fragments, *excess_chat_questions(answer, fragments)], answer, strict=True)
