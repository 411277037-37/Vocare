"""Word rules for memory-driven care: what a memory is about, what the person's answer means, and whether this
moment suits a care question. Deterministic and inspectable; no model call.

Health memories are only ever a reason to ask how the person is. Nothing here infers or names a diagnosis.
"""

from __future__ import annotations

import re
from typing import Literal

CareKind = Literal[
    "sleep_issue", "health_state", "emotional_distress", "companionship",
    "upcoming_event", "event_outcome", "important_person",
]
Feedback = Literal[
    "improved", "not_improved", "declined", "deferred", "no_answer", "event_done", "event_not_done", "mentioned_again",
]

# What a health or feeling memory is about; one concern key per memory. The order matters: the first match wins.
TOPICS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sleep", re.compile(r"睡不著|睡不好|睡得不好|睡不太好|沒睡好|失眠|半夜醒|難入睡|淺眠|早醒|睡眠")),
    ("lonely", re.compile(r"孤單|寂寞|孤獨|冷清|想念|沒人陪|沒有人陪|一個人(?:吃飯|在家|住|過)")),
    ("mood", re.compile(r"心情|難過|傷心|低落|提不起勁|焦慮|擔心|煩惱|鬱悶|悶悶|害怕|沒動力")),
    ("dizziness", re.compile(r"暈|頭昏")),
    ("pain", re.compile(r"痛|痠|酸")),
    ("appetite", re.compile(r"胃口|吃不下|沒食慾")),
    ("breathing", re.compile(r"喘|咳")),
    ("digestion", re.compile(r"便秘|拉肚子|腹瀉|脹氣")),
    ("urination", re.compile(r"頻尿|夜尿|跑廁所")),
    ("forgetfulness", re.compile(r"忘記事情|健忘|記性|記不住|忘東忘西")),
    ("fatigue", re.compile(r"累|疲|沒力氣|無力|沒精神")),
    ("other_symptom", re.compile(r"不舒服|發燒|腫|癢|麻|口乾|模糊")),
)
# The words that show a reply actually asked about the topic.
TOPIC_WORDS: dict[str, re.Pattern[str]] = {
    "sleep": re.compile(r"睡"),
    "lonely": re.compile(r"聊|陪|家人|朋友|想念|一個人"),
    "mood": re.compile(r"心情|感覺|好一點|好些"),
    "dizziness": re.compile(r"暈"),
    "pain": re.compile(r"痛|痠|酸"),
    "appetite": re.compile(r"胃口|吃"),
    "breathing": re.compile(r"喘|咳"),
    "digestion": re.compile(r"肚子|便秘|腸胃|消化"),
    "urination": re.compile(r"廁所|尿"),
    "forgetfulness": re.compile(r"忘|記"),
    "fatigue": re.compile(r"累|精神|休息"),
    "other_symptom": re.compile(r"不舒服|好一點|好些|身體"),
}

# A memory that already says it got better is not a concern to ask about.
IMPROVED_CONTENT = re.compile(r"好多了|好一點|好一些|改善|已經好|恢復|不再|沒有再|睡得(?:很|還|蠻|滿|挺)?(?:好|不錯|香)|不痛了|沒事了")
HEALTH_APPOINTMENT = re.compile(r"回診|醫院|看醫生|看診|門診|檢查|拿藥|領藥|復健|抽血|打針|疫苗")
PERSON = re.compile(r"女兒|兒子|孫子|孫女|外孫|老伴|先生|太太|老公|老婆|媳婦|女婿|姊姊|姐姐|妹妹|哥哥|弟弟|朋友|鄰居|同學")

# The person's answer to a care question. Not-improved wording is checked before improved wording, because
# 「還是沒有好一點」 contains 「好一點」.
_DECLINED = re.compile(
    r"不想(?:談|說|講|聊|提|回答)|不要(?:再)?(?:問|提|講|管|關心)|別(?:再)?(?:問|提|管)|不用(?:再)?(?:問|關心|擔心|管)"
    r"|換個話題|不關你的事|少管"
)
_DEFERRED = re.compile(r"之後再說|以後再說|下次再(?:說|聊)|晚點再(?:說|聊)|等一下再(?:說|聊)|改天再(?:說|聊)")
_NOT_IMPROVED = re.compile(
    r"還是|一樣|老樣子|沒有(?:好|改善|比較好|進步)|沒什麼(?:改善|進步|差別)|還沒(?:好|改善)|更(?:嚴重|糟|痛|累|差)"
    r"|又(?:睡不|痛|暈|開始|犯)|還在(?:痛|暈|咳)|不太好|很差|越來越"
)
_IMPROVED = re.compile(
    r"好多了|好一點|好一些|比較好|改善|已經好|沒事了|不痛了|恢復了|睡得(?:很|還|蠻|滿|挺)?(?:好|不錯|香|飽)|有睡好|睡飽"
    r"|好了|還好|不錯|沒問題|放心"
)
_EVENT_NOT_DONE = re.compile(r"沒去|沒有去|取消|改期|延期|改天|改到|沒辦成|沒成|不去了")
_EVENT_DONE = re.compile(
    r"去了|去過了|看過了|已經去|結束了|回來了|很順利|還順利|辦完了|拿到了|領到了|見到了|吃過了|很好玩|很開心|很熱鬧"
    r"|不錯|還好|順利"
)

# Whether this moment suits a care question at all.
# 「沒什麼事」 is news, not a question (2026-12-03 final research D-2).
_QUESTION = re.compile(r"[？?]|(?:嗎|呢)[。！!\s]*$|(?<!沒)什麼|怎麼|為什麼|多少|幾點|幾號|哪裡|哪個|哪裡|可不可以|能不能|要不要")
# 「打電話」 alone is not a request: 「我女兒昨天打電話給我」 is news (memory_care_ab first run, 2026-11-30).
_REQUEST = re.compile(r"幫我|幫忙|請你|提醒我|告訴我|跟我說|教我|設定|取消|播放|^(?:請你?|你)?打(?:個|通)?電話|查一下|說說看|講個")
_OPENING = re.compile(
    r"^(?:早安|早啊|早|午安|晚安|你好|您好|哈囉|嗨|安安|hi|hello)[，,。！!～~\s]*"
    r"|我回來了|我起床了|剛起床|剛睡醒|吃飽了|吃過飯了|今天(?:天氣)?(?:很|不錯|好)|沒什麼事|沒事做|好無聊|在幹嘛|在做什麼",
    re.I,
)
_SHORT_ACK = re.compile(r"^(?:嗯+|喔+|哦+|好+|好啊|好的|對啊|是啊|哈哈+|呵呵+|還可以|普通|沒有啦|沒什麼)[。！!～~\s]*$")


# A clause that asks how, or wishes, reports nothing about how the person is (2026-12-03 final research D-1:
# 「失眠要怎麼改善？」 asked on the health-education route closed an open sleep concern as improved).
_CLAUSE = re.compile(r"[^，,。！!；;？?\n]+[，,。！!；;？?\n]*")
_ASKS_HOW_OR_WISHES = re.compile(
    r"怎麼|怎樣|如何|方法|辦法|秘訣|訣竅|要不要|能不能|可不可以|有沒有|什麼(?:可以|能)"
    r"|想(?:要)?(?:改善|睡得|好起來|變好)|希望|要改善"
)


def _stated(text: str) -> str:
    """The clauses of a sentence that state something (not a question, a how-to or a wish)."""
    kept = []
    for clause in _CLAUSE.findall(text):
        body = clause.rstrip("，,。！!；;？?\n ")
        if not body:
            continue
        if clause.rstrip().endswith(("？", "?")) or re.search(r"(?:嗎|呢)$", body) or _ASKS_HOW_OR_WISHES.search(body):
            continue
        kept.append(body)
    return "，".join(kept)


def topic_of(content: str) -> str | None:
    for name, pattern in TOPICS:
        if pattern.search(content):
            return name
    return None


def classify_answer(user_text: str, *, kind: CareKind) -> Feedback:
    """What the reply right after a care question says about it; anything else is no answer, never negative."""
    text = user_text.strip()
    if _DECLINED.search(text):
        return "declined"
    if _DEFERRED.search(text):
        return "deferred"
    if kind in {"upcoming_event", "event_outcome"}:
        if _EVENT_NOT_DONE.search(text):
            return "event_not_done"
        if _EVENT_DONE.search(text):
            return "event_done"
        return "no_answer"
    if _NOT_IMPROVED.search(text):
        return "not_improved"
    if _IMPROVED.search(_stated(text)):  # 「要怎麼才能睡得好？」 asks; it does not say it got better
        return "improved"
    return "no_answer"


def reports_improvement(user_text: str, topic: str) -> bool:
    """Said unprompted: 「我最近睡得很好了」 closes an open sleep concern."""
    pattern = dict(TOPICS).get(topic)
    if pattern is None:
        return False
    text = user_text.strip()
    topical = bool(pattern.search(text)) or (topic == "sleep" and "睡" in text)
    stated = _stated(text)  # 「失眠要怎麼改善？」「我想改善睡眠」 are not reports of improvement
    return topical and not _NOT_IMPROVED.search(text) and bool(IMPROVED_CONTENT.search(stated) or _IMPROVED.search(stated))


def mentions_topic(user_text: str, topic: str) -> bool:
    pattern = dict(TOPICS).get(topic)
    return bool(pattern is not None and pattern.search(user_text))


def is_question_or_request(user_text: str) -> bool:
    return bool(_QUESTION.search(user_text) or _REQUEST.search(user_text))


def declines_talking(user_text: str) -> bool:
    """「不想談這個」「之後再說」: no new care question right after it, whatever it was about."""
    return bool(_DECLINED.search(user_text) or _DEFERRED.search(user_text))


def context_suitability(user_text: str, *, opening: bool, relevance: float) -> float:
    """0..1: how well this moment takes a care question. The caller already excludes concerns, safety and loneliness."""
    text = user_text.strip()
    if is_question_or_request(text) or declines_talking(text):
        return 0.0  # the person's own question or request comes first
    if _OPENING.search(text) or _SHORT_ACK.match(text):
        return 1.0
    if relevance >= 0.5:
        return 0.8  # they are already near this topic
    if opening and len(text) <= 6:
        return 0.9  # 「在嗎」「嗨你好啊」 at the start
    # Telling something else (2026-11-30 demo: 「我女兒昨天打電話給我」 drew a question about a clinic visit):
    # do not interrupt it with an unrelated concern.
    return 0.3


def event_keywords(content: str) -> list[str]:
    """Two-character pieces of an event's content that a reply asking about it would repeat."""
    cleaned = re.sub(r"使用者|下週|下禮拜|下星期|這週|這禮拜|明天|後天|今天|昨天|星期.|禮拜.|週.|[上下]午|晚上|早上|中午"
                     r"|[0-9０-９一二三四五六七八九十]+(?:月|日|號|點|時|分)|要去|會去|預計|打算|準備|已經|可能|左右|的|了|和|跟|與|要|去|會",
                     " ", content)
    words: list[str] = []
    for chunk in re.findall(r"[一-鿿]{2,}", cleaned):
        words.extend(chunk[index:index + 2] for index in range(len(chunk) - 1))
    return list(dict.fromkeys(words))
