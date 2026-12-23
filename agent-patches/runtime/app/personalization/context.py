"""Build six transparent LinUCB features from current text and existing stores."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from app.health.storage import HealthObservationStore
from app.memory.storage import MemoryStore, content_confidence

from .schemas import PersonalizationContext, StrategyAction


_NOT_TIRED = re.compile(r"不累|沒有累|不疲倦|精神(?:很|還)?(?:好|不錯)|有精神")
_TIRED = re.compile(r"累|疲倦|沒精神|精神不好|想休息")
_WALKING = re.compile(r"散步|走路|出去走|運動")
_WALKING_NEGATIVE = re.compile(r"不喜歡.{0,5}(?:散步|走路|運動)|不想.{0,5}(?:散步|走路|運動)")
# A long-term dislike of music in memory (2026-12-02 final fixes). Not a model feature: the feature schema stays v2;
# it only keeps music out of the candidates while the memory is active. 「不喜歡唱歌」 is not a dislike of listening.
_MUSIC = re.compile(r"音樂|聽歌|歌曲")
_MUSIC_NEGATIVE = re.compile(r"(?:不太?喜歡|不愛|討厭|不想)(?:聽)?(?:音樂|歌曲|聽歌|歌)")
# The person asks for an activity now (2026-12-02 final fixes): 「我想去散步」「放首歌給我聽」「我想休息一下」.
# 「不想去散步」「要不要去散步」 are not requests.
_REQUESTED_ACTIVITY = (
    ("walk_suggestion", re.compile(
        r"(?:想|要|願意|打算)(?:出去|去)?(?:散步|走走|走一走|走路)|(?:陪|帶)我(?:出去|去)?(?:散步|走走)"
        r"|(?:去|出去)(?:散步|走走)(?:吧|好了)")),
    ("music_suggestion", re.compile(r"(?:想|要)聽(?:一點|點|些)?(?:輕|懷舊)?(?:音樂|歌|老歌|首歌|一首歌|點歌)|(?:放|播)(?:一?首|點)?(?:輕|懷舊)?(?:歌|老歌|音樂)")),
    ("rest_suggestion", re.compile(r"(?:想|要)(?:回房間|回去|去)?(?:休息|躺一下|躺躺|睡一下|小睡)")),
)
_REQUEST_NEGATED = re.compile(r"[不沒別]$")
_RECENT_ACTIVITY = re.compile(r"(?:剛|今天|最近|這幾天).{0,8}(?:散步|走路|運動)")
_NO_RECENT_ACTIVITY = re.compile(r"(?:沒有|沒|很少|不太).{0,6}(?:散步|走路|運動)")
# The current sentence mentions a health problem or grief/low mood. Suggesting a walk or music then
# reads as brushing it off (2026-10-25 readiness check: 「吃東西很容易嗆到」→「要不要出去走走」), so only
# keeping the conversation going (or rest, when tired) stays eligible. A guardrail, not a model feature:
# LinUCB's six features and the simulation are unchanged.
_CURRENT_CONCERN = re.compile(
    r"嗆到|嗆咳|噎|吞嚥|吞不下|忘記事情|忘東忘西|健忘|記性|記不住|頭暈|暈眩|眩暈|痛|發麻|麻麻|喘|咳嗽"
    r"|跌倒|摔倒|不舒服|沒力氣|無力|睡不著|失眠|便秘|拉肚子|發燒|血壓|血糖"
    # Added 2026-10-26: ordinary complaint wording the first list missed (chat_health_tip DEV, C0 replies).
    r"|暈|痠|酸痛|睡不好|睡得不好|睡得不太好|沒睡好|半夜醒|醒來[一兩二三幾]次|沒胃口|沒有胃口|胃口不好|吃不下"
    r"|口乾|嘴巴乾|嘴巴好乾|癢|腫|卡卡|流血|出血|難入睡|睡不太著|不好睡|心情[^，。！？,.!?\s]{0,2}(?:悶|不好|差)|悶悶"
    r"|東西找不到|找不到東西|記不得|認不得|迷路|重複問|重複說"
    r"|頻尿|夜尿|起來上廁所|跑廁所"
    # Added 2026-11-12 (exploratory web replies): appetite wording and tiredness of living.
    r"|胃口不太好|胃口變差|胃口很差|活著好累|活著很累|活著沒意思|活得好累"
    r"|難過|傷心|低落|憂鬱|鬱悶|孤單|寂寞|想哭|哭了|過世|往生|去世|走了以後"
    r"|(?:老伴|先生|太太|老公|老婆|爸爸|媽媽|爸|媽|另一半)(?:已經)?走了|想念|煩惱|焦慮|害怕|擔心|胡思亂想"
    # Added 2026-12-22 (CareScore SN19): 「我現在覺得有點冷，一直發抖」 was answered with a question about something else.
    r"|發抖|發冷|畏寒|打(?:冷|寒)顫|忽冷忽熱"
)


def mentions_current_concern(user_text: str) -> bool:
    return bool(_CURRENT_CONCERN.search(user_text))


# Loneliness, missing someone, family staying away (2026-11-13 reply DEV: 「孩子都很忙，很少回來看我。」
# 「晚上一個人吃飯，覺得冷冷清清的。」 are not in the concern list above).
_LONELINESS = re.compile(
    r"寂寞|孤單|孤獨|冷清|空虛|沒(?:有)?人(?:陪|理|說話|聊)|一個人(?:吃飯|在家|住|過)"
    r"|很少回來|不回來|沒回來|沒來看|想念|好想(?:他|她|你們|孩子|兒子|女兒|孫)|常(?:常)?想(?:起)?(?:他|她)"
    r"|(?:老伴|先生|太太|老公|老婆|爸爸|媽媽|爸|媽|另一半)(?:已經)?走了|過世的|去世的|往生的"
)
# Family far away (2026-11-14, round-3 confirmation: 「我兒子在美國，一年才回來一次。」 was not caught).
_FAMILY_AWAY = re.compile(r"(?:才|只)(?:回來|見)(?:一次|一趟|一面)|很少見(?:到|面)|見不到|不在身邊|只剩(?:下)?我|只有我(?:一個)?(?:人|在家)")
# A wider list for grief, people gone, nobody coming, missing family and busy children was tried on 2026-11-14 and
# NOT adopted: on fresh sentences it accepted 8 of 16 lonely ones against the 12 required
# (eval/data/loneliness_detection_rule_20261114.md); wording alone does not cover how loneliness is said.


def mentions_loneliness(user_text: str) -> bool:
    return bool(_LONELINESS.search(user_text) or _FAMILY_AWAY.search(user_text))


_PHYSICAL_HEALTH_CATEGORIES = {
    "dizziness",
    "mobility",
    "pain",
    "swallowing",
    "respiratory",
    "cardiovascular",
}


def encode_time_of_day(hour: int) -> float:
    if not 0 <= hour <= 23:
        raise ValueError("hour must be between 0 and 23")
    if 5 <= hour < 12:
        return 0.25
    if 12 <= hour < 17:
        return 0.5
    if 17 <= hour < 22:
        return 0.75
    return 1.0


def infer_fatigue(user_text: str) -> float:
    if _NOT_TIRED.search(user_text):
        return 0.0
    if _TIRED.search(user_text):
        return 1.0
    return 0.5


class ContextFeatureBuilder:
    def __init__(
        self,
        *,
        memory_store: MemoryStore,
        health_store: HealthObservationStore,
    ) -> None:
        self.memory_store = memory_store
        self.health_store = health_store
        # Activities a confirmed long-term memory says the person dislikes, from the last build (not a feature).
        self.last_disliked_activities: frozenset[str] = frozenset()
        # How many health records of the last 7 days the last build read: 0 means unknown, not healthy.
        self.last_health_record_count: int | None = None

    def build(
        self,
        user_text: str,
        *,
        previous_acceptance_rate: float,
        now: datetime,
        care_need: float = 0.0,
        care_receptivity: float = 0.0,
    ) -> PersonalizationContext:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        text = user_text.strip()
        if not text:
            raise ValueError("user_text cannot be blank")
        self.memory_store.initialize(now=now)
        memories = self.memory_store.retrieve_active()
        health = self.health_store.list_recent(now=now, days=7)
        self.last_health_record_count = len(health)

        walking_preference = 0.5
        walking_memories = [
            row
            for row in memories
            if row["type"] in {"preference", "routine"}
            and row["sensitive"] == "none"
            and _WALKING.search(row["content"])
        ]
        confirmed_walking_memories = [
            row for row in walking_memories if content_confidence(row) != "low"
        ]
        if any(
            _WALKING_NEGATIVE.search(row["content"])
            for row in confirmed_walking_memories
        ):
            walking_preference = 0.0
        elif confirmed_walking_memories:
            walking_preference = 1.0
        disliked: set[str] = set()
        if any(
            _MUSIC_NEGATIVE.search(row["content"])
            for row in memories
            if row["type"] in {"preference", "routine"} and row["sensitive"] == "none"
            and _MUSIC.search(row["content"]) and content_confidence(row) != "low"
        ):
            disliked.add("music_suggestion")
        self.last_disliked_activities = frozenset(disliked)

        recent_health_flag = float(
            any(
                item.category in _PHYSICAL_HEALTH_CATEGORIES
                and item.state in {"present", "uncertain"}
                for item in health
            )
        )
        recent_activity = 0.5
        if _NO_RECENT_ACTIVITY.search(text):
            recent_activity = 0.0
        elif _RECENT_ACTIVITY.search(text):
            recent_activity = 1.0
        else:
            recent_cutoff = now - timedelta(days=7)
            activity_memories = [
                row
                for row in confirmed_walking_memories
                if row["type"] == "routine"
            ]
            for row in activity_memories:
                try:
                    updated_at = datetime.fromisoformat(
                        str(row["updated_at"]).replace("Z", "+00:00")
                    )
                except (TypeError, ValueError):
                    continue
                if updated_at.tzinfo is not None and updated_at >= recent_cutoff:
                    recent_activity = 1.0
                    break

        return PersonalizationContext(
            time_of_day=encode_time_of_day(now.hour),
            fatigue=infer_fatigue(text),
            recent_health_flag=recent_health_flag,
            walking_preference=walking_preference,
            recent_activity=recent_activity,
            previous_acceptance_rate=previous_acceptance_rate,
            care_need=care_need,
            care_receptivity=care_receptivity,
        )


# After a walk or music suggestion has appeared in a reply, neither is offered again for 30 minutes
# (2026-10-26, chat_health_tip c0b: with no feedback the arms tie, max() keeps the first candidate, and
# 「要不要出去走走」 followed 15 of 24 ordinary chat sentences). A guardrail outside LinUCB like the one
# above: the six features and the simulation, which calls eligible_actions directly, are unchanged.
ACTIVITY_ACTIONS: tuple[StrategyAction, ...] = ("walk_suggestion", "music_suggestion")
ACTIVITY_COOLDOWN = timedelta(minutes=30)


# The current sentence says the weather is cold, wet, hot or the air is bad: going out is not offered
# (2026-10-27 smoke test: 「今天好冷喔。」→「你要不要出門走走，呼吸點新鮮空氣？」). Negated phrases (「沒下雨」
# 「不會很冷」) are removed first so they do not count. Same kind of guardrail as above; the simulation is unchanged.
_NOT_BAD_WEATHER = re.compile(r"(?:沒有|沒|不會|不)(?:那麼|太|很)?(?:冷|熱|下雨)|雨停了?")
_BAD_WEATHER = re.compile(
    r"(?:好|很|超|太|有夠|真)冷(?![靜淡漠門笑])|冷死|寒流|冷氣團|下雪"
    r"|下雨|下大雨|大雨|雨很大|雨好大|雨還在下|一直下雨|下個不停|壞天氣|颱風|打雷|風很大|風好大"
    r"|(?:好|很|超|太|有夠|真)熱(?![鬧情心門愛烈])|熱死|太陽(?:好|很|超)大|大太陽"
    r"|空氣(?:很|好|不太)?(?:不好|差)|空汙|空污|霧霾|PM ?2\.?5"
)


def requested_activity(user_text: str) -> StrategyAction | None:
    """The activity this sentence asks for, if it plainly asks for one (not negated, not 「要不要」)."""
    for action, pattern in _REQUESTED_ACTIVITY:
        for match in pattern.finditer(user_text):
            if not _REQUEST_NEGATED.search(user_text[max(0, match.start() - 1):match.start()]):
                return action  # type: ignore[return-value]
    return None


def mentions_bad_weather(user_text: str) -> bool:
    return bool(_BAD_WEATHER.search(_NOT_BAD_WEATHER.sub("", user_text)))


def without_outdoor_activity(
    actions: tuple[StrategyAction, ...], *, bad_weather: bool,
) -> tuple[StrategyAction, ...]:
    if not bad_weather:
        return actions
    return tuple(action for action in actions if action != "walk_suggestion") or ("conversation",)


def without_recent_activity(
    actions: tuple[StrategyAction, ...], *, activity_recently_delivered: bool,
) -> tuple[StrategyAction, ...]:
    if not activity_recently_delivered:
        return actions
    return tuple(action for action in actions if action not in ACTIVITY_ACTIONS) or ("conversation",)


def exclusion_reason(
    context: PersonalizationContext, action: StrategyAction, *, current_concern: bool = False,
    care_triggered: bool = False,
) -> str:
    """Why eligible_actions left this action out (the same branches, for the decision trace)."""
    if current_concern:
        return "current_concern"
    if care_triggered:
        return "care_question_this_turn"
    if context.fatigue >= 0.75:
        return "tired_rest_first"
    if context.recent_health_flag >= 0.75:
        return "recent_health_flag"
    if action == "walk_suggestion":
        return "no_walking_preference"
    if action == "rest_suggestion":
        return "not_late_evening"
    return "not_eligible"


def eligible_actions(
    context: PersonalizationContext, *, current_concern: bool = False, care_triggered: bool = False,
) -> tuple[StrategyAction, ...]:
    """Hard guardrails define candidates; LinUCB only ranks within this set.

    A turn that raises a care question (app/care) keeps to conversation (or rest when tired): a walk or music
    suggestion on top of 「最近睡得怎麼樣？」 would be two asks at once. The rule, not LinUCB, decides that.
    """
    if current_concern or care_triggered:
        return ("conversation", "rest_suggestion") if context.fatigue >= 0.75 else ("conversation",)
    if context.fatigue >= 0.75:
        return ("rest_suggestion", "conversation", "music_suggestion")
    if context.recent_health_flag >= 0.75:
        return ("conversation", "rest_suggestion", "music_suggestion")

    actions: list[StrategyAction] = ["conversation", "music_suggestion"]
    if context.walking_preference >= 0.5:
        actions.insert(0, "walk_suggestion")
    if context.time_of_day >= 1.0:
        actions.append("rest_suggestion")
    return tuple(actions)
