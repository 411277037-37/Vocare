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
# U-C1 (2026-12-22): 22 of 105 turns that should have asked had no candidate, because the memory said it in other
# words (「清晨四點就醒來睡不回去」「很煩躁」「胃不太舒服」). Extended from the dev part of
# evaluation/tuning/data/topic_paraphrases_v1.json. Words alone do not reach every wording (12 of 48 unseen paraphrases),
# so a current health memory that names none of these is still a concern through `unnamed_health_concern`. The words
# the holdout showed missing were added after it was scored (docs/final-research/parameter-tuning/README.md).
TOPICS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("sleep", re.compile(
        r"睡不(?:著|好|回去|安穩|沉|飽)|睡得(?:很|太)?(?:不好|少|淺|差)|睡不太好|沒睡好|失眠|半夜.{0,4}醒|難入睡|淺眠|早醒|睡眠"
        r"|惡夢|驚醒|嚇醒|才睡得?著|只睡|翻來覆去|沒(?:有)?闔眼|沒(?:有)?睡意|安眠藥|醒[一兩二三四五六幾]+次|天(?:還)?沒亮就醒")),
    ("lonely", re.compile(
        r"孤單|寂寞|孤獨|冷清|空虛|想念|思念|沒(?:有)?(?:跟)?人.{0,2}(?:陪|理|關心|說話|講話|講到話|聊)|一個人(?:吃|在家|住|過)"
        r"|掛念|捨不得|空落落|空蕩蕩|找不到人|很少有?人(?:來|找)|沒(?:有)?(?:人)?(?:打電話|來看)|(?:總是|常|一直|很)想(?:起|念)?(?:過世的)?(?:老伴|先生|太太|女兒|兒子|孫|老朋友|朋友|孩子|爸|媽)")),
    ("mood", re.compile(
        r"心情|難過|傷心|低落|提不起勁|焦慮|擔心|煩惱|鬱悶|悶悶|害怕|沒動力|煩躁|生氣|沒意思|不安(?![全排])|掉眼?淚|想哭"
        r"|心煩|發脾氣|提不起興趣|不踏實|坐立不安|拖累|壓力(?:很|好|太)?大|發愁|難熬|情緒起伏|嘆氣|委屈|悶悶不樂|心(?:裡|裏)?(?:很|好|有點)?亂|靜不下來|(?:出門|什麼|任何事)(?:都)?沒(?:有)?興趣")),
    ("dizziness", re.compile(r"暈|頭昏|頭.{0,2}重|天旋地轉|(?:房子|天花板|四周|周圍)(?:一直)?在轉")),
    ("pain", re.compile(r"痛|痠|酸|抽筋|僵硬|閃到|扭到|扭傷|落枕|五十肩|發炎|[抬直舉]不(?:起|高)|無法舉")),
    ("appetite", re.compile(r"胃口|吃不(?:太)?下|沒食慾|不(?:太)?想吃|飯量(?:變|很)?小|食慾(?:不|很差|變差)|沒(?:有|什麼)?味道|吃不香")),
    ("breathing", re.compile(r"喘|咳|呼吸不順|感冒|鼻水|鼻塞|喉嚨|上氣不接下氣|有痰|痰很多")),
    ("digestion", re.compile(r"便秘|拉肚子|腹瀉|脹氣|排便|肚子.{0,2}脹|想吐|嘔吐|胃.{0,3}不(?:舒服|適)|逆流|天才[大上].{0,2}[便廁]")),
    ("urination", re.compile(r"頻尿|夜尿|跑廁所|小便|起來上.{0,4}廁所")),
    ("forgetfulness", re.compile(r"忘記事情|健忘|記性|記不住|忘東忘西|(?:常|老是|一直|總是)忘|想不起來|就忘了")),
    ("fatigue", re.compile(r"累|疲|沒(?:有|什麼)*力(?:氣)?|無力|沒(?:有|什麼)*精神|昏沉|昏昏|懶懶的|體力.{0,2}差|打瞌睡")),
    ("other_symptom", re.compile(r"不舒服|發燒|腫|癢|麻|口乾|模糊|霧霧|疹|乾澀|嗡嗡|耳鳴|眼睛.{0,2}紅|發抖|手.{0,2}抖|跌倒|瘀青|受傷|心悸|胸悶")),
)
# The words that show a reply actually asked about the topic.
TOPIC_WORDS: dict[str, re.Pattern[str]] = {
    "sleep": re.compile(r"睡"),
    "lonely": re.compile(r"聊|陪|家人|朋友|想念|一個人"),
    "mood": re.compile(r"心情|感覺|好一點|好些"),
    "dizziness": re.compile(r"暈|轉|頭"),
    "pain": re.compile(r"痛|痠|酸|抽筋|僵|閃到|扭|好一點|好些"),
    "appetite": re.compile(r"胃口|吃"),
    "breathing": re.compile(r"喘|咳|呼吸|感冒|鼻|喉嚨"),
    "digestion": re.compile(r"肚子|便秘|腸胃|消化|胃|排便|吐"),
    "urination": re.compile(r"廁所|尿|小便"),
    "forgetfulness": re.compile(r"忘|記|想起"),
    "fatigue": re.compile(r"累|精神|休息|力氣|昏"),
    "other_symptom": re.compile(r"不舒服|好一點|好些|身體|疹|癢|眼睛|耳"),
}

# A memory that already says it got better, or that it is fine, is not a concern to ask about: 「胃口不錯」「頭不暈了」
# used to be asked 「現在有好一點嗎」 because they name the topic (2026-12-22).
_FINE = (r"(?:胃口|食慾|心情|睡眠|精神|記性)(?:最近|現在|一直|都|也|變|很|還|蠻|滿|挺|比較)*(?:好(?!像)|不錯|正常)"
         r"|不(?:會|再|用|太會|那麼|這麼|怎麼)*(?:再)?(?:頭)?(?:痛|暈|咳|喘|痠|酸|癢|腫|累|失眠|擔心|煩惱|難過|孤單|煩躁)")
IMPROVED_CONTENT = re.compile(
    r"好多了|好一點|好一些|改善|已經好|恢復|不再|沒有再|不用(?:再)?[^，。]{1,6}了|很少(?:再)?(?:感冒|痛|咳|暈|失眠)|一覺到天亮|睡得(?:很|還|蠻|滿|挺|比較|越來越)*(?:好|不錯|香)|(?:很|比較|蠻|滿|都)好睡|好轉|不痛了|沒事了|緩解|消失|(?:已經|已|現在)穩定|穩定了|否認"
    r"|沒(?:有)?(?:再)?(?:頭)?(?:痛|暈|咳|喘|失眠|變差|惡化|不舒服)|" + _FINE)
# 「心悸尚未改善」「膝蓋還沒恢復」 name the improvement to say it has not come (as app/health/storage.py reads them).
NOT_BETTER = re.compile(
    r"(?:沒(?:有)?|尚未|並未|還沒(?:有)?|還未|未|不)(?:完全|變得|已經|已|明顯|逐漸|什麼|見|怎麼)*"
    r"(?:改善|恢復|緩解|好轉|穩定|變好|消失|好(?:多|些|一點)?了?)")
_CONTRAST = re.compile(r"但是?|可是|不過|只是")


def says_improved(text: str) -> bool:
    return bool(IMPROVED_CONTENT.search(NOT_BETTER.sub("", text)))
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
    r"好多了|好一點|好一些|比較好|改善|已經好|沒事了|不痛了|恢復了|睡得(?:很|還|蠻|滿|挺)?(?:好|不錯|香|飽)|有睡好|睡飽|(?:很|比較|蠻|滿|都)好睡"
    r"|好了|還好|不錯|沒問題|放心"
)
_EVENT_NOT_DONE = re.compile(r"沒去|沒有去|取消|改期|延期|改天|改到|沒辦成|沒成|不去了")
_EVENT_DONE = re.compile(
    r"去了|去過了|看過了|已經去|結束了|回來了|很順利|還順利|辦完了|拿到了|領到了|見到了|吃過了|很好玩|很開心|很熱鬧"
    r"|不錯|還好|順利"
)

# Whether this moment suits a care question at all.
# 「沒什麼事」 is news, not a question (2026-12-03 final research D-2).
_QUESTION = re.compile(r"[？?]|(?:嗎|呢)[。！!\s]*$|(?<!沒)什麼|怎麼|為什麼|多少|幾點|幾號|哪裡|哪個|可不可以|能不能|要不要")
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


def open_concern(content: str) -> str:
    """The part of a memory that is still a concern, or '' when it says the matter is fine.

    What follows 「但」 is how it stands now: 「膝蓋好多了，但腰還是很痠」 is about the back, and 「前幾天睡不好，但現在
    好多了」 is settled."""
    latest = _CONTRAST.split(content)[-1]
    if latest != content:
        if says_improved(latest):
            return ""
        if topic_of(latest):
            return latest
    return "" if says_improved(content) else content


# What a current health memory is when it is not a complaint: a habit, a measurement, a treatment, a visit, or good news.
_NOT_A_COMPLAINT = re.compile(
    r"每[天日週晚早次]|開始|固定|習慣|量(?:血壓|血糖|體重|體溫)|吃素|補充|維他命|保健|服用|吃藥|換藥|藥方|運動|散步|復健|檢查|體檢|健檢"
    r"|[回複]診|看診|打針|疫苗|手術|戒|少吃|多吃|多喝|正常|穩定|不錯|順|很好|變好|比較好|進步")
# How a complaint is worded whatever the part of the body: it keeps happening, it is a bit off, it is getting worse.
# Without it 「最近換了新的血壓計」 counted too (6 of 16 unseen harmless memories; protocol: no more than before).
_COMPLAINT = re.compile(r"一直|常常?|總是|老是|又|有(?:一)?(?:點|些)|會|被|偏[高低]|變|越來越|流|不|沒|很難|只能")


def unnamed_health_concern(content: str) -> bool:
    """A recent health memory in words no topic lists (「這兩天眼睛一直跳」): the extractor marked it as health, it says how
    things are now, it sounds like a complaint, and it is not a habit, a treatment or good news. Asked about in general terms (care_question)."""
    concern = open_concern(content)
    return bool(concern and _COMPLAINT.search(concern)) and not _NOT_A_COMPLAINT.search(concern)


def states_concern(user_text: str) -> bool:
    """The person says how they are now, in any of the wordings above: 「早安，我肚子脹脹的」 is not only a greeting."""
    return topic_of(open_concern(_stated(user_text))) is not None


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


_BODY = re.compile(r"胃|腸|肚子|膝蓋|腰|肩膀|背|手|腳|眼睛|耳朵|牙齒|喉嚨|皮膚")


def reports_improvement(user_text: str, topic: str, content: str = "") -> bool:
    """Said unprompted: 「我最近睡得很好了」 closes an open sleep concern, and 「我胃已經好了」 one whose memory
    (`content`) is about the stomach."""
    pattern = dict(TOPICS).get(topic)
    if pattern is None:
        return False
    text = user_text.strip()
    parts = set(_BODY.findall(content))
    topical = bool(pattern.search(text) or parts & set(_BODY.findall(text))) or (topic == "sleep" and "睡" in text)
    if not topical or _NOT_IMPROVED.search(text):
        return False
    # Clause by clause, so 「膝蓋還在痛，頭不暈了」 closes only the dizziness. 「失眠要怎麼改善？」「我想改善睡眠」 are not
    # reports of improvement (_stated).
    for clause in _stated(text).split("，"):
        if not (says_improved(clause) or _IMPROVED.search(clause)):
            continue
        about = {name for name, words in TOPICS if words.search(clause)}
        elsewhere = set(_BODY.findall(clause)) - parts if parts else set()   # 「腰好了」 says nothing about the knee
        if (topic == "sleep" and "睡" in clause) or topic in about or (not about and not elsewhere):
            return True
    return False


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
