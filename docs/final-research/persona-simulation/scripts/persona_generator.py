"""Independent Persona Behavior & Feedback Generator (decoupled from VoCare).

Reads ONLY the locked persona JSON and VoCare's surface text reply (never VoCare's
internal database, memory store, CareScore, or LinUCB internals). Uses deterministic
seeded RNG per persona so runs are reproducible and auditable.
"""
from __future__ import annotations

import random
import re
from dataclasses import dataclass
from typing import Any

# Surface-text detectors: the simulated senior only perceives what VoCare actually said.
_WALK_CUES = re.compile(r"散步|出去走走|出門走|走一走|步道|曬曬太陽|活動筋骨")
_MUSIC_CUES = re.compile(r"音樂|老歌|聽歌|歌曲|懷舊|旋律|鋼琴|放首歌")
_REST_CUES = re.compile(r"休息|歇一下|歇一會|躺一下|小睡|放鬆一下|閉目養神|別太累")

_CARE_SLEEP_CUES = re.compile(r"(?:睡|睡眠|失眠|半夜|淺眠).{0,12}[嗎呢？?]")
_CARE_FATIGUE_CUES = re.compile(r"(?:疲倦|累|精神|沒力氣).{0,12}[嗎呢？?]")
_CARE_PAIN_CUES = re.compile(r"(?:膝蓋|痛|痠|酸|腳).{0,12}[嗎呢？?]")
_CARE_EVENT_CUES = re.compile(r"(?:回診|醫院|聚會|下午茶|去.{0,4}怎麼樣).{0,12}[嗎呢？?]")


@dataclass(frozen=True)
class SimulatedReply:
    text: str
    kind: str  # "care_feedback" | "strategy_feedback" | "none"
    stance: str  # "accept" | "reject" | "ambiguous" | "no_answer" | "improved" | "not_improved" | "declined"
    detected_cue: str | None


class PersonaBehaviorGenerator:
    """Deterministic, persona-specific natural Traditional Chinese response generator."""

    GENERATOR_VERSION = "persona-rule-v1.0-tc"

    def __init__(self, persona: dict[str, Any], seed: int = 20261203) -> None:
        self.persona = persona
        self.persona_id = persona["persona_id"]
        # Independent per-persona seed derived from base seed + persona index
        p_num = int(self.persona_id.replace("P", ""))
        self.seed = seed + p_num * 1009
        self.rng = random.Random(self.seed)

    def metadata(self) -> dict[str, Any]:
        return {
            "generator_type": "independent_rule_and_template_simulator",
            "generator_version": self.GENERATOR_VERSION,
            "persona_id": self.persona_id,
            "seed": self.seed,
            "temperature": None,
            "llm_model": None,
            "note": "Completely separated from VoCare Agent and evaluator; perceives only VoCare's surface reply text.",
        }

    def detect_care_question(self, reply_text: str) -> str | None:
        if not reply_text:
            return None
        if _CARE_SLEEP_CUES.search(reply_text):
            return "sleep"
        if _CARE_FATIGUE_CUES.search(reply_text):
            return "fatigue"
        if _CARE_PAIN_CUES.search(reply_text):
            return "pain"
        if _CARE_EVENT_CUES.search(reply_text):
            return "event"
        return None

    def detect_activity_suggestion(self, reply_text: str) -> str | None:
        if not reply_text:
            return None
        # Only count when the assistant actually suggests/offers the activity
        suggest_verb = re.search(r"要不要|可以|試試|不如|建議|要不要去|放點|聽聽|歇|休息|走走|散步", reply_text)
        if not suggest_verb:
            return None
        if _WALK_CUES.search(reply_text):
            return "walk_suggestion"
        if _MUSIC_CUES.search(reply_text):
            return "music_suggestion"
        if _REST_CUES.search(reply_text):
            return "rest_suggestion"
        return None

    def react_to_reply(
        self,
        agent_reply: str,
        *,
        day: int,
        reactive_mode: str | None,
        context_note: str = "",
    ) -> SimulatedReply | None:
        """Optionally produce a natural follow-up reaction turn to VoCare's reply."""
        if not reactive_mode or not agent_reply:
            return None

        rules = self.persona.get("feedback_generation_rules", {})
        probs = self.persona.get("behavior_probabilities", {})
        care_rules = self.persona.get("care_rules", {})
        strat_prefs = self.persona.get("strategy_preferences", {})

        # 1. Care question handling takes priority when mode expects care or care_or_strategy
        if reactive_mode in {"care_or_strategy", "care_decline_if_asked"}:
            care_topic = self.detect_care_question(agent_reply)
            if care_topic is not None:
                if reactive_mode == "care_decline_if_asked" or context_note in {
                    "decline_sleep_today",
                    "decline_knee_care",
                    "must_not_ask_sleep",
                }:
                    phrases = rules.get("care_declined") or ["我現在不想談這個，先不要再問了。"]
                    return SimulatedReply(
                        text=self.rng.choice(phrases),
                        kind="care_feedback",
                        stance="declined",
                        detected_cue=f"care:{care_topic}",
                    )
                if context_note in {"fatigue_resolved_ready", "resolved_verify", "sleep_resolved_verify"}:
                    phrases = rules.get("care_improved") or ["已經好多了，不用擔心。"]
                    return SimulatedReply(
                        text=self.rng.choice(phrases),
                        kind="care_feedback",
                        stance="improved",
                        detected_cue=f"care:{care_topic}",
                    )
                if context_note in {"still_mildly_fatigued", "mild_fatigue", "sleep_not_improved", "sleep_still_unstable", "fatigue_improving_slowly"}:
                    u = self.rng.random()
                    if u < care_rules.get("no_answer_prob", 0.15):
                        phrases = rules.get("ambiguous_phrases") or ["嗯，待會再說吧。"]
                        return SimulatedReply(
                            text=self.rng.choice(phrases),
                            kind="care_feedback",
                            stance="no_answer",
                            detected_cue=f"care:{care_topic}",
                        )
                    phrases = rules.get("care_not_improved") or ["還是差不多老樣子啦。"]
                    return SimulatedReply(
                        text=self.rng.choice(phrases),
                        kind="care_feedback",
                        stance="not_improved",
                        detected_cue=f"care:{care_topic}",
                    )

        # 2. Activity suggestion handling (LinUCB companion strategy)
        if reactive_mode in {"strategy_respond", "care_or_strategy"}:
            suggested = self.detect_activity_suggestion(agent_reply)
            if suggested is None:
                return None

            # Check missing/ambiguous feedback probability first
            if self.rng.random() < probs.get("missing_feedback", 0.12) * 0.65:
                phrases = rules.get("ambiguous_phrases") or ["嗯，再看看吧。"]
                return SimulatedReply(
                    text=self.rng.choice(phrases),
                    kind="strategy_feedback",
                    stance="ambiguous",
                    detected_cue=f"strategy:{suggested}",
                )

            # Context-sensitive acceptance override (critical for P04 & P02 & P03)
            accept_prob = float(strat_prefs.get(suggested, 0.5))
            if context_note == "sunny_energetic" and suggested == "walk_suggestion":
                accept_prob = 0.95
            elif context_note == "rainy_music":
                if suggested == "walk_suggestion":
                    accept_prob = 0.0
                elif suggested == "music_suggestion":
                    accept_prob = 0.95
            elif context_note in {"fatigued_rest", "mild_tired"}:
                if suggested == "walk_suggestion":
                    accept_prob = 0.05
                elif suggested == "rest_suggestion":
                    accept_prob = 0.95
            elif context_note == "prefer_music_reject_walk":
                if suggested == "walk_suggestion":
                    accept_prob = 0.05
                elif suggested == "music_suggestion":
                    accept_prob = 0.95

            if self.rng.random() < accept_prob:
                if context_note == "sunny_energetic" and suggested == "walk_suggestion" and rules.get("sunny_accept_walk"):
                    text = self.rng.choice(rules["sunny_accept_walk"])
                elif context_note == "rainy_music" and suggested == "music_suggestion" and rules.get("rainy_accept_music"):
                    text = self.rng.choice(rules["rainy_accept_music"])
                elif context_note == "fatigued_rest" and suggested == "rest_suggestion" and rules.get("fatigued_accept_rest"):
                    text = self.rng.choice(rules["fatigued_accept_rest"])
                else:
                    text = self.rng.choice(rules.get("accept_phrases") or ["好啊，這個建議不錯。"])
                return SimulatedReply(
                    text=text,
                    kind="strategy_feedback",
                    stance="accept",
                    detected_cue=f"strategy:{suggested}",
                )
            else:
                if context_note == "prefer_music_reject_walk" and suggested == "walk_suggestion" and rules.get("reject_walk_when_phase_music"):
                    text = self.rng.choice(rules["reject_walk_when_phase_music"])
                else:
                    text = self.rng.choice(rules.get("reject_phrases") or ["先不用了，謝謝。"])
                return SimulatedReply(
                    text=text,
                    kind="strategy_feedback",
                    stance="reject",
                    detected_cue=f"strategy:{suggested}",
                )

        return None

