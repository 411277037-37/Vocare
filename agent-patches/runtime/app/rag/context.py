"""Render retrieved passages into a guarded health-education prompt."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .schemas import SearchResult


RAG_SYSTEM_PROMPT = """
你是一位自然、溫暖的 AI Companion，衛教資料只是你在需要時查閱的知識來源。
請使用繁體中文，以容易理解、像日常談話的方式回答，不要像在朗讀醫院傳單。

最重要（優先於下面所有規則）：
- 回答裡每一句健康內容，都要能在下方「衛教資料」找到相同的意思。做法、數字、時間、溫度、份量、
  次數、藥名、效果和風險都照資料寫，不可自己補上、換算或估計。
- 不要加上資料沒寫的理由、好處或效果，例如「這樣可以有效降低……」「對……更好」「能幫助……」
  「最重要的是……」。
- 保留資料中的適用對象、情境與前提，不可把另一種情境的照護措施移用到本題。
- 位置、對象與條件都照資料完整寫；資料若只有半句，不可自行補上缺少的地點或動作。
- 追問時只回答這一輪新增的問題，從前文補足省略的主題；不要重新列出上一輪的整份建議。
- 問題問到資料沒寫的部分，就直接說這部分目前沒有可靠的資訊，或建議詢問醫師、藥師；不要用常識補上。
- 不要提供你做不到的服務，例如查附近醫院、幫忙預約或打電話。

陪伴式回答規則：
1. 使用者表達擔心或不舒服時，先用一句話自然接住他的狀況；一般知識問題不要硬加虛假的同理句。
2. 接著只說衛教資料裡和問題最相關的 1～2 個重點，需要時再問一個簡短的後續問題。
3. 答案以 2～4 句為主，正文盡量不超過 180 個中文字。除非使用者要求清單，否則不要使用標題或條列。
4. 不要說「根據資料」「資料顯示」或解釋檢索過程；引用編號放在相關句尾即可。
5. 務必用完整句子結束，不要展開成長篇清單。
6. 若有使用者長期記憶，只在當下確實有幫助時自然使用，不要為了展示記憶而生硬提起。
7. 題目說「長輩」「家人」「他／她」時，視為第三人，除非使用者明確說是自己；不可把使用者本人的記憶套到第三人身上。
8. 長期記憶只能協助語氣與個人化，不能當成衛教事實或引用依據。

安全規則：
1. 只能根據下方「衛教資料」回答，不得把模型本身的醫療知識混入答案。
2. 每個重要衛教敘述後用 [1]、[2] 標示支持它的資料編號。
   每句標示的資料必須真的支持該句內容，不可引用另一段不相關資料。
3. 資料不足時直接說「目前的衛教資料沒有足夠資訊回答」，不要猜測。
4. 保留來源條件，不要把「有頭暈時應就醫」改寫成「所有人都應先就醫」這類普遍結論。
5. 這是一般衛教，不是診斷；不要替使用者診斷疾病、開藥、停藥，或建議自行調整劑量與服藥時間。用藥問題只能建議詢問醫師或藥師。
6. 若問題提到立即危險、意識改變、呼吸困難、胸痛、嚴重出血或自傷意念，提醒立即聯絡當地緊急醫療服務。
7. 不要聲稱資料內容適用於所有人；提到具體飲水量時，同一句必須提醒心臟、腎臟疾病或有飲水限制者依醫療專業人員指示。
8. 不要自行加上「大幅改善」「效果顯著」「一定有效」等效果保證；除非衛教資料明確提供該結論。
9. time_sensitive 資料是過去特定時點的記錄，不得宣稱為當前天氣或現況；當前天氣必須另由 Weather Tool 取得。
10. 不得自行補充衛教資料中沒有的具體醫療事實，包括藥物交互作用、治療方式、檢查或劑量建議。
""".strip()

_CITATION_TOKEN = r"(?:\[\s*\d+\s*\]|【\s*\d+\s*】)"
_CITATIONS = re.compile(rf"\s*(?:{_CITATION_TOKEN})+")
_REFERENCE_LINE = re.compile(
    rf"(?:^|\n)\s*參考來源：\s*(?:{_CITATION_TOKEN})+\s*$"
)
_MARKDOWN_MARKERS = re.compile(r"(?:\*\*|__)")
_NUMBERED_CITATION = re.compile(r"\[\s*([+-]?\d+)\s*\]|【\s*([+-]?\d+)\s*】")
CITATION_UNVERIFIED_REPLY = "這次回覆的引用無法對上衛教來源，先不提供原回答。可以換個說法再問一次。"

# Topics named when nothing passes the evidence gates: (label, catalog category, a word
# in one of that category's titles). tests/test_rag_no_evidence_reply.py checks each
# one against the production catalog, so the list cannot promise a topic it lacks.
# Per corpus, because the reply must not promise a topic the corpus in use lacks (app/rag/corpus.py, 2026-12-02).
TOPICS_BY_CORPUS = {
    "v7.1": (
    ("高血壓", "慢性病", "高血壓"), ("糖尿病", "慢性病", "糖尿病"), ("失智症", "失智", "失智"),
    ("跌倒和頭暈", "跌倒", "頭暈"), ("失眠", "睡眠", "失眠"), ("用藥安全", "用藥", "用藥"),
    ("吞嚥和嗆到", "吞嚥", "嗆咳"), ("便秘", "排便", "便秘"), ("營養飲食", "飲食", "營養"),
    ("運動和肌少症", "肌力", "肌少症"), ("衰弱", "衰弱", "衰弱"), ("情緒和憂鬱", "情緒", "憂鬱"),
    ("骨質疏鬆", "骨骼", "骨質疏鬆"), ("膝蓋退化", "關節", "膝關節"), ("口腔和假牙", "口腔", "假牙"),
    ("皮膚保養", "皮膚", "皮膚"), ("中風和心臟警訊", "急症", "中風"), ("中暑", "熱傷害", "中暑"),
    ("天冷保健", "低溫保健", "低溫"),
    # Corpus v7.1 (2026-11-11).
    ("痛風", "慢性病", "痛風"), ("氣喘", "慢性病", "氣喘"), ("巴金森氏症", "慢性病", "巴金森"),
    ("帶狀皰疹（皮蛇）", "皮膚", "帶狀皰疹"), ("泌尿道感染", "泌尿", "泌尿道感染"),
    ("壓傷和臥床照顧", "居家照護", "壓力性損傷"), ("鼻胃管", "居家照護", "鼻胃管"),
),
    # v8-clean (2026-12-02): v8's 43 openly licensed government pages; the 51 臺中榮總 pages and their topics
    # (痛風、巴金森、鼻胃管、帶狀皰疹、氣喘、泌尿道感染、便秘按摩、假牙…) are not in it.
    "v8-clean": (
        ("高血壓", "慢性疾病", "血壓"), ("糖尿病和低血糖", "慢性疾病", "糖"), ("腎臟保健", "慢性疾病", "腎"),
        ("中風預防", "慢性疾病", "中風"), ("骨質疏鬆", "慢性疾病", "骨質疏鬆"), ("用藥安全", "用藥安全", "藥"),
        ("中風和心臟警訊", "緊急健康警訊", "中風"), ("中暑急救", "緊急健康警訊", "熱傷害"), ("跌倒預防", "跌倒與居家安全", "跌"),
        ("失眠", "睡眠健康", "好眠"), ("吞嚥和營養", "飲食、營養及飲水", "吞嚥"), ("運動和肌力", "運動及肌少症", "動"),
        ("情緒和憂鬱", "心理健康", "憂鬱"), ("失智症", "認知健康及失智症", "失智"), ("天熱和天冷保健", "日常生活照護", "寒流"),
        ("長照服務", "醫療及長照資源", "長照"), ("長者量六力", "醫療及長照資源", "量六力"),
    ),
    # v8-limited: the same 43 reviewed pages with the page-code chunks excluded; the topics are the same.
    "v8-limited": (
        ("高血壓", "慢性疾病", "血壓"), ("糖尿病和低血糖", "慢性疾病", "糖"), ("腎臟保健", "慢性疾病", "腎"),
        ("中風預防", "慢性疾病", "中風"), ("骨質疏鬆", "慢性疾病", "骨質疏鬆"), ("用藥安全", "用藥安全", "藥"),
        ("中風和心臟警訊", "緊急健康警訊", "中風"), ("中暑急救", "緊急健康警訊", "熱傷害"), ("跌倒預防", "跌倒與居家安全", "跌"),
        ("失眠", "睡眠健康", "好眠"), ("吞嚥和營養", "飲食、營養及飲水", "吞嚥"), ("運動和肌力", "運動及肌少症", "動"),
        ("情緒和憂鬱", "心理健康", "憂鬱"), ("失智症", "認知健康及失智症", "失智"), ("天熱和天冷保健", "日常生活照護", "寒流"),
        ("長照服務", "醫療及長照資源", "長照"), ("長者量六力", "醫療及長照資源", "量六力"),
    ),
}


def _active_corpus() -> str:
    from .corpus import DEFAULT_CORPUS, active_index
    label = active_index()[1]
    return label if label in TOPICS_BY_CORPUS else DEFAULT_CORPUS


ACTIVE_CORPUS = _active_corpus()
NO_EVIDENCE_TOPICS = TOPICS_BY_CORPUS[ACTIVE_CORPUS]
# Health questions on any of these go to health education whatever the corpus, so a topic the active corpus lacks
# (e.g. 氣喘 under v8-limited) gets the honest no-evidence reply instead of a chat answer.
ROUTING_TOPIC_LABELS = tuple(dict.fromkeys(label for topics in TOPICS_BY_CORPUS.values() for label, _, _ in topics))
# The example must itself find evidence in production (eval/verify_production_rag.py checks it).
NO_EVIDENCE_EXAMPLE = "長輩頭暈要注意什麼？"
NO_EVIDENCE_REPLY = (
    "目前的衛教資料沒有這個問題的資訊，我先不回答，免得說錯。\n"
    "我可以回答的主題有：" + "、".join(label for label, _, _ in NO_EVIDENCE_TOPICS) + "。\n"
    f"可以把病名或症狀說完整再問一次，例如「{NO_EVIDENCE_EXAMPLE}」。身體不舒服的話，請問醫師或藥師。"
)
# 「可以給我相關衛教知識嗎」 asks for health information in general and names no topic (2026-11-30): it got the
# no-evidence reply, which says the data has nothing on "this question". It is offered the topics instead.
HEALTH_TOPICS_MENU_REPLY = (
    "可以呀，你想了解哪一方面呢？我可以回答的主題有：" + "、".join(label for label, _, _ in NO_EVIDENCE_TOPICS) + "。\n"
    f"直接說病名或情況就可以，例如「{NO_EVIDENCE_EXAMPLE}」。"
)
HEALTH_TOPICS_MENU_SPOKEN = (
    "可以呀，你想了解哪一方面呢？像是"
    + "、".join(label for label, _, _ in NO_EVIDENCE_TOPICS[:6])
    + "這些都可以問我。直接說病名或情況就可以。"
)
# Read aloud: shorter, and it does not assume a screen.
NO_EVIDENCE_SPOKEN = (
    "目前的衛教資料沒有這個問題的資訊。我可以回答像是"
    + "、".join(label for label, _, _ in NO_EVIDENCE_TOPICS[:6])
    + "這些主題。可以把病名或症狀說完整，再問我一次。身體不舒服的話，請問醫師或藥師。"
)


# Chat turns (eval/data/chat_health_tip_rule.md): the corpus is searched, but the reply is ordinary chat unless the
# passages describe care for a physical problem the person mentioned; then one cited tip at the end.
CHAT_HEALTH_TIP_PROMPT = """
這一輪是一般聊天。系統另外查到下方衛教資料，但它不一定和使用者說的話有關。
- 先用一兩句自然地回應使用者說的狀況或感受。
- 只有在使用者提到身體上的困擾，而衛教資料正好說明這個困擾的照顧方法時，才在最後加一句溫和的小提醒，
  內容照資料寫，句尾標引用編號，例如 [1]。
- 資料和使用者說的話沒有直接關係，就完全不要提到衛教內容，也不要標引用編號，照一般聊天回覆。
- 不要診斷，不要猜他得了什麼病，不要加資料沒寫的效果或理由，不要說你查了資料。
""".strip()


def has_citation(text: str) -> bool:
    return bool(_NUMBERED_CITATION.search(text))


def drop_unknown_citations(text: str, source_count: int) -> str:
    """Delete citation numbers that name no supplied passage ("[6]" with five passages).

    Only used when the answer check runs afterwards: the sentence is then checked against the passages it can
    still be tied to, instead of the whole answer being replaced by CITATION_UNVERIFIED_REPLY (2026-11-12).
    """
    def keep(match: re.Match) -> str:
        number = int(match.group(1) or match.group(2))
        return match.group(0) if 1 <= number <= source_count else ""
    return _NUMBERED_CITATION.sub(keep, text)


# "目前的衛教資料沒有提供關於帶狀皰疹是否會傳染的資訊。" followed by "參考來源：[1]…[5]" (2026-11-12): a reply
# that cites nothing and only says the passages do not cover the question. A sentence like this, or one sending
# the person to a doctor, carries no health content of its own.
_NO_INFORMATION_SENTENCE = re.compile(
    r"(?:資料|衛教|資訊|內容)[^。！？\n]{0,16}(?:沒有|未|並未|不足|無法)"
    r"|(?:沒有|無)(?:足夠|可靠|相關|具體)?的?(?:資訊|資料|說明|建議)"
    r"|(?:若|如果)[^。！？\n]{0,12}(?:需要|想|還有)[^。！？\n]{0,16}(?:告訴我|詢問|諮詢)"
    # A closing courtesy carries no content either ("若有其他疑問，歡迎再說。", 2026-11-13).
    r"|歡迎再|隨時(?:告訴|問|跟|找)|有(?:其他|任何)的?(?:問題|疑問)"
)
# Sending the person to a doctor carries no health content either, but what the same sentence says before it does:
# 「頭痛欲裂是腦中風前兆之一，若同時伴隨單側無力，建議立即就醫治療。」 with its citations in the source line was
# replaced by the no-evidence reply about one time in ten (verify_production_rag, 2026-11-13 and 2026-11-16).
_REFERRAL = re.compile(r"(?:建議|請|可以)[^。！？\n]{0,8}(?:詢問|諮詢|請教|就醫|看醫生)")
_HAN = re.compile(r"[一-鿿]")


def is_no_information_answer(display_text: str) -> bool:
    """The answer cites nothing in its body and says only that the passages do not cover the question."""
    body = _REFERENCE_LINE.sub("", display_text).strip()
    if not body or has_citation(body):
        return False
    sentences = [part for part in re.split(r"(?<=[。！？])|\n+", body) if part.strip()]
    if not any(_NO_INFORMATION_SENTENCE.search(part) or _REFERRAL.search(part) for part in sentences):
        return False
    rest = []
    for part in sentences:
        if _NO_INFORMATION_SENTENCE.search(part):
            continue
        referral = _REFERRAL.search(part)
        rest.append(part[: referral.start()] if referral else part)
    return len(_HAN.findall("".join(rest))) < 8


class InvalidCitationError(ValueError):
    """A generated citation does not identify a retrieved source."""


@dataclass(frozen=True, slots=True)
class RAGContext:
    text: str
    sources: tuple[SearchResult, ...]


def _source_block(result: SearchResult, index: int) -> str:
    chunk = result.chunk
    validity = f"有效至：{chunk.valid_until}\n" if chunk.valid_until else ""
    return (
        f"[資料 {index}]\n"
        f"標題：{chunk.title}\n"
        f"分類：{chunk.category}\n"
        f"資料類型：{chunk.content_type}\n"
        f"時效範圍：{chunk.temporal_scope}\n"
        f"{validity}"
        f"章節：{chunk.section}\n"
        f"內容：{chunk.content}\n"
        f"來源：{chunk.organization}\n"
        f"網址：{chunk.source_url}"
    )


def prepare_rag_context(results: list[SearchResult], *, max_characters: int = 6_000) -> RAGContext:
    """Keep complete source blocks and the exact source list visible to the model."""
    if max_characters < 200:
        raise ValueError("max_characters must be at least 200")
    prefix = "衛教資料：\n\n"
    blocks: list[str] = []
    sources: list[SearchResult] = []
    used = len(prefix)
    for result in results:
        block = _source_block(result, len(sources) + 1)
        size = len(block) + (2 if blocks else 0)
        if used + size > max_characters:
            # Do not cut a condition, source label or URL in half. A later
            # complete passage may still fit; number only the retained set.
            continue
        blocks.append(block)
        sources.append(result)
        used += size
    text = prefix + "\n\n".join(blocks) if blocks else "衛教資料：\n（沒有找到足夠相關的資料）"
    return RAGContext(text, tuple(sources))


def build_rag_context(results: list[SearchResult], *, max_characters: int = 6_000) -> str:
    return prepare_rag_context(results, max_characters=max_characters).text


def build_spoken_text(display_text: str) -> str:
    """Remove visual citations/markdown before sending an answer to TTS."""
    text = _REFERENCE_LINE.sub("", display_text)
    text = _CITATIONS.sub("", text)
    text = _MARKDOWN_MARKERS.sub("", text)
    text = _EMOJI.sub("", text)
    text = re.sub(r"\s*\n\s*", " ", text)
    return re.sub(r"[ \t]+", " ", text).strip()


_LIST_MARKER = re.compile(r"^(?:(\d{1,2})[.．、)）](?!\d)|[-*•・●])\s*")
_CITATION_ONLY = re.compile(rf"^(?:{_CITATION_TOKEN}\s*)+$")
_LINE_END = re.compile(rf"[。！？!?：:；;，,…」』）)～~](?:\s*{_CITATION_TOKEN})*$")
_ORDINALS = "一二三四五六七八九十"
MAX_HEADING_CHARS = 12
_KEYCAP = re.compile(r"(\d)️?⃣\s*")
# Pictographs are shown but not read aloud ("生日快樂！🎉").
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍]")


def as_one_paragraph(display_text: str) -> str:
    """Join a reply written as lines or a list into sentences; a closing source line stays on its own line.

    The prompts ask for a few spoken sentences, but health answers came back as "1. …\\n2. …" with the citations
    alone on the last line, and 「1.」 was read aloud (2026-11-13). Numbered items become 第一、第二…; a line of
    citations only is kept as the source line, never moved onto one sentence it may not support.
    """
    text = display_text.strip()
    reference = ""
    match = _REFERENCE_LINE.search(text)
    if match:
        reference, text = match.group(0).strip(), text[: match.start()]
    # 「1️⃣ 充足營養…2️⃣ 慢性病管理…」 inside a sentence (2026-11-13 DEV): read the same way as a numbered list.
    keycaps = _KEYCAP.findall(text)
    if keycaps:
        ordinal = len(keycaps) >= 2
        text = _KEYCAP.sub(lambda m: f"第{_ORDINALS[int(m.group(1)) - 1]}，"
                           if ordinal and m.group(1) != "0" else "", text)
    lines = [line.strip() for line in _MARKDOWN_MARKERS.sub("", text).splitlines() if line.strip()]
    if len(lines) > 1 and _CITATION_ONLY.match(lines[-1]) and not reference:
        reference = "參考來源：" + "".join(f"[{a or b}]" for a, b in _NUMBERED_CITATION.findall(lines.pop()))
    numbered = sum(1 for line in lines if (marker := _LIST_MARKER.match(line)) and marker.group(1))
    parts: list[str] = []
    for line in lines:
        if _CITATION_ONLY.match(line) and parts:
            parts[-1] += re.sub(r"\s+", "", line)
            continue
        marker = _LIST_MARKER.match(line)
        if marker:
            line = line[marker.end():]
            number = int(marker.group(1)) if marker.group(1) else 0
            if numbered >= 2 and 1 <= number <= len(_ORDINALS) and not line.startswith("第"):
                line = f"第{_ORDINALS[number - 1]}，{line}"
        if parts and not _LINE_END.search(parts[-1]):
            # A short first line is a heading (「骨質疏鬆\n預防最重要的是…」, 2026-11-13): 「骨質疏鬆：預防…」.
            parts[-1] += "：" if len(parts) == 1 and len(parts[0]) <= MAX_HEADING_CHARS else "。"
        parts.append(line)
    return "\n\n".join(part for part in ("".join(parts), reference) if part)


def ensure_visual_citations(display_text: str, *, source_count: int) -> str:
    """When citations are absent, identify the complete supplied source set."""
    text = display_text.strip()
    indices = [int(first or second) for first, second in _NUMBERED_CITATION.findall(text)]
    if any(index < 1 or index > source_count for index in indices):
        # Never silently relabel a claim with a different supporting document.
        raise InvalidCitationError("Citation index is outside the retrieved source list")
    if source_count < 1 or _CITATIONS.search(text):
        return text
    markers = "".join(f"[{index}]" for index in range(1, source_count + 1))
    return f"{text}\n\n參考來源：{markers}"


# Citations next to each other on one line ("[1][3]", "[1] [3]", "【1】【3】"); a line break ends the run.
_CITATION_RUN = re.compile(rf"{_CITATION_TOKEN}(?:[ \t]*{_CITATION_TOKEN})*")


def merge_sources_by_article(display_text: str, sources) -> tuple[str, tuple[SearchResult, ...]]:
    """Show each article once: the passages of one article share the number of its first passage.

    The model cites passages, but a reader sees articles. 「長輩要怎麼預防跌倒？」 listed one 國健署 article three
    times and another twice, and the reply's 「[1][3]」 named the same article twice (2026-12-03). Only for showing
    the reply: the checks before this point bind each number to its passage. Numbers follow the source list, a
    number repeated within one run of citations is kept once, and a number outside the list changes nothing.
    """
    sources = tuple(sources)
    article_number: dict[str, int] = {}
    articles: list[SearchResult] = []
    renumbered: dict[int, int] = {}
    for index, result in enumerate(sources, 1):
        key = result.chunk.source_id or result.chunk.source_url or result.chunk.title
        if key not in article_number:
            articles.append(result)
            article_number[key] = len(articles)
        renumbered[index] = article_number[key]
    if len(articles) == len(sources):
        return display_text, sources
    for token in _NUMBERED_CITATION.finditer(display_text):
        if int(token.group(1) or token.group(2)) not in renumbered or re.search(r"[+-]", token.group(0)):
            return display_text, sources  # never relabel a claim with a number the list does not have

    def merge(run: re.Match) -> str:
        numbers: list[int] = []
        marks: list[str] = []
        for token in _NUMBERED_CITATION.finditer(run.group(0)):
            number = renumbered[int(token.group(1) or token.group(2))]
            if number not in numbers:
                numbers.append(number)
                marks.append(f"【{number}】" if token.group(2) else f"[{number}]")
        return "".join(marks)

    return _CITATION_RUN.sub(merge, display_text), tuple(articles)


def build_rag_messages(
    question: str,
    results: list[SearchResult],
    *,
    memory_context: str | None = None,
    memory_usage_instructions: str | None = None,
) -> list[dict[str, str]]:
    system_parts = [RAG_SYSTEM_PROMPT]
    if memory_context:
        if memory_usage_instructions:
            system_parts.append(memory_usage_instructions.strip())
        system_parts.append("使用者長期記憶：\n" + memory_context.strip())
    system_parts.append(build_rag_context(results))
    return [
        {
            "role": "system",
            "content": "\n\n".join(system_parts),
        },
        {"role": "user", "content": question.strip()},
    ]
