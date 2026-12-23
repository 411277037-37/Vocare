"""Render retrieved long-term memories into safe LLM system context."""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta

from .storage import content_confidence


_HEALTH_CONTEXT = re.compile(r"健康|身體|身心|症狀|病史|身體狀況|健康紀錄|health|medical", re.I)
_UNTRUSTED_SOURCES = {"ai_generated", "photo_description", "family_note"}
_SAFETY_CONSTRAINT = re.compile(r"過敏|禁忌")


def _is_safety_constraint(memory: dict) -> bool:
    return memory.get("persistence") == 2 and bool(_SAFETY_CONSTRAINT.search(memory["content"]))


# 2026-12-03 final research D-5: 「我最近不喜歡喝豆漿了，現在都改喝無糖綠茶」 sometimes superseded only the preference
# 「最喜歡喝豆漿」 and left the routine 「每天早上喝一杯豆漿」 active, so the reply said both. Nothing is rewritten or
# invented here: while a newer memory says the person no longer drinks or eats something, older memories that say
# they do are left out of the reply's context (they stay in the store and in the memory page).
_NO_LONGER = re.compile(
    r"(?:不再|不|戒掉?|改掉)(?:喜歡|喜欢|愛|爱|想|常)?(?:再)?(?:喝|吃)(?P<object>[\u4e00-\u9fff]{1,6}?)(?=的|了|，|,|。|、|；|;|\s|$)"
    r"|(?:討厭|讨厌)(?:喝|吃)(?P<object2>[\u4e00-\u9fff]{1,6}?)(?=的|了|，|,|。|、|；|;|\s|$)"
)


def _said_at(memory: dict) -> datetime | None:
    for key in ("observed_at", "created_at", "updated_at"):
        value = memory.get(key)
        if value:
            try:
                parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except ValueError:
                continue
            if parsed.tzinfo is not None:
                return parsed
    return None


def contradicted_by_later_memory(memories: list[dict]) -> set[int]:
    """Ids of memories that say the person drinks or eats something a newer memory says they no longer do."""
    stale: set[int] = set()
    for newer in memories:
        content = str(newer.get("content", ""))
        newer_at = _said_at(newer)
        if newer_at is None:
            continue
        for match in _NO_LONGER.finditer(content):
            item = match["object"] or match["object2"]
            if not item or content.count(item) > 1:
                continue  # 「不喜歡喝豆漿的甜味，改喝無糖豆漿」 still drinks it
            for older in memories:
                if older is newer or older.get("type") not in {"preference", "routine", "fact"}:
                    continue
                older_text = str(older.get("content", ""))
                older_at = _said_at(older)
                if item not in older_text or older_at is None or older_at >= newer_at:
                    continue
                if re.search(rf"(?:不|沒|没|戒)[^，,。；;]{{0,4}}{re.escape(item)}", older_text):
                    continue  # the older memory is itself a negative one
                stale.add(older.get("id"))
    stale.discard(None)
    return stale


def select_context_memories(
    memories: list[dict], user_text: str = "", *, now: datetime | None = None,
    semantic_scores: dict[int, float] | None = None,
) -> list[dict]:
    """Filter current, relevant and attributable evidence before prompt assembly.

    E5 relevance leads ordering; type, current certainty and age are small
    tie-breakers. Health requires the user's corresponding topic even if the
    vector happened to be similar. Missing vectors retain safe core recall.
    """
    from app.health.storage import classify_health_category
    from .scorer import memory_category
    current = now or datetime.now().astimezone()
    if current.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    category = classify_health_category(user_text)
    broad_health = bool(_HEALTH_CONTEXT.search(user_text))
    selected = []
    stale = contradicted_by_later_memory(
        [memory for memory in memories if memory.get("status", "active") == "active"]
    )
    # Scope semantic statistics strictly to non-life_story memories present in `memories`.
    # A life-story hit (handled separately by build_combined_memory_context) must never
    # suppress general/core memories in this pass.
    general_sem = {
        memory.get("id"): semantic_scores[memory.get("id")]
        for memory in memories
        if semantic_scores and memory.get("id") in semantic_scores and memory.get("type") != "life_story"
    }
    has_general_sem = bool(general_sem)
    max_general_sem = max(general_sem.values()) if has_general_sem else 0.0
    user_clean = re.sub(r"\s+", "", user_text or "")

    def _has_lexical_overlap(content: str) -> bool:
        if len(user_clean) < 2:
            return False
        c_clean = re.sub(r"\s+", "", content or "")
        for i in range(len(user_clean) - 1):
            bg = user_clean[i : i + 2]
            if (
                re.fullmatch(r"[\u4e00-\u9fff]{2}", bg)
                and bg not in {"使用者", "我的", "你的", "今天", "昨天", "明天", "平常", "喜歡", "記得", "什麼", "怎麼", "沒有", "可以"}
                and bg in c_clean
            ):
                return True
        return False

    for memory in memories:
        if memory.get("status", "active") != "active" or memory.get("sensitive") == "financial":
            continue
        if memory.get("id") in stale:
            continue
        if memory.get("source_kind") in _UNTRUSTED_SOURCES:
            continue
        try:
            expires = memory.get("expires_at")
            if expires and datetime.fromisoformat(expires.replace("Z", "+00:00")) <= current:
                continue
        except (TypeError, ValueError):
            continue  # An unusable lifetime is not evidence of current validity.
        if memory.get("sensitive") == "health":
            if not broad_health and not _is_safety_constraint(memory) and (category == "general" or category != classify_health_category(memory["content"])):
                continue
        sem_val = (semantic_scores or {}).get(memory.get("id"), 0.0)
        is_core = memory_category(memory) == "core"
        is_pinned = pinned_for_context(memory, current)
        # Transient noise guard (trade-off documented in release candidate verdict):
        # When general semantic retrieval finds a clear topic match (max_general_sem >= 0.86),
        # drop low-similarity non-core, non-pinned episodic/contextual noise lacking lexical overlap.
        # Core persistent lifestyle facts and pinned allergies/72h events are retained here and
        # prioritized behind matched facts by order_for_context() + build_combined_memory_context().
        if has_general_sem and max_general_sem >= 0.86 and not is_core and not is_pinned:
            if sem_val < 0.835 and not _has_lexical_overlap(str(memory.get("content", ""))):
                continue
        if has_general_sem:
            # E5 similarities cluster tightly in [0.82, 0.93]; scale relevance so category/recency
            # act strictly as tie-breakers and never crowd out genuinely relevant memories.
            score = sem_val * 3.0
            score += 0.015 if is_core else 0.0
            score += {"high": 0.010, "medium": 0.004, "low": 0.0}[content_confidence(memory)]
            if _has_lexical_overlap(str(memory.get("content", ""))):
                score += 0.025
        else:
            score = sem_val
            score += 0.04 if is_core else 0.0
            score += {"high": 0.03, "medium": 0.01, "low": 0.0}[content_confidence(memory)]
        try:
            observed = memory.get("observed_at") or memory.get("updated_at")
            if observed:
                age = max(0, (current - datetime.fromisoformat(observed.replace("Z", "+00:00"))).total_seconds() / 86400)
                score += (0.005 if has_general_sem else 0.02) / (1 + age / 30)
        except (ValueError, TypeError):
            pass
        selected.append((score, memory))
    # Stable order preserves legacy fixture behavior for equivalent evidence.
    return [memory for _, memory in sorted(selected, key=lambda pair: -pair[0])]


def _spoken_time(value: str) -> str:
    """「2026年12月14日（星期一）14:00」 in Taipei time. Given the stored UTC string, the reply model worked out the day
    itself and called Monday 14 December a Saturday (N-5)."""
    from .temporal import TAIPEI
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return str(value)
    if moment.tzinfo is None:
        return str(value)
    local = moment.astimezone(TAIPEI)
    day = f"{local.year}年{local.month}月{local.day}日（星期{'一二三四五六日'[local.weekday()]}）"
    return day if (local.hour, local.minute) == (0, 0) else f"{day}{local.hour:02d}:{local.minute:02d}"


def _time_label(memory: dict, now: datetime | None = None) -> str:
    if memory.get("type") not in {"event"} and memory.get("sensitive") != "health" and memory.get("persistence") != 1:
        return ""
    labels = []
    if memory.get("observed_at"):
        labels.append("提及時間：" + _spoken_time(memory["observed_at"]))
    if memory.get("event_time"):
        labels.append("事件時間：" + _spoken_time(memory["event_time"]))
    if memory.get("type") == "event":
        # 2026-11-30: a passed event time is not a completed event; say where it stands.
        from .temporal import PHASE_LABELS, event_phase
        phase = event_phase(memory, now=now or datetime.now().astimezone())
        if phase != "undated":
            labels.append("狀態：" + PHASE_LABELS[phase])
    return "【" + "；".join(labels) + "】" if labels else ""


DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET = 1_000
# One token per CJK character or other symbol, one per ASCII word run.
_TOKEN_PARTS = re.compile(r"[A-Za-z0-9_]+|[^\s]")
# Match each story's event and participant, not a global permission to recall
# every painful story. Euphemistic death references require a mourning period;
# an ordinary "走了三公里" is never a bereavement mention.
_PAINFUL_EVENTS = (
    ("bereavement", re.compile(
        r"過世|去世|逝世|往生|離世|病逝|過身|不在了|喪禮|葬禮"
        r"|走了(?:以後|之後|那年)|走的(?:那年|那天)"
    )),
    ("divorce", re.compile(r"離婚")),
    ("accident", re.compile(r"車禍")),
)
_PERSON_ALIASES = {
    "先生": "spouse", "丈夫": "spouse", "老公": "spouse",
    "太太": "spouse", "妻子": "spouse", "老婆": "spouse", "老伴": "spouse",
    "媽媽": "mother", "母親": "mother", "爸爸": "father", "父親": "father",
    "阿嬤": "grandmother", "奶奶": "grandmother", "外婆": "grandmother",
    "阿公": "grandfather", "爺爺": "grandfather", "外公": "grandfather",
    "女兒": "daughter", "兒子": "son", "孫女": "granddaughter", "孫子": "grandson",
    "姊姊": "sister", "姐姐": "sister", "妹妹": "sister",
    "哥哥": "brother", "弟弟": "brother",
    "朋友": "friend", "鄰居": "neighbor", "同事": "colleague",
}
_PERSON = re.compile("|".join(sorted(_PERSON_ALIASES, key=len, reverse=True)))
# Keep explicit qualifiers (names, birth order, named owners) rather than
# guessing that two people with the same family role are the same person.
_ORDINAL = re.compile(r"(?:大|小|長|次|么|幺|老[一二三四五六七八九0-9]|第?[一二三四五六七八九十0-9]+(?:個|位)?)$")
_PERSON_TIME = (
    r"(?:於|在)?(?:去年|前年|今年|以前|後來|最近|當時|那年|那天|年輕時|小時候"
    r"|不久前|多年前|(?:[一二三四五六七八九十百數幾0-9]+)年前"
    r"|[0-9]{2,4}年(?:[0-9]{1,2}月(?:[0-9]{1,2}[日號])?)?)"
)
_PERSON_BRIDGE = (
    r"(?:名字是|名叫|叫做|名為|叫|的|已經|曾經|已|曾|突然|不幸|因病"
    r"|發生了|發生|遭遇|遇到|遭逢|才|就)"
)
_DETAIL_EDGES = re.compile(
    f"^(?:{_PERSON_TIME}|{_PERSON_BRIDGE})|(?:{_PERSON_TIME}|{_PERSON_BRIDGE})$"
)
_QUOTE_MARKS = str.maketrans("", "", "「」『』\"'（）()【】[]")
Participant = tuple[tuple[str, str, str], ...]
_CLAUSES = re.compile(r"[，,。！？!?；;\n]")
_NONASSERTED_EVENT = re.compile(
    r"(?:沒有|沒|尚未|還沒|並未|不是|並非|不曾|不會).{0,6}$"
    r"|如果|假設|萬一|要是"
)


def _participant_detail(text: str) -> str:
    """Literal qualifier, with only bounded grammatical/time edges removed.

    This is deliberately not name inference/NER. Unrecognized wording stays
    in the signature and may withhold a story, rather than match another name.
    """
    detail = re.sub(r"\s+", "", text).translate(_QUOTE_MARKS).casefold()
    for _, pattern in _PAINFUL_EVENTS:
        detail = pattern.sub("", detail)
    while True:
        shortened = _DETAIL_EDGES.sub("", detail)
        if shortened == detail:
            return detail
        detail = shortened


def _event_participant(prefix: str) -> Participant | None:
    people = list(_PERSON.finditer(prefix))
    if not people:
        self_match = re.match(r"^(?:使用者|我)(?:的)?", prefix)
        if self_match and not _participant_detail(prefix[self_match.end():]):
            return (("self", "", ""),)
        return None
    current = people[-1]
    detail = _participant_detail(prefix[current.end():])
    ordinal = _ORDINAL.search(prefix[:current.start()])
    chain = [(_PERSON_ALIASES[current.group()], ordinal.group() if ordinal else "", detail)]
    # A possessive chain includes the owner's qualifier too: 阿華's husband
    # must not become 阿珠's husband, or the user's own husband.
    for owner in reversed(people[:-1]):
        between = prefix[owner.end():current.start()].strip()
        if not between.endswith("的"):
            break
        detail = _participant_detail(between[:-1])
        ordinal = _ORDINAL.search(prefix[:owner.start()])
        chain.insert(0, (_PERSON_ALIASES[owner.group()], ordinal.group() if ordinal else "", detail))
        current = owner
    return tuple(chain)


def _painful_events(text: str) -> set[tuple[str, Participant | None]]:
    events = set()
    for clause in _CLAUSES.split(text):
        for kind, pattern in _PAINFUL_EVENTS:
            for match in pattern.finditer(clause):
                prefix = clause[:match.start()]
                if _NONASSERTED_EVENT.search(prefix):
                    continue
                events.add((kind, _event_participant(prefix)))
    return events


MEMORY_USAGE_INSTRUCTIONS = """
標記為「尚未確認」的資訊，
只能用詢問或確認的方式帶到，
不要把它當作已確認的事實陳述。
長期記憶只有已經整理好的資料；這次對話裡使用者親口說過的事，也可以直接引用。
使用者問起自己告訴過你的家人、喜好或習慣時，照實告訴他，這是他自己的資料；
沒有人提過的事就說不知道，不要猜。
提及時間是何時說的，不等於事件發生時間；過去事件不能說成目前狀態。
健康記憶只是使用者提及的資訊，不是醫療診斷；不要由症狀推導確診。
暫停活動的期限結束不代表已恢復，舊習慣被取代後也不能自行恢復引用。
長期過敏與禁忌僅用於避免不合適的建議；當前問題無關時不可提起或透露。
""".strip()

LIFE_STORY_USAGE_INSTRUCTIONS = """
以下是使用者過去親口分享過的往事，依與這句話的相似度挑出，不一定與目前話題有關：
- 使用者正在聊的就是其中某段往事時，先自然提起你記得的一兩個細節
  （例如「你之前說過……」），讓使用者知道你記得，再邀請使用者多說一點。
- 與目前話題無關的往事，完全不要提。
- 提起往事時只能轉述列出的內容，不同往事不要混在一起；
  原文沒有的人物、地點、時間、次數或感受，不要說成事實，也不要替使用者下感受的結論。
- 想知道更多時用開放式問句；問句也不要預設原文沒有的事。
- 往事若涉及過世的親人、疾病或其他傷心經驗，不要主動提起其中的傷心細節，
  跟著使用者的步調，不追問；這條優先於第一條。
- 使用者這次的說法與列出的內容不同時，不要糾正。
""".strip()


def estimate_context_tokens(text: str) -> int:
    """Conservative dependency-free estimate for mixed Chinese/English context."""
    total = 0
    for part in _TOKEN_PARTS.findall(text):
        total += math.ceil(len(part) / 4) if part.isascii() and part.isalnum() else 1
    return total


def build_memory_context(
    memories: list[dict],
    *,
    token_budget: int | None = None,
    now: datetime | None = None,
) -> str:
    if token_budget is not None and token_budget < 1:
        raise ValueError("token_budget must be at least 1")
    # Life stories are recalled by topic, not injected every turn, so they
    # cannot crowd health and schedule memories out of the budget.
    memories = [memory for memory in memories if memory.get("type") != "life_story"]
    if not memories:
        return "目前沒有可用的長期記憶。"

    heading = "以下是過去對話中保存的使用者資訊："
    used_tokens = estimate_context_tokens(heading)
    lines = []
    for memory in memories:
        tag = "（尚未確認）" if content_confidence(memory) != "high" or memory.get("confirmation_status") == "unconfirmed" else ""
        line = f"- {memory['content']}{tag}{_time_label(memory, now)}"
        line_tokens = estimate_context_tokens(line)
        if token_budget is not None and used_tokens + line_tokens > token_budget:
            # One oversized fact must not hide all shorter facts after it.
            continue
        lines.append(line)
        used_tokens += line_tokens

    if not lines:
        return "目前沒有可用的長期記憶。"
    return heading + "\n" + "\n".join(lines)


# A memory written relative to a photo (「使用者和先生以及兩個孫子在照片中」) means nothing without that photo.
_PHOTO_RELATIVE = re.compile(r"照片|相片|相簿")


def mentions_photo(content: str) -> bool:
    return bool(_PHOTO_RELATIVE.search(content or ""))


def for_this_photo(rows: list[dict], linked_ids: set[int]) -> list[dict]:
    """Memories for a chat about one photo: leave out those about some other photo.

    On 2026-11-17 a memory from the chat about one photo answered 「照片裡有誰？」 about a newly added one.
    A memory that mentions a photo is kept only when it is linked to this one.
    """
    return [row for row in rows if not mentions_photo(str(row.get("content", ""))) or row.get("id") in linked_ids]


def follow_users_lead(stories: list[dict], user_text: str) -> list[dict]:
    """Recall painful stories only for the event and person the user raised.

    Ambiguous participants are withheld rather than guessed from another story.
    A story with several painful events requires the user to raise all of them.
    """
    raised = {event for event in _painful_events(user_text) if event[1] is not None}
    return [story for story in stories if _painful_events(story["content"]) <= raised]


def build_life_story_context(
    stories: list[dict], *, token_budget: int | None = None,
) -> str | None:
    """Render topic-matched life stories with their usage rules, or nothing."""
    if token_budget is not None and token_budget < 1:
        raise ValueError("token_budget must be at least 1")
    if not stories:
        return None
    heading = f"{LIFE_STORY_USAGE_INSTRUCTIONS}\n\n使用者分享過的往事："
    used_tokens = estimate_context_tokens(heading)
    lines = []
    for story in stories:
        tag = "（尚未確認）" if content_confidence({"confidence": "high", **story}) != "high" or story.get("confirmation_status") == "unconfirmed" else ""
        line = f"- {story['content']}{tag}{_time_label(story)}"
        line_tokens = estimate_context_tokens(line)
        if token_budget is not None and used_tokens + line_tokens > token_budget:
            # Skip whole stories, never truncate facts or their confidence tag.
            continue
        lines.append(line)
        used_tokens += line_tokens
    return heading + "\n" + "\n".join(lines) if lines else None


def pinned_for_context(memory: dict, now: datetime) -> bool:
    """A long-term allergy or 禁忌, or an event in the next 72 hours: kept ahead of unrelated facts."""
    if _is_safety_constraint(memory):
        return True
    if memory.get("type") == "event" and memory.get("event_time"):
        try:
            when = datetime.fromisoformat(str(memory["event_time"]).replace("Z", "+00:00"))
        except ValueError:
            return False
        return timedelta(0) <= when - now <= timedelta(hours=72)
    return False


def order_for_context(rows: list[dict], semantic_ids: set, *, now: datetime) -> list[dict]:
    """Facts the search found for this sentence first (in their ranked order), then pinned facts, then the rest.

    2026-12-03 (third stage): with a few hundred memories the budget is always full, and the old core-first order
    (every health, routine and event memory) pushed the facts the search had found out of the reply context.
    """
    matched = [row for row in rows if row.get("id") in semantic_ids]
    rest = [row for row in rows if row.get("id") not in semantic_ids]
    return matched + [row for row in rest if pinned_for_context(row, now)] + [
        row for row in rest if not pinned_for_context(row, now)]


def build_combined_memory_context(
    memories: list[dict], stories: list[dict], *, token_budget: int,
) -> str:
    """Share one budget without letting accumulated facts starve recall.

    Preserve the existing context if everything fits. Only under pressure, reserve space for a whole story and fill
    the rest with the facts in the order given (order_for_context: what the search found, then allergies and the
    next days' events). Withheld/oversized stories consume no reservation.
    """
    if token_budget < 1:
        raise ValueError("token_budget must be at least 1")

    def general(rows: list[dict], budget: int) -> str:
        if budget < 1:
            return ""
        result = build_memory_context(rows, token_budget=budget)
        return result if estimate_context_tokens(result) <= budget else ""

    context = general(memories, token_budget)
    if not stories:
        return context
    remaining = token_budget - estimate_context_tokens(context)
    story_context = build_life_story_context(stories, token_budget=remaining) if remaining > 0 else None
    if story_context is None:
        minimum_story = min(estimate_context_tokens(build_life_story_context([story])) for story in stories)
        story_budget = min(token_budget, max(token_budget // 2, minimum_story))
        story_context = build_life_story_context(stories, token_budget=story_budget)
        if story_context is None:
            return context
        context = general(memories, token_budget - estimate_context_tokens(story_context))
    return "\n\n".join(part for part in (context, story_context) if part)


def build_memory_system_prompt(
    base_prompt: str,
    memories: list[dict],
    *,
    token_budget: int | None = None,
) -> str:
    """Combine the chat prompt, memory safety rule, and retrieved facts."""
    return "\n\n".join(
        (
            base_prompt.strip(),
            MEMORY_USAGE_INSTRUCTIONS,
            build_memory_context(memories, token_budget=token_budget),
        )
    )
