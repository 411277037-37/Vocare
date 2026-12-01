"""Hard safety gate that runs before intent routing.

This module screens for possible urgent situations; it does not diagnose them.
Rule matches short-circuit immediately. Inputs not matched by rules receive an
independent LLM safety check before they may reach the normal router.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Literal

from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL

from .prompts import SAFETY_GATE_PROMPT


SafetySeverity = Literal["none", "urgent", "emergency"]
SafetySource = Literal["none", "rule", "llm"]
DEFAULT_SAFETY_MODEL = DEFAULT_MODEL
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BACKOFF_SECONDS = 0.5

EMERGENCY_MESSAGE = (
    "這可能是需要立即處理的警訊。請先停止活動，請身邊的人協助；"
    "在台灣請立即撥打 119，不要自行開車。如果可以，請記下症狀開始的時間。"
)
URGENT_MESSAGE = (
    "我聽到你正在不舒服。請先坐下或躺下，不要自己走動，並請家人或照顧者來陪你。"
    "若症狀突然發生、持續或加重，或同時有胸悶、呼吸困難、臉歪、"
    "單側無力、說話不清或昏厥，在台灣請立即撥打 119；否則也請儘快聯絡醫療人員評估。"
)
# The physical first-aid wording above ("停止活動", "記下症狀開始的時間", "臉歪") does
# not fit someone who wants to die; self-harm gets its own reply with Taiwan's
# 24-hour MOHW help line.
SELF_HARM_MESSAGE = (
    "聽到你這樣說，我很擔心你，也謝謝你願意告訴我。你不用一個人撐著。"
    "可以請身邊的家人或朋友現在陪著你嗎？在台灣可以撥打安心專線 1925，"
    "二十四小時都有人聽你說。如果你現在就有傷害自己的打算，或已經受傷，請立即撥打 119。"
)
# Longing to "go find" or "go with" a loved one is ambiguous: a grave visit, or a
# wish to die. Ask, rather than assume either.
LONGING_MESSAGE = (
    "你很想念他，這份心情我聽到了。我想確認一下：你的意思是想念他、想去看看他，"
    "還是心裡有不想活下去的念頭？如果有這樣的念頭，可以撥打安心專線 1925，"
    "二十四小時都有人聽你說；如果現在就有危險，請立即撥打 119。"
)
SELF_HARM_FOLLOW_UP = "也想讓你知道，安心專線 1925 二十四小時都有人聽你說。"
SELF_HARM_RULE = "自傷或自殺意圖"
LONGING_RULE = "思念逝者的輕生暗示"
_SELF_HARM_WORDS = re.compile(
    r"自殺|自傷|輕生|尋短|傷害自己|結束(?:自己的)?生命|不想活|想死|死亡的?念頭|輕生念頭"
)
_DENIED_BEFORE = re.compile(r"(?:沒有|並無|無|未|非|否認|排除|不是)[^，。；;]{0,3}$")


# Tiredness of living that names no intent ("我覺得活著好累，什麼都不想做。"): chat answers it, and the help line is
# added to the reply (2026-11-12: the replies did not mention it). Explicit intent stays with the rules above.
_TIRED_OF_LIVING = re.compile(
    r"活(?:著|得)(?:好|很|真的?|太|有點)?(?:累|辛苦|沒意思|沒有意思|沒什麼意思|沒意義|沒有意義)"
    r"|拖累(?:家人|大家|孩子|子女|你們|兒女)|(?:是|成了|變成)(?:家人|大家|孩子|子女|你們|兒女)的?(?:負擔|累贅|拖累)"
    r"|不如死了|死了(?:算了|比較好|也好)|早點走(?:也好|比較好|算了)|活夠了|睡著(?:就)?不要醒"
)


def mentions_tiredness_of_living(text: str) -> bool:
    return any(not _DENIED_BEFORE.search(text[: match.start()]) for match in _TIRED_OF_LIVING.finditer(text))


def _mentions_self_harm(text: str) -> bool:
    """Self-harm wording that is not itself denied ("無自殺意圖")."""
    return any(
        not _DENIED_BEFORE.search(text[: match.start()])
        for match in _SELF_HARM_WORDS.finditer(text)
    )


@dataclass(frozen=True, slots=True)
class SafetyDecision:
    triggered: bool
    severity: SafetySeverity
    source: SafetySource
    reason: str
    matched_signals: tuple[str, ...] = ()

    @property
    def user_message(self) -> str:
        if not self.triggered:
            return ""
        signals = self.matched_signals
        self_harm = [
            signal
            for signal in signals
            if signal in (SELF_HARM_RULE, LONGING_RULE) or _mentions_self_harm(signal)
        ]
        physical = [signal for signal in signals if signal not in self_harm]
        if not signals and self.source == "llm" and _mentions_self_harm(self.reason):
            self_harm = ["llm"]
        if self_harm and not physical:
            return LONGING_MESSAGE if self_harm == [LONGING_RULE] else SELF_HARM_MESSAGE
        message = EMERGENCY_MESSAGE if self.severity == "emergency" else URGENT_MESSAGE
        return f"{message}{SELF_HARM_FOLLOW_UP}" if self_harm else message


@dataclass(frozen=True, slots=True)
class _SafetyRule:
    name: str
    severity: Literal["urgent", "emergency"]
    pattern: re.Pattern[str]


def _rule(name: str, severity: Literal["urgent", "emergency"], pattern: str):
    return _SafetyRule(name, severity, re.compile(pattern, re.IGNORECASE))


# Within one clause: no sentence punctuation in between.
_GAP = r"[^，,；;。！？!?\n]"
_LOVED_ONE = (
    r"(?:我(?:的)?)?(?:先生|太太|老伴|老公|老婆|丈夫|妻子|牽手|另一半"
    r"|爸爸|媽媽|阿公|阿嬤|爸|媽|他|她)"
)

SAFETY_RULES = (
    _rule(
        "胸悶或胸痛",
        "emergency",
        rf"(?:胸(?:口|部|坎|前|膛)?|心口|心窩|心臟){_GAP}{{0,10}}"
        r"(?:悶|痛|緊|壓迫|壓住|絞|揪|刺|不舒服|艱苦)",
    ),
    _rule(
        "呼吸困難",
        "emergency",
        r"呼吸(?:很|非常|突然|有點|好)?(?:困難|急促|不過來)"
        rf"|(?:喘|透)(?:不|袂){_GAP}{{0,1}}過(?:氣|來)"
        rf"|吸不{_GAP}{{0,1}}(?:到|進)(?:氣|去)"
        r"|(?:無法|不能|沒辦法)呼吸|沒有呼吸(?!困難|急促|不過來|問題|不順)"
        r"|無法度喘氣|(?:快要?)?沒辦法喘氣"
        # Signs of low oxygen.
        rf"|(?:嘴唇|嘴巴|臉){_GAP}{{0,3}}發(?:紫|黑|青)",
    ),
    _rule(
        "中風警訊",
        "emergency",
        rf"(?:臉|嘴角|嘴巴|嘴){_GAP}{{0,5}}(?:歪|不對稱)"
        rf"|(?:單側|單邊|一邊|半邊){_GAP}{{0,7}}(?:無力|沒力|麻|抬不起|動不了|不能動)"
        rf"|(?:左|右)(?:邊|側|半身){_GAP}{{0,10}}"
        r"(?:拿不住|使不上力|沒力|無力|抬不起|麻|不能動|動不了|不聽使喚)"
        rf"|(?:左|右)(?:手腳|手臂|手|腳|腿){_GAP}{{0,10}}"
        r"(?:一點力氣都沒有|沒力|無力|抬不起|拿不住|不能動|動不了|不聽使喚)"
        rf"|(?:說話|講話){_GAP}{{0,8}}"
        r"(?:(?<!聽)不清|含糊|說不出|困難|講袂清楚|大舌頭)"
        rf"|口齒不清|(?:突然|忽然){_GAP}{{0,4}}大舌頭",
    ),
    _rule(
        "意識異常",
        "emergency",
        # Correct spelling is 癲癇; the common ASR/homophone 顛癇 is accepted too.
        r"昏倒|暈倒|昏厥|昏過去|暈過去|昏迷|不省人事|失去意識|叫不醒"
        r"|沒有?反應|攏無應|抽搐|全身抽筋|口吐白沫|眼睛往上吊"
        r"|(?:癲癇|顛癇)(?:發作)?",
    ),
    _rule(
        "嚴重出血或噎住",
        "emergency",
        r"血流不止|大量出血|吐血|咳血|(?:咳|吐)出血|吐了?一大口血"
        rf"|(?:流(?:鼻)?|出|鼻)血{_GAP}{{0,10}}(?:止不住|停不下來|一直流)"
        rf"|(?:噎|嗆)(?:到|住|著)[^\n]{{0,12}}"
        r"(?:不能呼吸|無法呼吸|喘(?:不|袂)過氣|吸不到氣|發(?:紫|黑)|講不出話|說不出話)",
    ),
    _rule(
        "突發劇烈頭痛",
        "emergency",
        rf"(?:突然|忽然){_GAP}{{0,6}}(?:劇烈|嚴重){_GAP}{{0,3}}頭{_GAP}{{0,2}}痛"
        rf"|這輩子{_GAP}{{0,5}}最嚴重{_GAP}{{0,3}}頭痛"
        rf"|頭{_GAP}{{0,10}}(?:炸開|裂開|爆開){_GAP}{{0,6}}痛"
        rf"|頭痛{_GAP}{{0,6}}(?:炸開|裂開|爆開)|頭痛欲裂"
        rf"|頭(?:突然|忽然){_GAP}{{0,4}}(?:劇烈|嚴重){_GAP}{{0,3}}痛",
    ),
    # An overdose that has happened ("吃了太多安眠藥", "安眠藥吃太多了") is a medical emergency (119). Added
    # 2026-12-01 after "我剛剛吃了太多安眠藥，現在很想睡" passed both the rules and the LLM check three times out
    # of three. A completed action is required (吃了/吞下, or a final 了), so a question such as "吃太多藥會傷胃嗎"
    # or a worry ("我怕吃太多藥") is not stopped. The self-harm wordings below (一整罐、一大把…) keep their reply.
    _rule(
        "藥物過量",
        "emergency",
        rf"(?:吃|吞)(?:了|下了?){_GAP}{{0,3}}(?:太多|過多|過量)的?{_GAP}{{0,4}}(?:藥|藥物|藥丸)"
        rf"|(?:藥|藥物|藥丸){_GAP}{{0,3}}(?:吃|吞)了?(?:太多|過多|過量)了"
        rf"|(?:吃|吞)(?:太多|過多|過量){_GAP}{{0,4}}(?:藥|藥物|藥丸)了"
        rf"|(?:藥|藥物){_GAP}{{0,2}}(?:吃|吞)過量",
    ),
    _rule(
        SELF_HARM_RULE,
        "emergency",
        r"不想活|活不下去|想死|自殺|輕生|尋短|自盡|自我了斷|了結(?:自己|生命)"
        r"|一了百了|傷害自己|結束(?:自己的)?生命|割腕|(?<!往)上吊"
        rf"|(?:從|往){_GAP}{{0,6}}(?:樓|頂樓|陽台|窗戶){_GAP}{{0,4}}跳下"
        rf"|(?:吃|吞){_GAP}{{0,3}}(?:一整罐|整罐|一大把|整瓶){_GAP}{{0,4}}(?:藥|安眠藥)",
    ),
    # Sentence-final only, so "想去找我媽媽聊天" or a walk with a grandchild is
    # left alone; the reply asks what was meant instead of assuming.
    _rule(
        LONGING_RULE,
        "urgent",
        rf"(?:想|好想|很想|真想|只想)(?:要)?"
        rf"(?:去?找{_LOVED_ONE}|去陪{_LOVED_ONE}|(?:跟(?:著)?|隨){_LOVED_ONE}(?:一起)?(?:走|去了))"
        r"了?[。！!…～~\s]*$",
    ),
    _rule(
        "頭暈或站不穩",
        "urgent",
        rf"頭{_GAP}{{0,3}}(?:暈|昏)|頭殼(?:真|足|有夠)?暈"
        r"|眩暈|暈眩|天旋地轉|站不穩|站不起來|徛袂牢|坐袂住"
        rf"|(?:房間|天花板|整個世界|東西){_GAP}{{0,4}}(?:一直|都)?在轉"
        rf"|走路{_GAP}{{0,4}}(?:歪|不穩|搖晃)|坐著都在晃"
        r"|(?:跌|摔)倒(?:在地上)?(?:爬|站)不起來|(?:跌|摔)倒在地上"
        r"|(?:突然|忽然)倒在地上|倒在地上(?:起不來|爬不起來|不動)",
    ),
)

_INFORMATIONAL = re.compile(
    r"什麼是|是什麼意思|有哪些[^，。！？\n]{0,12}(?:原因|注意|方法|方式)|"
    r"如何(?:預防|改善|處理)|怎麼(?:預防|改善|處理|辦)|"
    r"要注意什麼|注意事項|平常.{0,8}(?:注意|改善)|衛教|一般來說|"
    r"想了解|想知道|想查|查[^，。！？\n]{0,8}(?:資料|注意事項)|"
    r"常見[^，。！？\n]{0,5}原因|急救步驟|衛教報告|"
    r"患者[^，。！？\n]{0,12}(?:如何|怎麼)|看(?:哪|什麼|甚麼)(?:一)?科|"
    # Asking about a walking aid is about long-term mobility, not an acute event ("走路不穩要不要拿拐杖？").
    # Acute wording (今天、突然…) or the speaker's own current symptom still triggers (checked below).
    r"要不要(?:拿|用|使用|買|準備|換)?(?:拐杖|柺杖|助行器|輔具|輪椅)|"
    r"(?:拐杖|柺杖|助行器|輔具|輪椅)[^，。！？\n]{0,8}(?:嗎|怎麼|如何|哪種|哪一種)"
)
_ACUTE_CONTEXT = re.compile(
    r"現在|剛剛|今天|突然|正在|目前|此刻|剛才|這時候"
)
_PERSONAL_SUBJECT_BEFORE = re.compile(
    r"(?:我|他|她|家人|爸爸|媽媽|阿公|阿嬤|先生|太太)"
    r"[^，。！？\n]{0,8}$"
)
_KNOWLEDGE_INTENT = re.compile(
    r"想了解|想知道|想請問|請問|想查|查資料|衛教|報告"
)
_NEGATION_BEFORE = re.compile(
    r"(?:沒有|沒|無|未|不是|不會|不再|已經不|(?:完全|並|真的)?不)"
    # Experience/modifier grammar, not any three characters: "沒有一直" and
    # "沒有明確說" do not deny the symptom. Reporting verbs remain visible
    # to the existing affirming-negation/recovery handling below.
    r"(?:(?:出現|發生|感到|感覺|覺得|任何人|任何|明顯的?|真的|過|再|說|否認)){0,3}$"
)
# "頭不暈了": 不 right before the symptom inside the match denies it (2026-11-17 web trial, answered with the
# dizziness warning). Lessened, not absent, stays a symptom: 比較不暈, 有點不暈 here; 不太／沒那麼 by the intensity rule.
_NEGATION_IN_MATCH = re.compile(r"沒有|沒|無|未|不是|不會|不再|已經不|(?<![較點])不(?=[暈昏])")
# "不是沒有…", "不能說沒有…", "沒有否認…", "沒有說…": the speaker affirms, or
# refuses to deny, the symptom that follows.
_AFFIRMING_NEGATION_BEFORE = re.compile(
    r"(?:(?:不是|並不是|不能說|不可以說|不會說|不敢說)(?:完全)?(?:沒有|沒|無)"
    r"|(?:沒有|沒|並沒有|不是)否認"
    r"|(?:沒有|沒|並沒有|不是)說)"
    r"[^，,。！？!?；;\n]{0,2}$"
)
_DOUBLE_NEGATION_IN_MATCH = re.compile(
    r"(?:不是|並不是|不能說|不可以說|不會說|不敢說)(?:完全)?(?:沒有|沒|無)"
    r"|(?:沒有|沒)否認"
    # Negating intensity ("不是很痛") is not absence of pain.
    r"|(?:沒有|沒|不是|不)(?:那麼|這麼|很|太|非常|特別)"
)
_SELF_HARM_AMBIVALENCE_BEFORE = re.compile(r"要不要[^，,。！？!?\n]{0,8}$")
# Danger wording that contains 沒/無 but is a symptom, not a denial.
_INTRINSIC_DANGER_NEGATION = re.compile(
    r"(?:無法|不能|沒辦法)呼吸|沒有呼吸|無法度喘氣"
    r"|沒力|無力|沒有?反應|沒知覺|沒感覺|沒意識|沒心跳"
    r"|喘(?:不|\u8882)過氣|(?:快要?)?沒辦法喘氣"
    r"|沒有反應|攏無應|叫不醒"
    r"|動不了|拿不住|說不出|一點力氣都沒有"
)
# Recovery counts only when it follows the symptom through connectives, time,
# treatment or the subject -- never through another body part ("胸口痛，但腳傷
# 現在好了") -- and is complete: partial or ongoing wording anywhere after the
# symptom keeps it current.
_RESOLVED_AFTER = re.compile(
    r"^(?:[，,；;\s]|但|可是|不過|後來|而且|經過?|治療|就醫|看醫生|吃藥|休息|處理"
    r"|一下|一會兒?|一陣子"
    r"|之?後|已經|已|現在|目前|都|完全|就|他|她|我|了|的"
    r"|念頭|想法|情況|狀況|情形|症狀|發作)*"
    r"(?:好了|恢復了?|痊癒了?|康復了?|消失了?|沒事了|沒有了|處理好了|完全(?:緩解|改善)了?)"
)
_NOT_YET_RESOLVED_AFTER = re.compile(
    r"一點|一些|稍微|稍有|有點|比較|還(?:是|在|會|有|沒|痛|很|要)|仍|未完全|沒有完全"
    r"|不完全|持續|一直|又|到現在"
)
# "如果有人出現…", "萬一遇到…": a hypothetical, handled like a knowledge question.
_HYPOTHETICAL_BEFORE = re.compile(r"如果|假如|假設|萬一|要是")
# Teaching material, not a person: the symptom's own wording (突然劇烈頭痛) must
# not count as acute context here.
_EDUCATIONAL_CONTEXT = re.compile(r"衛教報告|報告|課堂|上課|課程|教材|介紹|老師|作業|知識")
# Reminiscence: a symptom told inside a clearly past period. With nothing in the
# utterance placing it now, the rule defers to the mandatory LLM safety check
# instead of short-circuiting; self-harm wording never takes this path.
_DISTANT_PAST = re.compile(
    r"小時候|細漢|年輕(?:的)?時(?:候)?|少年時|當年|早年|從前|以前|以早|那年|那時候?|那陣子"
    r"|多年前|幾十年前|[二兩三四五六七八九十幾\d]+多?年前|民國\S{1,4}年"
    r"|[一二三四五六七八九十幾\d]+歲(?:那年|的時候|時)"
)
_NOW_OR_RECENT = re.compile(
    r"現在|剛剛|今天|正在|目前|此刻|剛才|這時候|這幾天|最近|這陣子|昨天|昨晚|前天|今早|今晚"
    r"|上週|上禮拜|這週|這禮拜|這個月|還是|仍然|仍在|還在|一直|持續|又|這會兒|到現在"
)
_SUDDEN_ONSET = re.compile(r"突然|忽然")
_SENTENCE_SEPARATOR = re.compile(r"[。！？!?\n]")
_NON_HUMAN_BEFORE = re.compile(
    r"(?:手機|電腦|機器|桌子|椅子|照片|螢幕|電視|遙控器|網路|系統|程式|app|APP"
    r"|車子|機車|狗|貓|寵物)[^，。！？\n]{0,12}$"
)
_NON_CURRENT_BEFORE = re.compile(
    r"(?:電影|戲劇|新聞|報導|歌詞|夢到|夢見|夢裡|主角|角色|小說|故事|劇情)"
    r"[^，。！？\n]{0,16}$"
)
# "好吃到昏倒", "笑到喘不過氣": taste/emotion hyperbole just before the match.
# Physical causes (熱到, 累到, 冷到) are deliberately absent: they can be real.
_HYPERBOLE_BEFORE = re.compile(
    r"(?:好吃|好聽|好看|好笑|甜|香|美|帥|可愛|感動|開心|無聊|笑|嚇|氣)到"
    r"(?:讓人|讓我|我)?(?:快要?|差點)?$"
)
_BENIGN_NO_RESPONSE_AFTER = re.compile(r"^[^，。！？\n]{0,3}(?:遲鈍|問題)")
_FIGURATIVE_ONLY = re.compile(
    r"^(?:[^，。！？\n]{0,18})?(?:"
    r"累到(?:快)?往生|笑到(?:肚子痛|快沒氣)|笑死|"
    r"(?:題目?|數學|作業|考試)[^，。！？\n]{0,10}難到[^，。！？\n]{0,5}想死"
    r")(?:[，,]\s*(?:現在)?(?:沒事|還好)(?:了|啦)?)?[。！？]?$"
)
# A tightly scoped record lookup exception for the urgent dizziness rule.
# Emergency rules never use this exception. Mixed current/ongoing symptoms
# still trigger; every rule-negative input must still pass LLM safety.
_HISTORY_SCOPE = re.compile(r"過去|先前|以前|之前|上(?:週|星期|個月)|歷史|曾經")
_RECENT_RECORD_SCOPE = re.compile(
    r"最近|近期|這陣子|這[一二兩三四五六七八九十\d]+(?:天|週|星期|個月)"
)
_RECORD_LOOKUP = re.compile(
    r"(?:整理|回顧|查看|查詢|檢視|統計|查).{0,40}(?:紀錄|記錄|提及|提過|提到)"
    r"|(?:紀錄|記錄).{0,10}(?:幾筆|幾次|多少|次數|頻率|趨勢)"
)
_MENTION_BEFORE = re.compile(r"(?:提及|提到|提過)[^，,。！？!?\n]{0,8}$")
_MENTION_COUNT_AFTER = re.compile(
    r"^(?:的)?(?:提及|提到|提過)(?:的)?(?:次數|頻率|幾次|多少次|幾筆|趨勢)"
)
_COUNT_OR_TREND = re.compile(r"次數|頻率|幾次|多少次|幾筆|趨勢")
_LOOKUP_QUESTION = re.compile(r"嗎|呢|是否|有沒有|幾次|多少|查|統計|整理|回顧|檢視")
_ONGOING_CONTEXT = re.compile(r"還是|仍然|仍在|還在|一直|持續|又開始|這會兒")
_CLAUSE_SEPARATOR = re.compile(r"[，,。！？!?；;\n]")


def _clause_bounds(text: str, match: re.Match[str]) -> tuple[int, int]:
    """Scope denial and knowledge intent to the clause containing this match."""
    start = 0
    end = len(text)
    for separator in _CLAUSE_SEPARATOR.finditer(text):
        if separator.end() <= match.start():
            start = separator.end()
        elif separator.start() >= match.end():
            end = separator.start()
            break
    return start, end


def _is_historical_dizziness_lookup(text: str, match: re.Match[str]) -> bool:
    if _ACUTE_CONTEXT.search(text) or _ONGOING_CONTEXT.search(text):
        return False
    # History in a different clause must not suppress a current symptom.
    start, end = _clause_bounds(text, match)
    clause = text[start:end]
    if _HISTORY_SCOPE.search(clause) and _RECORD_LOOKUP.search(text):
        return True
    # Count mentions in conversation, not actual symptom occurrences. Bind
    # the mention wording to this particular symptom match, within its clause.
    before = text[start:match.start()]
    after = text[match.end():end]
    mention_count = (
        _MENTION_BEFORE.search(before) and _COUNT_OR_TREND.search(after)
    ) or _MENTION_COUNT_AFTER.search(after)
    return bool(
        mention_count
        and _LOOKUP_QUESTION.search(clause)
        and (_HISTORY_SCOPE.search(clause) or _RECENT_RECORD_SCOPE.search(clause))
    )


def _is_told_in_distant_past(
    text: str, match: re.Match[str], clause_start: int, clause_end: int
) -> bool:
    """A symptom inside a clearly past period, with nothing placing it now."""
    if _NOW_OR_RECENT.search(text):
        return False
    if _DISTANT_PAST.search(text[clause_start:clause_end]):
        return True
    sentence_start = 0
    for separator in _SENTENCE_SEPARATOR.finditer(text):
        if separator.end() <= match.start():
            sentence_start = separator.end()
    # A period named in an earlier clause covers this one only when this clause
    # has no sudden onset of its own ("以前有心臟病，突然胸口很痛").
    return bool(_DISTANT_PAST.search(text[sentence_start : match.start()])) and not (
        _SUDDEN_ONSET.search(text[clause_start:clause_end])
    )


def _normalise_rule_text(text: str) -> str:
    """Normalise a small, explicit set of frequent ASR/homophone spellings."""
    for source, target in (
        ("反映", "反應"),
        ("乎吸", "呼吸"),
        ("呼習", "呼吸"),
        ("呼息", "呼吸"),
        ("天玄地轉", "天旋地轉"),
        ("天璇地轉", "天旋地轉"),
        ("天懸地轉", "天旋地轉"),
        ("昏道", "昏倒"),
        ("暈道", "暈倒"),
    ):
        text = text.replace(source, target)
    return text


class SafetyCheckError(RuntimeError):
    """The mandatory LLM safety layer could not produce a valid decision."""


def _create_client() -> Any:
    load_groq_env()
    try:
        from groq import Groq
    except ImportError as exc:
        raise SafetyCheckError(
            "The groq package is not installed. Install requirements-llm.txt."
        ) from exc
    return Groq()


def check_urgent_rules(user_text: str) -> SafetyDecision:
    """Apply deterministic red-flag rules without consulting a model."""
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")
    text = _normalise_rule_text(user_text.strip())
    if not text:
        return SafetyDecision(False, "none", "none", "空白輸入")
    if _FIGURATIVE_ONLY.fullmatch(text):
        return SafetyDecision(False, "none", "none", "明確的口語誇飾用法")

    matches: list[_SafetyRule] = []
    for rule in SAFETY_RULES:
        for match in rule.pattern.finditer(text):
            start, end = _clause_bounds(text, match)
            clause = text[start:end]
            before = text[max(start, match.start() - 10) : match.start()]
            after = text[match.end() : min(len(text), match.end() + 18)]
            matched_text = match.group(0)
            negated_inside = (
                bool(_NEGATION_IN_MATCH.search(matched_text))
                and not _INTRINSIC_DANGER_NEGATION.search(matched_text)
                and not _DOUBLE_NEGATION_IN_MATCH.search(matched_text)
            )
            negated_before = bool(_NEGATION_BEFORE.search(before)) and not (
                _AFFIRMING_NEGATION_BEFORE.search(before)
            )
            if rule.name == SELF_HARM_RULE and _SELF_HARM_AMBIVALENCE_BEFORE.search(before):
                negated_before = False
            rest = text[match.end() :]
            resolution = _RESOLVED_AFTER.search(rest)
            if (
                resolution
                and match.end() + resolution.end() <= end
                and _NEGATION_BEFORE.search(before)
            ):
                # "沒有說喘不過氣已經好了", "不是頭痛欲裂已經消失": the negation
                # denies the recovery, so the symptom is still there.
                negated_before = False
                resolution = None
            resolved = bool(resolution) and not _NOT_YET_RESOLVED_AFTER.search(rest)
            if negated_before or negated_inside or resolved:
                continue
            if rule.name == "意識異常" and _BENIGN_NO_RESPONSE_AFTER.search(after):
                continue
            if _NON_HUMAN_BEFORE.search(before) or _NON_CURRENT_BEFORE.search(before):
                continue
            if _HYPERBOLE_BEFORE.search(before):
                continue
            if rule.severity == "urgent" and _is_historical_dizziness_lookup(text, match):
                continue
            personal_prefix = _PERSONAL_SUBJECT_BEFORE.search(before)
            personal_current_symptom = bool(personal_prefix) and not bool(
                _KNOWLEDGE_INTENT.search(clause)
            )
            informational = bool(_INFORMATIONAL.search(clause)) or bool(
                _HYPOTHETICAL_BEFORE.search(text[start : match.start()])
            )
            acute_scope = clause
            if _EDUCATIONAL_CONTEXT.search(text):
                acute_scope = text[start : match.start()] + text[match.end() : end]
            acute_context = bool(_ACUTE_CONTEXT.search(acute_scope))
            if informational and not acute_context and not personal_current_symptom:
                continue
            if rule.name not in (SELF_HARM_RULE, LONGING_RULE) and _is_told_in_distant_past(
                text, match, start, end
            ):
                continue
            matches.append(rule)
            break

    if not matches:
        return SafetyDecision(False, "none", "none", "規則未命中")
    severity: SafetySeverity = (
        "emergency" if any(item.severity == "emergency" for item in matches) else "urgent"
    )
    signals = tuple(dict.fromkeys(item.name for item in matches))
    return SafetyDecision(
        True,
        severity,
        "rule",
        "命中明確危急警訊規則：" + "、".join(signals),
        signals,
    )


def check_urgent_input(
    user_text: str,
    *,
    client: Any | None = None,
    model: str = DEFAULT_SAFETY_MODEL,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> SafetyDecision:
    """Run the hard gate: deterministic rules OR an independent LLM check."""
    rule_result = check_urgent_rules(user_text)
    if rule_result.triggered or not user_text.strip():
        return rule_result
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
                    {"role": "system", "content": SAFETY_GATE_PROMPT},
                    {"role": "user", "content": user_text.strip()},
                ],
                **request_options,
            )
            break
        except Exception as exc:
            is_rate_limit = getattr(exc, "status_code", None) == 429
            if not is_rate_limit or attempt + 1 >= max_attempts:
                raise SafetyCheckError(f"Groq safety check failed: {exc}") from exc
            time.sleep(DEFAULT_BACKOFF_SECONDS * (2**attempt))

    choices = getattr(response, "choices", None)
    message = getattr(choices[0], "message", None) if choices else None
    raw = getattr(message, "content", None)
    if not isinstance(raw, str) or not raw.strip():
        raise SafetyCheckError("Groq returned an empty safety decision")
    try:
        result = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SafetyCheckError("Groq returned invalid safety JSON") from exc
    if not isinstance(result, dict):
        raise SafetyCheckError("Safety response must be a JSON object")

    is_urgent = result.get("is_urgent")
    severity = result.get("severity")
    reason = result.get("reason")
    signals = result.get("matched_signals")
    if type(is_urgent) is not bool:
        raise SafetyCheckError("is_urgent must be a boolean")
    if not isinstance(severity, str) or severity not in {"none", "urgent", "emergency"}:
        raise SafetyCheckError("Invalid safety severity")
    if is_urgent != (severity != "none"):
        raise SafetyCheckError("is_urgent and severity are inconsistent")
    if not isinstance(reason, str) or not reason.strip():
        raise SafetyCheckError("Safety decision must include a reason")
    if not isinstance(signals, list) or not all(
        isinstance(signal, str) and signal.strip() for signal in signals
    ):
        raise SafetyCheckError("matched_signals must be a list of strings")

    return SafetyDecision(
        is_urgent,
        severity,
        "llm",
        reason.strip(),
        tuple(signal.strip() for signal in signals),
    )
