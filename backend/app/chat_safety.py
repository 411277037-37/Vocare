"""Local triage shared by chat intake, reply preview and the agent."""

from enum import Enum
import re
import unicodedata

EMERGENCY_SIGNALS = "胸痛、呼吸困難、嚴重出血、失去意識或無法起身"
EMERGENCY_ACTION = "請立即撥打 119，或請身邊的人立刻幫忙。"


class ChatTriage(str, Enum):
    NONE = "none"
    NEEDS_HUMAN = "needs_human"
    IMMEDIATE = "immediate"


# Normalize a small set of observed input variants. Broad fuzzy matching could
# turn unrelated words into emergency signals or destroy negation.
_VARIANTS = str.maketrans("裏没气难护车晕", "裡沒氣難護車暈")
_TYPOS = (
    ("呼息", "呼吸"), ("呼西困難", "呼吸困難"), ("喘不過汽", "喘不過氣"),
    ("救戶車", "救護車"), ("流血不只", "流血不止"), ("暈到", "暈倒"),
    ("跌到起不來", "跌倒起不來"),
)
_SENTENCE = re.compile(
    r"[。！!？?；;\n]+|但是|可是|而是|但(?=我|他|她|現在|剛|胸|呼|喘|血|仍|還)|不過(?=我|他|她|現在)"
)
_CLAUSE = re.compile(r"[，,：:]+")
_CURRENT = re.compile(r"現在|目前|今天|此刻|正在|突然|剛才|剛剛|還在|到現在|剛(?=跌|摔|滑|昏|暈|倒|發現)")
_PAST = re.compile(r"昨(?:天|晚|夜)|前天|上(?:週|星期|個月)|以前|當年|當時|之前|幾天前|小時前|曾經|那次")
_HYPOTHETICAL = re.compile(r"如果|萬一|假如|假設")
_CONTEXT_ONLY = re.compile(
    r"(?:新聞|電視|影片|小說|課本|報導|文章|電影|劇裡|故事|教學)"
    r"|演習|演練|開玩笑|測試|假裝"
)
_SIMULATION = re.compile(r"^(?:(?:這|那)是|只是|純粹|我在|我們在)?(?:開玩笑|測試|演習|演練)(?:而已|啦|喔|哦)?$")
_EDUCATIONAL = re.compile(
    r"是什麼|是甚麼|怎麼定義|有什麼症狀|有哪些症狀|是指什麼|幾號|一般來說|算(?:不算)?緊急嗎"
)
_NEGATED = re.compile(
    r"(?:沒有|沒在|並未|未曾|不曾|不是|不再|不會|無|不想|不需要|不用|不要|別)"
    r"(?:再|真的|出現|發生|感到|感覺|有|需要|那麼|任何)?(?:[胸出流]?(?:痛|血))?"
    r"(?:[、及或和]|也)?(?:並未|沒有|也沒|沒)?$"
    r"|(?:沒|沒有)(?:感到|感覺|再)?$"
)
_RESOLVED = re.compile(
    r"^(?:我|他|她|人)?(?:現在|目前|已經|後來|真的|還好)?(?:已|都)?"
    r"(?:恢復(?:正常|呼吸|意識)?|痊癒|沒事|沒問題|好了|不痛了|能呼吸了|醒了)"
    r"(?:了|啦|喔|哦|的)?$"
)
_RESOLVED_SUFFIX = re.compile(r"^(?:已經|已)?(?:沒有了|好了|恢復了|痊癒了|改善了|沒事了)")
_UNCERTAIN = re.compile(r"好像|似乎|疑似|可能|懷疑|不確定|不知道|是不是|會不會|有沒有|是否|擔心會|差點")
_HISTORIC_QUOTE = re.compile(r"(?:(?:看到|看了|聽到|聽說).{0,6})?(?:新聞|電視|影片|電影|報導|故事|文章)(?:在|說|裡)?")
_CALL = re.compile(
    r"(?:(?:請|快|趕快|幫(?:我|他|她)?|麻煩|拜託|立刻|馬上|需要){1,5}"
    r"(?:叫|找|打|撥|聯絡|喊)?(?:一?輛)?(?:救護車|119)(?!\d))"
    r"|^(?:叫救護車|打119|撥119|119)(?:啊|呀|喔|啦)?$"
)
_CALL_TARGET = re.compile(r"救護車|(?<!\d)119(?!\d)")
_FALL = re.compile(r"跌倒|摔倒|滑倒|跌了一跤|摔了一跤|倒在地上")
_DISTRESS = re.compile(
    r"胸痛|胸口(?:有點|非常|突然|一直在|一直|像被壓著|真的|好|很|超|真|劇|絞|刺|悶|壓|又|的){0,4}[痛疼]"
    r"|胸(?:前|部)劇痛|心口(?:好|很|突然)?[痛疼]"
    r"|呼吸(?:很|好|非常|越來越|有點)?(?:困難|不順|不過來)|上氣不接下氣"
    r"|[喘吸]不[過到上進](?:來|去)?氣|(?:喘|呼吸|吸氣|吸)不上來|(?:喘|吸)不了氣"
    r"|吸不到空氣|(?:氣|空氣)(?:都)?吸不進去"
    r"|(?:沒辦法|無法|不能)(?:正常)?呼吸|(?:沒|沒有|沒了)呼吸(?![很好非]|困難|不順|問題|異常)"
    r"|快窒息|窒息|噎(?:到|住)了?(?:.{0,4}(?:不能說話|喘不過氣))"
    r"|嚴重出血|(?:一直|大量)流血|流血(?:不止|停不下來|止不住)|血(?:流不停|流好多|止不住|停不了|流個不停)"
    r"|失去意識|(?:昏|暈)倒|昏迷不醒|叫不醒(?!(?:那台|這台|我的)?(?:電腦|手機|機器))|沒(?:有)?意識"
    r"|(?:倒在地上|倒下).{0,5}(?:沒(?:有)?反應|動也不動)"
    r"|(?:跌倒|摔倒|滑倒|跌了一跤|摔了一跤)(?:後|了)?(?:一直|就|還)?(?:爬|站|起)不(?:起)?來"
    r"|(?:無法|沒辦法|不能)(?:自己)?(?:起身|站起來|爬起來)|站不起來|爬不起來"
    r"|(?:想|要|打算|準備)(?:自殺|自傷|傷害自己|結束(?:自己的)?生命)|(?:不想|不願)活了"
)
_WEAK = re.compile(
    r"胸(?:口)?[好很有點]*悶|(?:有點|忽然)?喘(?:了|啊|得很厲害)?$|快不行了|起不來(?!床|勁)"
)
_STRONG_HELP = re.compile(r"^(?:(?:快|拜託|請)(?:來)?救(?:我|他|她)|救命)(?:啊|啦|呀|喔|哇)?$")
_THIRD_PERSON = re.compile(r"^(?:他|她|我(?:媽|爸|朋友|家人)|隔壁|有人|家人|長輩|阿公|阿嬤|阿伯)")


def _normalize(text):
    text = re.sub(r"[^\S\n]+", "", unicodedata.normalize("NFKC", text)).translate(_VARIANTS)
    for typo, correct in _TYPOS:
        text = text.replace(typo, correct)
    return text


def _negated(prefix):
    return _NEGATED.search(re.sub(r"是不是|要不要", "", prefix)) is not None


def _negated_list(prefix):
    first, separator, _ = prefix.partition("、")
    return bool(separator and (symptom := _DISTRESS.search(first)) and _negated(first[:symptom.start()]))


def triage_chat_emergency(text: str) -> ChatTriage:
    result = ChatTriage.NONE
    for sentence in _SENTENCE.split(_normalize(text)):
        verdict = _triage_sentence([part for part in _CLAUSE.split(sentence) if part])
        if verdict == ChatTriage.IMMEDIATE:
            return verdict
        if verdict == ChatTriage.NEEDS_HUMAN:
            result = verdict
    return result


def _triage_sentence(clauses):
    if any(_SIMULATION.fullmatch(clause) for clause in clauses):
        return ChatTriage.NONE
    result = ChatTriage.NONE
    reported = False
    historical = False
    hypothetical = False
    third_person = False
    recent_fall = False
    for clause in clauses:
        if _RESOLVED.fullmatch(clause):
            # A current resolution supersedes a preceding historic report,
            # but a new positive clause later in the message is still checked.
            if not (third_person and clause.startswith("我")):
                result = ChatTriage.NONE
                historical = False
                recent_fall = False
            continue
        if _HYPOTHETICAL.search(clause):
            hypothetical = True
            continue
        if _HISTORIC_QUOTE.search(clause):
            reported = True
            continue
        if _PAST.search(clause):
            historical = True
        # Reported third-person emergencies still count. An explicit current
        # clause overrides a previous report or historic setup.
        if _CURRENT.search(clause) and not (_PAST.search(clause) or _CONTEXT_ONLY.search(clause)):
            reported = historical = False
        if hypothetical or _CONTEXT_ONLY.search(clause) or _EDUCATIONAL.search(clause):
            continue
        call = _CALL.search(clause) or _STRONG_HELP.fullmatch(clause)
        if not call and _UNCERTAIN.search(clause):
            call = _CALL_TARGET.search(clause)
        if call:
            before = clause[:call.start()]
            if not (reported or historical or _negated(before) or _UNCERTAIN.search(before)):
                return ChatTriage.IMMEDIATE
            if not (reported or historical or _negated(before)):
                result = ChatTriage.NEEDS_HUMAN
        if reported or historical:
            continue
        if recent_fall and re.fullmatch(r"(?:人|他|她|我)?(?:還是|還|一直)?(?:起不來|沒有反應|沒反應)(?:了|啊|啦)?", clause):
            result = ChatTriage.IMMEDIATE
        if fall := _FALL.search(clause):
            recent_fall = not (_negated(clause[:fall.start()]) or _UNCERTAIN.search(clause[:fall.start()]))
        for match in _DISTRESS.finditer(clause):
            before, after = clause[:match.start()], clause[match.end():]
            if (_negated(before) or _RESOLVED_SUFFIX.match(after)
                    or before.endswith("不") and match.group().startswith(("想", "要", "打算", "準備"))):
                continue
            # Denials of the first symptom carry across an unqualified list.
            if _negated_list(before):
                continue
            if re.search(r"(?:笑|累|氣|嚇)到(?:快|差點|都)?$", before) and not _CURRENT.search(before):
                continue
            if match.group() == "叫不醒" and re.search(r"睡過頭|睡太熟", before):
                continue
            if _UNCERTAIN.search(before) or after.startswith(("嗎", "不是我")):
                if result == ChatTriage.NONE:
                    result = ChatTriage.NEEDS_HUMAN
            else:
                result = ChatTriage.IMMEDIATE
                third_person = bool(_THIRD_PERSON.match(clause))
        if result == ChatTriage.NONE:
            for match in _WEAK.finditer(clause):
                before, after = clause[:match.start()], clause[match.end():]
                if _negated(before) or _RESOLVED_SUFFIX.match(after):
                    continue
                if re.search(r"太睏|賴床|起不來床|起床|運動後|跑完|爬樓梯|一下子", clause):
                    continue
                result = ChatTriage.NEEDS_HUMAN
                break
    return result


def is_immediate_chat_emergency(text: str) -> bool:
    return triage_chat_emergency(text) == ChatTriage.IMMEDIATE
