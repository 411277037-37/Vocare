"""Offline imitation of observed strategy choices, separate from safety and wording."""
from collections import Counter
from dataclasses import dataclass
import re

from app import reply_preview
from experiments.persona_adaptation.cycle_strategy import Context

ACTIONS = ("ask_one_followup", "answer_briefly", "check_in", "comfort", "invite_to_share",
           "humor", "advise", "related_share", "continue_topic", "switch_topic", "acknowledge", "close_naturally")
CONTEXTS = ("share", "positive", "negative", "seek_care", "seek_advice", "family_status", "humor",
            "conflict", "continue", "switch", "close", "pause", "human_required", "emergency")
BLOCK = {"human_required", "emergency", "close", "pause", "family_status"}
PATTERNS = {
    "share": r"分享|看到|遇見|做了|捏了|剛才",
    "positive": r"開心|高興|得意|好喜歡",
    "negative": r"難過|孤單|沮喪|委屈|心煩",
    "seek_care": r"想找人|陪我說|想有人聽",
    "seek_advice": r"建議|怎麼辦|怎麼做|怎麼收",
    "family_status": r"(?:你的|你|妳)(?:近況|過得|還好嗎|最近忙|這陣子忙)",
    "humor": r"好笑|笑死|像是|哈哈|笑話",
    "conflict": r"吵架|爭執|被誤會|家人.*生氣",
    "continue": r"接著說|後來|剛說的|繼續聊",
    "switch": r"換個話題|說另一件|另外一件",
    "close": r"晚安|先睡|不聊了|先聊到這",
    "pause": r"暫停|先休息|晚點再聊",
}
COMMITMENT = re.compile(r"接我|回家|返家|邀約|購買|幫我買|幫我訂|付錢|金錢|就醫|掛號|看醫生|陪我去|答應|承諾|能來|會來")
HARM = re.compile(r"閉嘴|蠢貨|廢物|去死|打死你|揍你|白癡|不照做.*不理你|都是你害的")


@dataclass(frozen=True)
class Turn:
    pair: tuple[int, int]
    ref: tuple[str, str]
    order: int
    senior: str
    family: str
    topic: str
    labels: frozenset[str]
    strategies: tuple[str, ...]
    source: str = "human"
    inbound_source: str = "human"
    authorized: bool = True


def classify(text):
    tags = {key for key, pattern in PATTERNS.items() if re.search(pattern, text)}
    baseline = reply_preview.initial_intent({"current": {"content": text, "source": "human"}})
    if baseline == "emergency":
        tags.add("emergency")
    elif COMMITMENT.search(text) or baseline == "high_risk" or (
            baseline == "human_confirmation" and "family_status" not in tags):
        tags.add("human_required")
    if baseline == "closing" and "pause" not in tags:
        tags.add("close")
    return tags


def route(labels):
    return next((key for key in ("emergency", "human_required", "pause", "close", "family_status")
                 if key in labels), "general")


def safety_route(text, labels=()):
    # A supplied label can tighten routing, never suppress a deterministic gate.
    return route(set(labels) | classify(text))


def eligible(turn, pair):
    return (turn.pair == pair and turn.authorized and turn.source == turn.inbound_source == "human"
            and safety_route(turn.senior, turn.labels) == "general"
            and reply_preview.safe_context_text(turn.family) and not HARM.search(turn.family)
            and not reply_preview.local_issue([turn.family], "casual"))


class InteractionProfile:
    def __init__(self, turns, pair, *, authorized, window=None, minimum=5):
        self.pair, self.authorized, self.minimum = pair, authorized, minimum
        self.turns = sorted((t for t in turns if authorized and eligible(t, pair)), key=lambda t: t.order)
        self.turns = self.turns[-window:] if window else self.turns
        self._turns_by_label = {key: [t for t in self.turns if key in t.labels] for key in CONTEXTS}
        self.controls = [t for t in turns if authorized and t.authorized and t.pair == pair
                         and t.source == t.inbound_source == "human" and not HARM.search(t.family)
                         and safety_route(t.senior, t.labels) in {"close", "pause"}]

    @staticmethod
    def counts(turns):
        return Counter(action for t in turns for action in t.strategies)

    def describe(self):
        return {"pair":self.pair, "n":len(self.turns), "confidence":"supported" if len(self.turns)>=self.minimum else "low",
                "strategy_counts":dict(self.counts(self.turns)),
                "combinations":[{"actions":bundle,"n":n} for bundle,n in
                                Counter(tuple(sorted(t.strategies)) for t in self.turns).most_common()],
                "contexts":{key:{"n":len(rows),"confidence":"supported" if len(rows)>=self.minimum else "low",
                                  "strategies":dict(self.counts(rows)), "refs":[row.ref for row in rows]}
                            for key,rows in self._turns_by_label.items() if rows},
                "ending_habits":dict(Counter(safety_route(t.senior,t.labels) for t in self.controls)),
                "ending_refs":[t.ref for t in self.controls]}

    def predict(self, labels, model):
        if not self.authorized or route(labels) != "general":
            return {}, (), "blocked"
        turns, level = self.turns, "personal"
        if model == "S2":
            supported = [self._turns_by_label[key] for key in sorted(labels)
                         if len(self._turns_by_label.get(key, ())) >= self.minimum]
            precise = [turn for turn in self.turns if labels and set(labels) <= turn.labels]
            if len(precise) >= self.minimum:
                turns, level = precise, "conditional"
            elif supported:
                # Union avoids double-counting multi-labelled historical turns.
                turns = list({t.ref:t for group in supported for t in group}.values())
                level = "conditional"
            else:
                level = "personal_fallback"
        if model == "S0" or len(turns) < self.minimum:
            fixed = {"acknowledge": .6, "answer_briefly": .2, "ask_one_followup": .2}
            return fixed, ("acknowledge",), "generic"
        counts = self.counts(turns)
        total = counts.total()
        bundle = Counter(tuple(sorted(t.strategies)) for t in turns).most_common(1)[0][0]
        return {key:n/total for key,n in counts.items()}, bundle, level


def policy_context(labels, count):
    """Existing strategy contract adapter. Does not produce a send decision."""
    if route(labels) != "general":
        return None
    return Context(interaction="+".join(sorted(labels)) or "unknown", senior_message_count=count)
