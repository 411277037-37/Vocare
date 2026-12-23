"""Memory-driven adaptive care: which remembered concern, if any, is worth one gentle question this turn.

Flow inside a chat turn (the executor calls these in order):

    observe()   the person's answer to the last care question, or what they now say about an open concern,
                updates that memory's follow-up state (改善 → resolved, 不想談 → dismissed, 沒回答 → unchanged).
    evaluate()  valid memories → care candidates → CareScore → cooldown and preference rules → at most one.
    mark_delivered()  only when the checked reply really asked about it.

It never runs outside a conversation the person started (no background notification), never on safety, question,
request, current-concern or loneliness turns (their own handling comes first), and writes nothing while memory
saving is paused. Health memories are only a reason to ask how the person is, never a diagnosis.
The trace (`CareDecision.trace()`) holds ids, kinds, scores and reason codes only: no memory text.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from app.memory.temporal import (
    CONTEXTUAL_HEALTH_DAYS,
    PHASE_LABELS,
    TAIPEI,
    event_phase,
    event_reference_time,
    is_health_related,
    memory_layer,
    mentioned_at,
)

from .config import DEFAULT_CARE_CONFIG, CareConfig
from .rules import (
    HEALTH_APPOINTMENT,
    NOT_BETTER,
    PERSON,
    TOPIC_WORDS,
    CareKind,
    classify_answer,
    context_suitability,
    event_keywords,
    mentions_topic,
    open_concern,
    reports_improvement,
    topic_of,
    unnamed_health_concern,
)
from .storage import (
    CarePreferences,
    CareState,
    load_states,
    parse_time,
    read_preferences,
    save_state,
    utc_iso,
    write_preferences,
)

logger = logging.getLogger(__name__)

HEALTH_KINDS = frozenset({"sleep_issue", "health_state", "emotional_distress", "companionship"})
EVENT_KINDS = frozenset({"upcoming_event", "event_outcome", "important_person"})
_BASE_IMPORTANCE = {"sleep_issue": 0.8, "health_state": 0.8, "emotional_distress": 0.8, "companionship": 0.7,
                    "event_outcome": 0.7, "upcoming_event": 0.6, "important_person": 0.5}
_FIRST_FOLLOWUP_NEED = {"sleep_issue": 1.0, "health_state": 1.0, "emotional_distress": 1.0, "companionship": 0.8,
                        "event_outcome": 1.0, "upcoming_event": 0.6, "important_person": 0.3}
_CONFIDENCE = {"high": 1.0, "medium": 0.7, "low": 0.4}
_UNCERTAIN = re.compile(r"好像|可能|似乎|不確定|大概")
_CONDITIONAL = re.compile(r"時候|時(?![間常刻])|每當|每次|一.{0,6}就|容易|如果|要是|換季|天氣變")
# 「最近很煩躁，容易生氣」「最近睡眠很淺，一點聲音就醒」 say how it is now; 「天氣變冷時關節容易痛」 does not (U-C1).
_CURRENT = re.compile(r"最近|近來|這陣子|這幾天|這兩天|這[一幾兩]?個?(?:週|周|禮拜|星期|月)|前幾天|昨[天晚]|今[天早]|一直")
_WEEKDAYS = "一二三四五六日"

# 2026-11-30 demo: with 「這一輪可以用，也可以不用」 the reply to 「你好」 asked 「今天過得怎麼樣？」 instead. Whether to ask
# is decided before this point (CareScore, cooldowns, the moment), so the instruction says to ask.
CARE_INSTRUCTION = """記憶關懷（系統已判斷這一輪適合關心這件事）：
{hint}
請這樣回：先用一句話回應使用者這句話，再用一句自然、溫和的問句關心上面這件事；這個問句就是這一輪唯一的問題，
取代你原本想問的其他問題。這不是為了展示記憶，是延續之前的關心。
示範：使用者：你好。 → 你好呀！你前幾天說晚上睡不好，這兩天有睡得比較好嗎？
可以說「你之前提到…」，不要說「根據紀錄」「系統記得」。只關心近況，不要診斷、不要給醫療建議，
也不要假設已經好了或已經完成。""".strip()


@dataclass(slots=True)
class CareCandidate:
    memory_id: int
    kind: CareKind
    topic: str
    layer: str
    phase: str | None
    similarity: float | None
    components: dict[str, float] = field(default_factory=dict)
    score: float = 0.0
    eligible: bool = True
    reason: str = "eligible"
    state: CareState | None = None
    memory: dict[str, Any] = field(default_factory=dict, repr=False)
    health_signal: str | None = None   # Apple 健康 / 生活回報 supported the relevance of a sleep concern

    def trace(self) -> dict[str, Any]:
        state = self.state
        return {
            "health_signal": self.health_signal,
            "memory_id": self.memory_id, "kind": self.kind, "layer": self.layer, "phase": self.phase,
            "similarity": None if self.similarity is None else round(self.similarity, 4),
            "score": round(self.score, 4), "components": {k: round(v, 4) for k, v in self.components.items()},
            "eligible": self.eligible, "reason": self.reason,
            "followup_status": state.followup_status if state else "pending",
            "followup_count": state.followup_count if state else 0,
            "next_followup_at": state.next_followup_at if state else None,
        }


@dataclass(slots=True)
class CareDecision:
    triggered: bool
    reason: str
    candidate: CareCandidate | None = None
    candidates: tuple[CareCandidate, ...] = ()
    hint: str | None = None
    care_need: float = 0.0
    receptivity: float = 0.5
    preferences: CarePreferences | None = None
    feedback: dict[str, Any] | None = None
    cooldown: dict[str, Any] = field(default_factory=dict)
    suitability: float | None = None
    delivered: bool | None = None
    fallback_question: bool = False   # the fixed care question replaced the reply's closing question
    # Set when the delivery was counted: the state before it and the time written, so a playback interrupted
    # before the question was heard can be taken back exactly (revert_delivery).
    previous_state: dict[str, Any] | None = field(default=None, repr=False)
    counted_at: str | None = None

    @property
    def instruction(self) -> str | None:
        return None if self.hint is None else CARE_INSTRUCTION.format(hint=self.hint)

    def trace(self) -> dict[str, Any]:
        ranked = sorted(self.candidates, key=lambda item: -item.score)
        return {
            "candidates": [item.trace() for item in ranked],
            "decision": {
                "triggered": self.triggered, "reason": self.reason,
                "memory_id": self.candidate.memory_id if self.candidate else None,
                "kind": self.candidate.kind if self.candidate else None,
                "score": round(self.candidate.score, 4) if self.candidate else None,
                "context_suitability": self.suitability,
                "delivered": self.delivered,
                "fallback_question": self.fallback_question,
            },
            "cooldown": self.cooldown,
            "preferences": self.preferences.to_dict() if self.preferences else None,
            "feedback": self.feedback,
            "features": {"care_need": round(self.care_need, 4), "care_receptivity": round(self.receptivity, 4)},
        }


def _local_days(earlier: datetime, later: datetime) -> int:
    return (later.astimezone(TAIPEI).date() - earlier.astimezone(TAIPEI).date()).days


def relative_day(moment: datetime, now: datetime) -> str:
    days = _local_days(moment, now)
    if days <= 0:
        return "今天"
    if days == 1:
        return "昨天"
    if days == 2:
        return "前天"
    if days < 7:
        return f"{days} 天前"
    if days < 14:
        return "上週"
    local = moment.astimezone(TAIPEI)
    return f"{local.month} 月 {local.day} 日"


def _date_label(moment: datetime) -> str:
    local = moment.astimezone(TAIPEI)
    text = f"{local.month} 月 {local.day} 日（星期{_WEEKDAYS[local.weekday()]}）"
    if local.hour or local.minute:
        text += f" {local.hour}:{local.minute:02d}"
    return text


# 「明天」 in a memory counts from the day it was said. Read days later in a care question it is simply wrong
# (「你前幾天說過明天早上八點要…」, N-3), so an event's day word is replaced by where that day is from now.
_DAY_WORD = re.compile(
    r"大?[後前]天|明[天早晚]|今[天早晚]|昨[天晚]|(?:這個?|下個?|上個?|本)?(?:週|周|禮拜|星期)(?:[一二三四五六日天]|末)")
_PART_OF_DAY = {"早": "早上", "晚": "晚上"}


def _day_from(now: datetime, moment: datetime) -> str:
    days = _local_days(now, moment)
    near = {-2: "前天", -1: "昨天", 0: "今天", 1: "明天", 2: "後天"}.get(days)
    if near:
        return near
    local = moment.astimezone(TAIPEI)
    return f"{local.month} 月 {local.day} 日"


def event_summary(memory: dict[str, Any], now: datetime) -> str:
    """The event as it stands today: 「明天下午兩點要去回診」 said three days ago is 「前天下午兩點要去回診」 now."""
    summary = _summary(str(memory.get("content", "")))
    reference = event_reference_time(memory)
    words = _DAY_WORD.findall(summary)
    if reference is None or len(words) != 1:
        return summary  # no known day, or several days in one sentence: leave the person's words
    word = words[0]
    part = _PART_OF_DAY.get(word[-1], "") if word[0] in "明今昨" else ""
    return summary.replace(word, _day_from(now, reference) + part, 1)


def _summary(content: str) -> str:
    return re.sub(r"^使用者(?:的)?\s*", "", content.strip()).replace("使用者", "他")


def care_kind_of(memory: dict[str, Any], *, now: datetime, config: CareConfig = DEFAULT_CARE_CONFIG
                 ) -> tuple[CareKind | None, str, str, str | None]:
    """(kind, topic, layer, event phase) of a valid memory, or kind None when it carries no care need."""
    layer = memory_layer(memory)
    content = str(memory.get("content", ""))
    kind = memory.get("type")
    if kind == "life_story" or memory.get("sensitive") == "financial":
        return None, "", layer, None
    if kind == "event":
        phase = event_phase(memory, now=now)
        reference = event_reference_time(memory)
        if reference is None:
            return None, "", layer, phase
        if phase in {"upcoming", "today"} and reference - now <= config.upcoming_window:
            return "upcoming_event", "", layer, phase
        if phase == "past_unconfirmed" and now - reference <= config.outcome_window:
            return "event_outcome", "", layer, phase
        return None, "", layer, phase
    concern = open_concern(content)
    if layer == "working" or not concern:
        return None, "", layer, None
    topic = topic_of(concern)
    # A current state is a reported fact (or goal), not a preference, a routine or a conditional pattern:
    # 「心情不好的時候希望有人陪說話」「天氣變冷時關節容易痛」 are not something to ask 「好一點了嗎」 about
    # (found on the demo account's 176 memories, 2026-11-30).
    if topic and (kind not in {"fact", "goal"} or (_CONDITIONAL.search(content) and not _CURRENT.search(content))):
        topic = None
    if topic in {"mood", "lonely"} and layer != "core":
        return ("companionship" if topic == "lonely" else "emotional_distress"), topic, layer, None
    if topic and memory.get("sensitive") == "health" and is_health_related(memory) and layer == "contextual":
        return ("sleep_issue" if topic == "sleep" else "health_state"), topic, layer, None
    if (topic is None and kind == "fact" and layer == "contextual" and memory.get("sensitive") == "health"
            and (_CURRENT.search(content) or NOT_BETTER.search(content)) and unnamed_health_concern(content)):
        return "health_state", "other_symptom", layer, None
    if kind == "relationship" and PERSON.search(content):
        return "important_person", "", layer, None
    return None, topic or "", layer, None


class MemoryCareService:
    """Reads and writes through the memory store's own transaction (SQLite or the PostgreSQL adapter)."""

    def __init__(self, store: Any, *, config: CareConfig = DEFAULT_CARE_CONFIG,
                 now_provider: Callable[[], datetime] | None = None) -> None:
        self.store = store
        self.config = config
        self.now_provider = now_provider or (lambda: datetime.now().astimezone())

    # -- preferences -------------------------------------------------------------------------------------------
    def preferences(self) -> CarePreferences:
        with self.store.transaction() as connection:
            return read_preferences(connection)

    def set_preferences(self, *, health: bool | None = None, events: bool | None = None,
                        frequency: str | None = None) -> CarePreferences:
        with self.store.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            return write_preferences(connection, health=health, events=events, frequency=frequency)

    def set_memory_care(self, memory_id: int, *, dismissed: bool, now: datetime | None = None) -> CareState:
        """「不要再關心這件事」 (dismissed=True) or resume it; an explicit choice in the memory page."""
        if type(memory_id) is not int or memory_id < 1 or type(dismissed) is not bool:
            raise ValueError("記憶識別或關懷設定不正確。")
        moment = now or datetime.now().astimezone()
        with self.store.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute("SELECT * FROM memories WHERE id=?", (memory_id,)).fetchone()
            if row is None:
                raise KeyError("找不到這筆記憶。")
            kind, topic, _, _ = care_kind_of(dict(row), now=moment, config=self.config)
            state = load_states(connection).get(memory_id) or CareState(memory_id, kind or "none", topic)
            state.followup_status = "dismissed" if dismissed else "pending"
            state.user_feedback = "declined" if dismissed else None
            state.next_followup_at = None
            save_state(connection, state, now=moment)
            return state

    def revert_delivery(self, decision: CareDecision) -> bool:
        """The reply was interrupted before the care question was heard (voice barge-in): take the count back.

        Only if nothing happened since: the state still carries this delivery's time and no answer. Then the memory
        is as it was before, so the question may come again later and nothing is attributed to an unheard question."""
        candidate = decision.candidate
        if candidate is None or decision.counted_at is None:
            return False
        with self.store.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            state = load_states(connection).get(candidate.memory_id)
            if (state is None or state.followup_status != "followed_up" or state.last_followup_at != decision.counted_at
                    or state.user_feedback is not None):
                return False
            if decision.previous_state is None:
                connection.execute("DELETE FROM memory_care_state WHERE memory_id=?", (candidate.memory_id,))
            else:
                previous = CareState(**decision.previous_state)
                save_state(connection, previous, now=datetime.now().astimezone())
        decision.delivered = False
        return True

    def states(self) -> dict[int, CareState]:
        with self.store.transaction() as connection:
            return load_states(connection)

    # -- the turn ----------------------------------------------------------------------------------------------
    def _active_rows(self, connection: Any, now: datetime) -> tuple[list[dict[str, Any]], dict[int, int | None]]:
        rows = [dict(row) for row in connection.execute(
            "SELECT * FROM memories WHERE status='active' AND (expires_at IS NULL OR expires_at > ?) "
            "AND sensitive <> 'financial' ORDER BY id", (utc_iso(now),)).fetchall()]
        chain = {int(row["id"]): row["supersedes"] for row in connection.execute(
            "SELECT id, supersedes FROM memories").fetchall()}
        return rows, chain

    @staticmethod
    def _state_for(memory: dict[str, Any], states: dict[int, CareState], chain: dict[int, int | None]
                   ) -> CareState | None:
        """A memory's own state, or the state of the memory it updated (a background update keeps the history)."""
        memory_id = int(memory["id"])
        if memory_id in states:
            return states[memory_id]
        seen, current = {memory_id}, chain.get(memory_id)
        while current is not None and current not in seen:
            if current in states:
                inherited = replace(states[current], memory_id=memory_id)
                said = mentioned_at(memory)
                resolved = parse_time(inherited.resolved_at)
                if inherited.followup_status == "resolved" and said and resolved and said > resolved:
                    return None  # said again after it was resolved: a new report, asked afresh
                return inherited
            seen.add(current)
            current = chain.get(current)
        return None

    def observe(self, user_text: str, *, now: datetime) -> dict[str, Any] | None:
        """Apply what this sentence says about care already asked or concerns already known."""
        text = user_text.strip()
        if not text:
            return None
        with self.store.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if not self.store.memory_enabled(connection=connection):
                return None  # paused: nothing derived from what the person says is written
            config = self.config.for_frequency(read_preferences(connection).frequency)
            states = load_states(connection)
            rows, chain = self._active_rows(connection, now)
            changes: list[dict[str, Any]] = []

            # 1. The answer to the most recent care question, if it was asked within the response window.
            asked = [state for state in states.values() if state.followup_status == "followed_up"
                     and (at := parse_time(state.last_followup_at)) is not None
                     and timedelta(0) <= now - at <= config.response_window]
            answered_id = None
            if asked:
                state = max(asked, key=lambda item: item.last_followup_at or "")
                answer = classify_answer(text, kind=state.care_kind)  # type: ignore[arg-type]
                self._apply_answer(state, answer, now=now, config=config)
                save_state(connection, state, now=now)
                answered_id = state.memory_id
                changes.append({"memory_id": state.memory_id, "feedback": answer, "status": state.followup_status,
                                "source": "answer"})

            # 2. Unprompted: 「我最近睡得很好了」 closes an open concern; 「昨晚又沒睡好」 confirms it is current.
            for memory in rows:
                memory_id = int(memory["id"])
                if memory_id == answered_id:
                    continue
                kind, topic, _, _ = care_kind_of(memory, now=now, config=config)
                if kind not in HEALTH_KINDS or not topic:
                    continue
                state = self._state_for(memory, states, chain) or CareState(memory_id, kind, topic)
                if state.followup_status in {"resolved", "dismissed"}:
                    continue
                if reports_improvement(text, topic, str(memory.get("content", ""))):
                    self._apply_answer(state, "improved", now=now, config=config)
                    feedback = "improved"
                elif mentions_topic(text, topic):
                    state.last_confirmed_at = utc_iso(now)
                    state.user_feedback = "mentioned_again"
                    later = now + config.mentioned_cooldown
                    current_next = parse_time(state.next_followup_at)
                    state.next_followup_at = utc_iso(max(later, current_next) if current_next else later)
                    feedback = "mentioned_again"
                else:
                    continue
                state.memory_id, state.care_kind, state.topic = memory_id, kind, topic
                save_state(connection, state, now=now)
                changes.append({"memory_id": memory_id, "feedback": feedback, "status": state.followup_status,
                                "source": "statement"})
        return {"updates": changes} if changes else None

    def _apply_answer(self, state: CareState, answer: str, *, now: datetime, config: CareConfig) -> None:
        state.user_feedback = answer
        if answer in {"improved", "event_done", "event_not_done"}:
            state.followup_status, state.resolved_at, state.next_followup_at = "resolved", utc_iso(now), None
            state.last_confirmed_at = utc_iso(now)
        elif answer == "not_improved":
            state.followup_status = "pending"
            state.last_confirmed_at = utc_iso(now)
            state.next_followup_at = utc_iso(now + config.not_improved_cooldown)
        elif answer == "declined":
            state.followup_status, state.next_followup_at = "dismissed", None
        elif answer == "deferred":
            state.followup_status = "deferred"
            state.next_followup_at = utc_iso(now + config.deferred_cooldown)
        # no_answer: still followed_up; next_followup_at was set when it was asked. Not a negative signal.

    def evaluate(
        self, user_text: str, *, now: datetime, route: str | None, blocked_reason: str | None = None,
        semantic_scores: dict[int, float] | None = None, opening: bool = False, wellbeing: Any = None,
    ) -> CareDecision:
        """The care candidates of this turn and whether one is raised. `blocked_reason` comes from the executor:
        a safety, question, concern, loneliness, photo or tool turn is never one to start a care question."""
        try:
            return self._evaluate(user_text, now=now, route=route, blocked_reason=blocked_reason,
                                  semantic_scores=semantic_scores or {}, opening=opening, wellbeing=wellbeing)
        except Exception as exc:  # care only ever adds to a reply; the turn goes on without it
            logger.warning("Memory care evaluation failed (%s)", type(exc).__name__)
            return CareDecision(False, "care_unavailable")

    def _evaluate(self, user_text: str, *, now: datetime, route: str | None, blocked_reason: str | None,
                  semantic_scores: dict[int, float], opening: bool, wellbeing: Any = None) -> CareDecision:
        with self.store.transaction() as connection:
            if not self.store.memory_enabled(connection=connection):
                return CareDecision(False, "memory_paused")
            preferences = read_preferences(connection)
            states = load_states(connection)
            rows, chain = self._active_rows(connection, now)
        config = self.config.for_frequency(preferences.frequency)

        answered = sum(1 for state in states.values()
                       if state.user_feedback in {"improved", "not_improved", "event_done", "event_not_done", "deferred"})
        declined = sum(1 for state in states.values() if state.user_feedback == "declined")
        receptivity = (answered + 1) / (answered + declined + 2)

        asked_times = [at for state in states.values() if (at := parse_time(state.last_followup_at)) is not None]
        last_asked = max(asked_times, default=None)
        asked_today = sum(1 for at in asked_times if _local_days(at, now) == 0)
        cooldown = {
            "last_care_at": utc_iso(last_asked) if last_asked else None,
            "asked_today": asked_today, "max_per_day": config.max_per_day,
            "global_cooldown_minutes": int(config.global_cooldown.total_seconds() // 60),
        }
        resolved_topics: dict[str, datetime] = {}
        dismissed_topics: set[str] = set()
        for state in states.values():
            if state.topic and state.followup_status == "resolved" and (at := parse_time(state.resolved_at)):
                resolved_topics[state.topic] = max(at, resolved_topics.get(state.topic, at))
            if state.topic and state.followup_status == "dismissed":
                dismissed_topics.add(state.topic)

        candidates: list[CareCandidate] = []
        for memory in rows:
            kind, topic, layer, phase = care_kind_of(memory, now=now, config=config)
            if kind is None:
                continue
            memory_id = int(memory["id"])
            similarity = semantic_scores.get(memory_id)
            state = self._state_for(memory, states, chain)
            if state is not None and state.care_kind == "upcoming_event" and kind == "event_outcome" \
                    and state.followup_status != "dismissed":
                state = None  # 「準備得怎麼樣」 was before it; 「後來怎麼樣」 is a new question once it has passed
            candidate = CareCandidate(memory_id, kind, topic, layer, phase, similarity, memory=memory, state=state)
            self._score(candidate, user_text, now=now, config=config, preferences=preferences, opening=opening,
                        wellbeing=wellbeing)
            candidate.reason = self._exclusion(candidate, now=now, config=config, preferences=preferences,
                                               resolved_topics=resolved_topics, dismissed_topics=dismissed_topics)
            candidate.eligible = candidate.reason == "eligible"
            candidates.append(candidate)

        eligible = [item for item in candidates if item.eligible]
        care_need = max((item.score for item in eligible), default=0.0)
        decision = CareDecision(False, "no_candidate", candidates=tuple(candidates), care_need=care_need,
                                receptivity=receptivity, preferences=preferences, cooldown=cooldown)
        if route != "chat":
            decision.reason = "not_chat_route"  # safety, health questions, reminders: the explicit need first
            return decision
        if blocked_reason:
            decision.reason = blocked_reason
            return decision
        if not eligible:
            decision.reason = "no_eligible_candidate" if candidates else "no_candidate"
            return decision
        if last_asked is not None and now - last_asked < config.global_cooldown:
            decision.reason = "global_cooldown"
            return decision
        if asked_today >= config.max_per_day:
            decision.reason = "daily_limit"
            return decision
        # Only a concern this moment suits can be raised (one near what the person is saying, or any on a greeting);
        # the highest CareScore among those.
        suitable = [item for item in eligible
                    if item.components.get("context_suitability", 0.0) >= config.min_context_suitability]
        if not suitable:
            decision.suitability = max(item.components.get("context_suitability", 0.0) for item in eligible)
            decision.reason = "context_not_suitable"
            return decision
        best = max(suitable, key=lambda item: item.score)
        decision.suitability = best.components.get("context_suitability")
        if best.score < config.threshold:
            decision.reason = "below_threshold"
            return decision
        decision.triggered, decision.reason, decision.candidate = True, "score_above_threshold", best
        decision.hint = self._hint(best, now=now)
        return decision

    def _score(self, candidate: CareCandidate, user_text: str, *, now: datetime, config: CareConfig,
               preferences: CarePreferences, opening: bool, wellbeing: Any = None) -> None:
        memory, state, kind = candidate.memory, candidate.state, candidate.kind
        content = str(memory.get("content", ""))
        said = mentioned_at(memory) or now
        confirmed = parse_time(state.last_confirmed_at) if state else None
        latest = max(said, confirmed) if confirmed else said

        # Relevance: E5 similarity rescaled (see CareConfig.semantic_floor), or the same topic / person named now.
        semantic = 0.0 if candidate.similarity is None else min(
            1.0, max(0.0, (candidate.similarity - config.semantic_floor) / config.semantic_span))
        lexical = 0.0
        if candidate.topic and mentions_topic(user_text, candidate.topic):
            lexical = 1.0
        elif kind in EVENT_KINDS:
            people = set(PERSON.findall(content))
            if people & set(PERSON.findall(user_text)):
                lexical = 0.8
            elif any(word in user_text for word in event_keywords(content)):
                lexical = 0.6
        relevance = max(semantic, lexical)
        # Auxiliary only (Phase 5.2): recent sleep data that is short against the person's own nights makes a sleep
        # concern they mentioned a little more relevant. It never creates a concern, never names a condition, and the
        # cooldowns and the moment still decide.
        quality = getattr(wellbeing, "quality", None) or {}
        if (kind == "sleep_issue" and quality.get("sleep") in {"apple_health", "self_report"}
                and getattr(wellbeing, "sleep_shortfall", 0.0) >= config.health_signal_min_shortfall):
            relevance = max(relevance, config.health_signal_relevance)
            candidate.health_signal = quality["sleep"]

        total = memory.get("total_score")
        strength = float(total) / 6 if isinstance(total, (int, float)) else 0.5
        importance = 0.7 * _BASE_IMPORTANCE[kind] + 0.3 * strength
        if kind in {"upcoming_event", "event_outcome"} and HEALTH_APPOINTMENT.search(content):
            importance = min(1.0, importance + 0.1)

        if kind in {"upcoming_event", "event_outcome"}:
            reference = event_reference_time(memory) or now
            if kind == "upcoming_event":
                hours = (reference - now).total_seconds() / 3600
                urgency = 0.9 if candidate.phase == "today" else (1.0 if hours <= 24 else 0.7 if hours <= 72 else 0.2)
            else:
                days = (now - reference).total_seconds() / 86400
                urgency = 1.0 if days <= 1 else 0.8 if days <= 3 else 0.5
        elif kind == "important_person":
            urgency = 0.2
        else:
            days = _local_days(latest, now)
            urgency = 0.1 if days <= 0 else 1.0 if days <= 7 else 0.6 if days <= 14 else 0.3

        if state is None or state.followup_count == 0:
            followup_need = _FIRST_FOLLOWUP_NEED[kind]
        elif state.user_feedback == "not_improved":
            followup_need = 0.8
        else:
            followup_need = 0.5

        confidence = _CONFIDENCE.get(str(memory.get("content_confidence") or memory.get("confidence") or "medium"), 0.7)
        if kind in HEALTH_KINDS and _UNCERTAIN.search(content):
            confidence = min(confidence, 0.6)
        recency = 0.5 ** (max(0.0, (now - latest).total_seconds() / 86400) / config.recency_half_life_days)
        preference = 0.5 if preferences.frequency == "low" else 1.0
        suitability = context_suitability(user_text, opening=opening, relevance=relevance)
        repetition = min(1.0, (state.followup_count if state else 0) / config.max_followups)

        weights = config.weights
        components = {
            "relevance": relevance, "importance": importance, "temporal_urgency": urgency,
            "followup_need": followup_need, "confidence": confidence, "recency": recency,
            "user_preference": preference, "context_suitability": suitability, "repetition_penalty": repetition,
        }
        score = sum(getattr(weights, name) * value for name, value in components.items() if name != "repetition_penalty")
        score -= weights.repetition_penalty * repetition
        candidate.components, candidate.score = components, min(1.0, max(0.0, score))

    def _exclusion(self, candidate: CareCandidate, *, now: datetime, config: CareConfig,
                   preferences: CarePreferences, resolved_topics: dict[str, datetime], dismissed_topics: set[str]) -> str:
        state, kind = candidate.state, candidate.kind
        if kind in HEALTH_KINDS and not preferences.health:
            return "preference_health_off"
        if kind in EVENT_KINDS and not preferences.events:
            return "preference_events_off"
        if state is not None:
            if state.followup_status == "dismissed":
                return "user_declined"
            if state.followup_status == "resolved":
                return "resolved"
            next_at = parse_time(state.next_followup_at)
            if next_at is not None and next_at > now:
                return "cooldown"
            if state.followup_count >= config.max_followups:
                return "max_followups"
        if candidate.topic in dismissed_topics:
            return "user_declined_topic"
        said = mentioned_at(candidate.memory)
        resolved_at = resolved_topics.get(candidate.topic) if candidate.topic else None
        if resolved_at is not None and said is not None and said <= resolved_at:
            # An older report (often a background extraction that finished late) cannot reopen what the person
            # has since said is better.
            return "resolved_by_later_feedback"
        if kind in HEALTH_KINDS and said is not None:
            confirmed = parse_time(state.last_confirmed_at) if state else None
            if now - max(said, confirmed or said) > timedelta(days=CONTEXTUAL_HEALTH_DAYS):
                # How someone was two weeks ago. A memory in words the lifetime rule does not know lasts 30 days.
                return "too_old"
        if kind in HEALTH_KINDS and said is not None and _local_days(said, now) <= 0:
            return "mentioned_today"  # said today: the conversation already carries it
        return "eligible"

    def _hint(self, candidate: CareCandidate, *, now: datetime) -> str:
        memory = candidate.memory
        summary = event_summary(memory, now) if candidate.kind in {"upcoming_event", "event_outcome"} else _summary(
            str(memory.get("content", "")))
        said = mentioned_at(memory) or now
        when = relative_day(said, now)
        if candidate.kind in {"upcoming_event", "event_outcome"}:
            reference = event_reference_time(memory)
            date = f"，日期是 {_date_label(reference)}" if reference is not None else ""
            label = PHASE_LABELS.get(candidate.phase or "undated", "")
            if candidate.kind == "upcoming_event":
                return f"他{when}提到：「{summary}」（{label}{date}）。可以自然地問他準備得怎麼樣。"
            return (f"他{when}提到：「{summary}」（{label}{date}）。可以問他後來怎麼樣；"
                    "不要假設已經去了或已經完成。")
        prompts = {
            "sleep_issue": "可以問他最近睡得怎麼樣。",
            "health_state": "可以問他現在身體有沒有好一點。",
            "emotional_distress": "可以溫和地問他這幾天心情如何。",
            "companionship": "可以關心他最近有沒有和家人或朋友聊聊。",
            "important_person": "可以順著話題問候這位家人或朋友近況。",
        }
        return f"他{when}提到：「{summary}」。{prompts[candidate.kind]}"

    def mark_delivered(self, decision: CareDecision, reply_text: str, *, now: datetime) -> bool:
        """Count the follow-up only if the shown reply actually asked about it."""
        candidate = decision.candidate
        if not decision.triggered or candidate is None:
            return False
        decision.delivered = asks_about(candidate, reply_text)
        if not decision.delivered:
            return False
        try:
            with self.store.transaction() as connection:
                connection.execute("BEGIN IMMEDIATE")
                if not self.store.memory_enabled(connection=connection):
                    return False
                config = self.config.for_frequency(read_preferences(connection).frequency)
                existing = load_states(connection).get(candidate.memory_id)
                decision.previous_state = existing.to_dict() if existing is not None else None
                state = existing or candidate.state or CareState(candidate.memory_id, candidate.kind, candidate.topic)
                state.memory_id, state.care_kind, state.topic = candidate.memory_id, candidate.kind, candidate.topic
                state.followup_status, state.followup_count = "followed_up", state.followup_count + 1
                state.last_followup_at, state.user_feedback = utc_iso(now), None
                decision.counted_at = state.last_followup_at
                # Unanswered, it is not asked again for a while; an answer sets this anew.
                state.next_followup_at = utc_iso(now + config.no_answer_cooldown)
                save_state(connection, state, now=now)
        except Exception as exc:
            logger.warning("Memory care delivery was not recorded (%s)", type(exc).__name__)
            return False
        return True


_SENTENCES = re.compile(r"[^。！？!?\n]+[。！？!?]*")
_ASKS = re.compile(r"[？?]|嗎|呢")


def asks_about(candidate: CareCandidate, reply_text: str) -> bool:
    """Whether a question in the reply is about this memory (a topic word in the question sentence itself).

    2026-12-01 E2E: 「你最近睡得好，真讓人開心。有什麼讓你放鬆的事嗎？」 mentions sleep but asks something else."""
    content = str(candidate.memory.get("content", ""))
    for sentence in _SENTENCES.findall(reply_text):
        if not _ASKS.search(sentence):
            continue
        if candidate.topic and candidate.topic in TOPIC_WORDS:
            if TOPIC_WORDS[candidate.topic].search(sentence):
                return True
        elif candidate.kind == "important_person":
            if set(PERSON.findall(content)) & set(PERSON.findall(sentence)):
                return True
        elif any(word in sentence for word in event_keywords(content)):
            return True
    return False


def care_question(candidate: CareCandidate, now: datetime) -> str:
    """A fixed, plain care question for when the reply did not ask it (Phase 8.2: the care must actually appear)."""
    memory = candidate.memory
    summary = _summary(str(memory.get("content", "")))
    when = relative_day(mentioned_at(memory) or now, now).replace(" ", "")   # 「你3天前提到…」
    if candidate.kind == "sleep_issue":
        return f"你{when}提到{summary}，這幾天有睡得比較好嗎？"
    if candidate.kind == "health_state":
        if candidate.topic == "other_symptom":  # not always something that gets 「better」
            return f"你{when}提到{summary}，現在身體還好嗎？"
        return f"你{when}提到{summary}，現在有好一點嗎？"
    if candidate.kind == "emotional_distress":
        return f"你{when}提到{summary}，這幾天心情有好一點嗎？"
    if candidate.kind == "companionship":
        return f"你{when}提到{summary}，最近有跟家人或朋友聊聊嗎？"
    if candidate.kind == "upcoming_event":
        return f"你之前提到「{event_summary(memory, now)}」，準備得怎麼樣了？"
    if candidate.kind == "event_outcome":
        return f"你之前提到「{event_summary(memory, now)}」，後來怎麼樣了？"
    person = next(iter(PERSON.findall(str(memory.get("content", "")))), "家人")
    return f"你的{person}最近好嗎？"


def with_care_question(reply_text: str, question: str) -> str:
    """The reply with its closing question replaced by the care question, so there is still one question."""
    sentences = _SENTENCES.findall(reply_text.strip())
    while sentences and _ASKS.search(sentences[-1]):
        sentences.pop()
    kept = "".join(sentences).strip()
    if kept and not re.search(r"[。！？!?]$", kept):
        kept += "。"
    return f"{kept}{question}" if kept else question


def receptivity_feature(decision: CareDecision | None) -> float:
    return 0.5 if decision is None else min(1.0, max(0.0, decision.receptivity))


def care_need_feature(decision: CareDecision | None) -> float:
    if decision is None or math.isnan(decision.care_need):
        return 0.0
    return min(1.0, max(0.0, decision.care_need))
