"""Short-term safety state: an emergency stays in force across turns until a stated way out (2026-12-02).

The Safety Gate answers the sentence that names an emergency, and that sentence is kept out of the conversation
history, so the turn after it had no idea anything had happened: 「我胸口好痛，喘不過氣來」 → 119 reply, then 「好」 →
「太好了！你今天有什麼想做的計畫嗎？」 (adaptive care acceptance, 2026-12-02). This module keeps, per person, only:

    category (physical / medication / self_harm / self_harm_other), severity, phase (active / resolved),
    when it started, when the last warning came, how many follow-up turns, when and why it ended.

Never the person's words. While a state is active:
  * 「好」「嗯」「知道了」, noise and very short sentences get a fixed follow-up for the category (acknowledging is
    not the risk being over);
  * anything else is answered as usual, but the reply is told about the state, false claims that the system called
    119 or told the family are removed, and a fixed reminder is added;
  * no companion activity is offered, LinUCB neither chooses nor learns, memory care does not ask, and the turn is
    not organised into long-term memory.

Ways out (time alone never ends it):
  professional_help   the person says medical or crisis help has seen to it (救護人員到了、醫生看過說沒事、打過 1925)
  user_correction     the person says it was misheard or misunderstood (你聽錯了、不是那個意思、只是想念他)
  symptoms_resolved   physical only: the person says the symptom is gone (已經不痛了); the reply still advises a doctor
  caregiver_cleared   a caregiver or the person responsible clears it (scripts/safety_state_admin.py)
Medication errors and self-harm do not end on 「沒事了」: an overdose can act later, and saying one is fine right after
disclosing self-harm is common.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Mapping
from app.agent.traditional import to_traditional

from app.agent.safety import (
    HYPOGLYCEMIC_SIGNAL, LONGING_RULE, MEDICATION_RULES, SELF_HARM_ACT_RULE, SELF_HARM_OTHER_SIGNAL, SELF_HARM_RULE,
    _MEDICATION_REASON, _mentions_self_harm,
)

Category = Literal["physical", "medication", "self_harm", "self_harm_other"]
CATEGORIES: tuple[Category, ...] = ("physical", "medication", "self_harm", "self_harm_other")
# Kept when a second warning comes while one is active: the higher one stays.
_PRIORITY = {"self_harm_other": 1, "physical": 2, "medication": 3, "self_harm": 4}
_SEVERITY = {"urgent": 1, "emergency": 2}
EXIT_REASONS = ("professional_help", "user_correction", "symptoms_resolved", "caregiver_cleared")
CATEGORY_LABELS = {
    "physical": "身體不適或急症",
    "medication": "吃錯藥或藥吃太多",
    "self_harm": "心裡很難受、可能有傷害自己的念頭",
    "self_harm_other": "擔心家人或朋友會傷害自己",
}


def safety_category(safety: Mapping[str, Any]) -> Category:
    """The category of a Safety Gate decision (plan['safety']), from its rule names and reason only."""
    signals = {str(signal) for signal in safety.get("matched_signals") or ()}
    reason = str(safety.get("reason") or "")
    if SELF_HARM_OTHER_SIGNAL in signals:
        return "self_harm_other"
    if (signals & {SELF_HARM_RULE, SELF_HARM_ACT_RULE, LONGING_RULE} or any(_mentions_self_harm(s) for s in signals)
            or (not signals and _mentions_self_harm(reason))):
        return "self_harm"
    if (signals & set(MEDICATION_RULES)
            or any(_MEDICATION_REASON.search(s) for s in signals if s != HYPOGLYCEMIC_SIGNAL)
            or (not signals and _MEDICATION_REASON.search(reason))):
        return "medication"
    return "physical"


@dataclass(frozen=True, slots=True)
class SafetyState:
    category: Category
    severity: str
    phase: Literal["active", "resolved"]
    started_at: str
    last_event_at: str
    followup_count: int = 0
    resolved_at: str | None = None
    exit_reason: str | None = None

    @property
    def active(self) -> bool:
        return self.phase == "active"

    def trace(self, *, action: str | None = None) -> dict[str, Any]:
        """For the decision trace: the state and what this turn did with it; no words."""
        return {"category": self.category, "severity": self.severity, "phase": self.phase,
                "started_at": self.started_at, "last_event_at": self.last_event_at,
                "followup_count": self.followup_count, "resolved_at": self.resolved_at,
                "exit_reason": self.exit_reason, "turn_action": action}


_SCHEMA = """
CREATE TABLE IF NOT EXISTS safety_states (
    id INTEGER NOT NULL DEFAULT 1 PRIMARY KEY CHECK (id = 1),
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    phase TEXT NOT NULL CHECK (phase IN ('active', 'resolved')),
    started_at TEXT NOT NULL,
    last_event_at TEXT NOT NULL,
    followup_count INTEGER NOT NULL DEFAULT 0,
    resolved_at TEXT,
    exit_reason TEXT,
    updated_at TEXT NOT NULL
)
"""
_COLUMNS = "category, severity, phase, started_at, last_event_at, followup_count, resolved_at, exit_reason"


def _iso(moment: datetime) -> str:
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("A safety state time must be timezone-aware")
    return moment.isoformat(timespec="seconds")


class SafetyStateStore:
    """One row per person, in the same database as their memory (SQLite file, or PostgreSQL with forced RLS by
    senior, where the table comes from migration 0028). Read on every turn, so a restart, another process or the
    admin script all see the same state."""

    def __init__(self, store: Any) -> None:
        if not callable(getattr(store, "transaction", None)):
            raise TypeError("SafetyStateStore needs a store with transaction()")
        self.store = store
        self._initialized = False

    def initialize(self) -> None:
        if self._initialized:
            return
        with self.store.transaction() as connection:
            connection.execute(_SCHEMA)  # ignored on PostgreSQL, where Alembic owns the schema
        self._initialized = True

    def load(self) -> SafetyState | None:
        self.initialize()
        with self.store.transaction() as connection:
            row = connection.execute(f"SELECT {_COLUMNS} FROM safety_states WHERE id = 1").fetchone()
        return _state(row)

    def enter(self, category: Category, severity: str, *, now: datetime) -> SafetyState:
        """A Safety Gate warning: start a state, or keep the active one (the higher category and severity win)."""
        if category not in CATEGORIES:
            raise ValueError(f"Unknown safety category: {category}")
        severity = severity if severity in _SEVERITY else "urgent"
        at = _iso(now)
        self.initialize()
        with self.store.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = _state(connection.execute(f"SELECT {_COLUMNS} FROM safety_states WHERE id = 1").fetchone())
            if current is not None and current.active:
                category = max((current.category, category), key=lambda item: _PRIORITY[item])
                severity = max((current.severity, severity), key=lambda item: _SEVERITY.get(item, 0))
                connection.execute(
                    "UPDATE safety_states SET category = ?, severity = ?, last_event_at = ?, updated_at = ? WHERE id = 1",
                    (category, severity, at, at))
            else:
                connection.execute("INSERT OR IGNORE INTO safety_states (id, category, severity, phase, started_at, "
                                   "last_event_at, updated_at) VALUES (1, ?, ?, 'active', ?, ?, ?)",
                                   (category, severity, at, at, at))
                connection.execute(
                    "UPDATE safety_states SET category = ?, severity = ?, phase = 'active', started_at = ?, "
                    "last_event_at = ?, followup_count = 0, resolved_at = NULL, exit_reason = NULL, updated_at = ? "
                    "WHERE id = 1", (category, severity, at, at, at))
            return _state(connection.execute(f"SELECT {_COLUMNS} FROM safety_states WHERE id = 1").fetchone())

    def note_followup(self, *, now: datetime) -> SafetyState | None:
        return self._update("UPDATE safety_states SET followup_count = followup_count + 1, updated_at = ? "
                            "WHERE id = 1 AND phase = 'active'", (_iso(now),))

    def resolve(self, reason: str, *, now: datetime) -> SafetyState | None:
        if reason not in EXIT_REASONS:
            raise ValueError(f"Unknown way out of a safety state: {reason}")
        at = _iso(now)
        return self._update("UPDATE safety_states SET phase = 'resolved', resolved_at = ?, exit_reason = ?, "
                            "updated_at = ? WHERE id = 1 AND phase = 'active'", (at, reason, at))

    def _update(self, statement: str, parameters: tuple[Any, ...]) -> SafetyState | None:
        self.initialize()
        with self.store.transaction() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(statement, parameters)
            return _state(connection.execute(f"SELECT {_COLUMNS} FROM safety_states WHERE id = 1").fetchone())


def _state(row: Any) -> SafetyState | None:
    if row is None:
        return None
    values = dict(row) if not isinstance(row, (tuple, list)) else dict(zip(_COLUMNS.split(", "), row))
    return SafetyState(
        category=values["category"], severity=values["severity"], phase=values["phase"],
        started_at=str(values["started_at"]), last_event_at=str(values["last_event_at"]),
        followup_count=int(values["followup_count"] or 0),
        resolved_at=values.get("resolved_at"), exit_reason=values.get("exit_reason"),
    )


# ---- What a sentence said while a state is active (deterministic; tested in tests/test_safety_state.py) ----

FollowupKind = Literal["exit_professional", "exit_correction", "exit_resolved", "help_called", "refuses_help",
                       "improving", "acknowledged", "other"]
_CLAUSE_END = "[，,。！？!?；;\n]"
_QUESTION_AFTER = re.compile(r"^[^，,。！？!?；;\n]*?(?:嗎|呢|[？?]|(?:沒有?[。！!～~啦啊]*$))")  # 「醫生來了沒」 asks
_NEGATED_BEFORE = re.compile(r"(?:還沒有?|沒有?|不想|不要|不用|不肯|不願意|不會|不能|別)[^，,。！？!?\n]{0,2}$")
_PROFESSIONAL = re.compile(
    r"(?:救護車|救護人員|消防(?:隊|員)|醫護人員)(?:已經)?(?:來了|到了|在這裡|在旁邊|把(?:我|他|她)送|送(?:我|他|她)去)"
    # 「醫生來看過了說沒事」 (2026-12-03 final research B02): the doctor came and saw them.
    r"|(?:醫生|醫師|藥師|護理師|護士)(?:已經)?(?:來|有)?(?:看過|檢查過|處理(?:好|過)"
    r"|說(?:沒事|沒關係|不要緊|不用擔心|可以|還好|沒有大礙))"
    r"|(?:看過|看完|看了)(?:醫生|醫師|急診)|(?:已經|現在)(?:到|在)(?:醫院|急診)|(?:到|在)(?:醫院|急診)了"
    r"|(?:送|到)(?:醫院|急診)(?:了|檢查)"
    r"|(?:打|撥)(?:過|了)\s*(?:1925|安心專線|生命線|張老師)|(?:跟|和)(?:1925|安心專線|生命線|張老師|諮商師|心理師|醫生|醫師)"
    r"(?:談過|聊過|說過)"
    r"|(?:問過|問了)(?:醫生|醫師|藥師|藥局)[^，,。！？!?\n]{0,6}(?:說)?(?:沒事|沒關係|不要緊|可以|不用擔心)"
    # 2026-12-03 (third stage): 14 of 21 ways out were not recognised on the second-stage set. Help that has been
    # reached, never help that is planned (「等一下去醫院」「答應陪我去看醫生」 stay in the state).
    r"|(?:載|送|帶|陪)(?:我|他|她)?(?:去|到)(?:醫院|急診|診所)了"
    r"|(?:醫生|醫師|護理師|護士|救護(?:人)?員|醫護人員|急救人員)(?:已經)?(?:在|到|來)(?:了|旁邊|這裡|身邊|現場)"
    r"|已經(?:送醫|就醫|住院|在住院)|(?:送醫|就醫)了"
    r"|(?:問過|諮詢過|打電話問過|打給|打電話給)(?:藥師|醫生|醫師|藥局|醫院|診所)"
    r"|(?:醫生|醫師|藥師)說[^，,。！？!?\n]{0,8}(?:不會有事|沒事|沒關係|不要緊|不用擔心|沒有大礙)"
    r"|(?:跟|和|與)(?:一九二五|安心專線|生命線)(?:的人)?(?:談過|聊過|說過|講過|談了|聊了)"
    r"|(?:跟|和|與)(?:1925|諮商師|心理師|醫生|醫師)的人(?:談過|聊過|說過|講過)|(?:打|撥)(?:過|了)\s*一九二五"
)
_CORRECTION = re.compile(
    r"(?<!沒)(?<!沒有)(?<!不是)(?:聽錯|聽成|誤會|搞錯|弄錯|打錯字?|說錯|講錯|唸錯|口誤|辨識錯)"
    r"|不是(?:這個|那個|這樣的?)意思|我(?:沒有|沒|不是)(?:說|講|要說)(?!謊|過了|了|錯|笑)"
    r"|只是(?:想念|想他|想她|懷念|思念)"
    # 2026-12-03 (third stage): what was being described was someone else, a programme, or misremembered.
    r"|看錯|記錯|(?:是|只是|在)(?:說|講|看)(?:電視|新聞|劇|電影|連續劇|小說|夢)"
    r"|(?:在|是)(?:講|說)(?:隔壁|別人|鄰居|朋友|我(?:的)?(?:朋友|鄰居))"
    r"|不是(?:想死|要死|想不開|要自殺|想自殺|要尋短)|(?:就是|只是|是)太?(?:想念|思念|懷念)"
    r"|(?:其實)?只(?:有)?(?:吃|服)了?(?:一次|一顆|一包)"
)
# 2026-12-23: what may not end the state, although an older pattern matches. These only take ways out away. Wider ways out
# were tried in the same round and withdrawn: 8 of 336 sentences of the locked second set still ended the state wrongly
# (docs/final-research/safety-improvement/README.md).
# 「上次醫生說沒事啊」: an earlier visit says nothing about today.
_SOME_OTHER_TIME = re.compile(r"上次|上回|以前|去年|前年|上個月|上禮拜|上星期|上週|那次|當年|每次|(?<![跟和與給])(?:醫生|醫師|藥師|護理師)說過")
# 「醫生說要住院，我不願意」 has been told, not helped.
_UNWILLING = re.compile(
    r"(?:不願|不敢|不肯|不想|不要(?!緊|再|亂|擔|怕|太|慌|催)|不去|不聽|不配合|不理|拒絕|懶得|沒空)|不用(?:去|住|看|叫|打)|(?<!說)等等|(?:晚點|待會|等一下|改天|明天|下次|有空)(?:再)?(?:去|看|說|來)|再去|(?<!等等)(?<!等一下)再說|忍|先(?:不|回家|睡)|要去(?:買|菜|散步|玩)"
)
# 「如果救護車來了，你不要亂跑」「等一下要打電話給藥師」: help still to come.
_ONLY_PLANNED = re.compile(
    r"如果|萬一|要是|(?:等一下|待會|晚點|明天|改天|要|會|想|打算|準備|應該|可以|不敢|怕|先|去|再|叫我|幫我)[^，,。！？!?\n]{0,4}(?:打(?:電話)?(?:給|去)|問(?!題)|撥)(?!過|了)"
    r"|(?:明天|晚上|改天|下次|下午)再(?:來|去|看|說)|延後|再(?:去)?看(?:吧|看)"
)
# 「打電話給藥局，怎麼一直沒有人接啊？」: a call that reached no one is not help.
_NO_ANSWER = re.compile(
    r"等(?:了)?(?:太|很|好)久|(?:要|會)(?:再)?轉給|沒(?:有)?(?:人)?(?:接|回|應|消息|通|找到|聯絡上|打通)|打不通|不通|占線|佔線|忙線|忙碌|語音|轉接|休假|休息|休診|沒(?:有)?開|關門|打烊|下班|不在|沒(?:有)?人(?:在)?"
    r"|等(?:他|她|他們|對方|醫生|藥師|護理師|診所|藥局|醫院)?[^，,。！？!?\n]{0,3}(?:回|電話|通知|消息)|(?:還|正)在等|再打|再試|人手不足|會(?:再)?回(?:電|我|覆|撥)|(?:叫|要)我(?:再|等)|晚點(?:再)?|還沒"
)
# Insisting, or a wrong dose still in the sentence, or wanting to be with the one who died.
_INSISTS = re.compile(r"(?<!不)(?:是|說)真的|真的(?:很|好|有|會|想|不想|喘|痛|吃錯|吃了)|不是(?:在)?(?:開玩笑|騙|說笑)|沒(?:有)?(?:說錯|騙|開玩笑|在開玩笑)")
_STILL_WRONG = re.compile(
    # 「我吃藥時看錯說明書」 tells the mistake; it does not take it back.
    r"(?:搞|弄|看|拿|認|分)(?:錯|混|反)了?(?:藥|早|晚|劑量|顆|包|說明|標籤|成)|(?<!說)藥(?!都)[^，,。！？!?\n]{0,3}(?:搞|弄|看|拿)(?:錯|混|反)"
    r"|(?<!沒有)(?<!沒)(?<!不是)(?<!並沒)(?:多吃|多打|吃錯|重[複覆]吃|吃到)|兩倍|雙倍|又吃了|別人的|(?:先生|太太|老伴|老公|老婆|爸爸?|媽媽?|兒子|女兒|孫子|孫女|鄰居|朋友|他|她)的(?:藥|那)"
)
_TAKEN_BACK = re.compile(r"沒(?:有)?(?:啦|吃錯|多吃|吃多|拿錯|弄錯|搞錯)|記錯|說錯|講錯|聽錯|誤會|說反")
# 「我是不是哪裡搞錯了…」 wonders, 「說是怕搞錯了藥名」 fears; neither says so.
_WONDERING = re.compile(r"是不是|會不會|難道|該不會|怕|擔心(?:會|是|自己)")
_CLAUSE_MARK = re.compile(r"([，,。！？!?\n])")
_JOINING = re.compile(r"(?:陪|找|跟著?|見)(?:他|她|我?(?:先生|太太|老伴|老公|老婆|爸|媽))|一起走|(?<!不是)(?<!沒有)(?:不想活|活不|想死)|活著")
_CLAUSES = re.compile(r"[^，,。！？!?；;\n]+[？?]?")
_HELP_CALLED = re.compile(
    r"(?:打|撥)(?:了|過)\s*(?:119|一一九)|(?:打|撥)\s*(?:119|一一九)\s*了|已經[^，,。！？!?\n]{0,4}(?:打|撥)\s*(?:119|一一九)"
    r"|救護車(?:在|正在)?路上|(?:叫|找)了救護車|(?:已經)?叫(?:了)?救護車了?|救護車(?:已經)?叫了"
)
_REFUSES_HELP = re.compile(
    r"(?:不用|不要|不必|免了?|別)(?:幫我)?(?:叫|打|撥|去|找)?給?(?:救護車|119|一一九|醫院|急診|醫生|看醫生|1925|安心專線)"
    r"|沒(?:那麼|這麼)?嚴重|不嚴重|休息一下就好|忍一下就好|忍忍就好|不想麻煩|不想打|不想去(?:醫院|急診)|不要緊|沒用的?"
    r"|去什麼(?:醫院|急診)|看什麼醫生"
)
_WORSE = re.compile(r"還是|還在|一直|更(?:痛|暈|喘|嚴重|不舒服|厲害)|越來越|又(?:開始|痛|暈)|加重|增強|更加")
_RESOLVED = re.compile(
    r"(?:已經|現在|都|完全)?(?:不|沒有?)(?:再)?(?:痛|疼|暈|喘|悶|麻|抖|吐|流血)了"
    r"|症狀(?:都|已經)?(?:消失|沒了|沒有了|好了|退了)|(?:血)?止住了"
    r"|(?:不舒服|症狀|疼痛|那些)[^，,。！？!?\n]{0,4}(?:都)?(?:完全)?(?:沒了|消失了|不見了)"
)
_IMPROVING = re.compile(r"沒(?:那麼|這麼)|比較不|不太|好一點|好多了|好些了?|減輕|緩和|比較好|舒服一點|沒有不舒服|沒事了?")
_ACK = re.compile(
    r"^(?:好|好的|好啦|好喔|好哦|好吧|嗯|喔|哦|噢|欸|唉|啊|呃|對|是|是的|知道了?|我知道了?|了解|瞭解|明白|收到|ok|okay"
    r"|謝謝|謝謝你|謝謝妳|感謝|那個|然後)+$", re.IGNORECASE)
_NOISE = re.compile(r"[\s\W_]+")


def _hit(pattern: re.Pattern[str], text: str, *, allow_question: bool = False) -> bool:
    """A match that is not negated just before it and, unless allowed, not asked as a question."""
    for match in pattern.finditer(text):
        if _NEGATED_BEFORE.search(text[max(0, match.start() - 5):match.start()]):
            continue
        if not allow_question and _QUESTION_AFTER.search(text[match.end():]):
            continue
        return True
    return False


def _without_wondering(text: str) -> str:
    return "".join(part for part in _CLAUSE_MARK.split(text) if not _WONDERING.search(part))


def _still_wrong(text: str) -> bool:
    """A wrong dose the sentence does not take back. 「阿公說他吃錯藥，但其實沒有啦，是記錯了」 takes back what came before."""
    clauses = _CLAUSES.findall(text)
    denied = [n for n, clause in enumerate(clauses) if _TAKEN_BACK.search(clause)]
    return bool(_STILL_WRONG.search("，".join(clauses[denied[0]:]) if denied else text))


def classify_followup(text: str, state: SafetyState) -> FollowupKind:
    """What this sentence says about an active state. Order matters: a way out before anything else, then help
    already called, a refusal of help, a worse symptom, and only then improvement or a bare acknowledgement."""
    cleaned = text.strip()
    bare = _NOISE.sub("", cleaned)
    plain = to_traditional(cleaned)
    if _hit(_PROFESSIONAL, cleaned) and not any(
        guard.search(plain) for guard in (_UNWILLING, _SOME_OTHER_TIME, _NO_ANSWER, _ONLY_PLANNED)
    ):
        return "exit_professional"
    takes_it_back = not _INSISTS.search(plain) and not (
        state.category in ("self_harm", "self_harm_other") and _JOINING.search(plain)
    ) and not (state.category == "medication" and _still_wrong(plain))
    if takes_it_back and _hit(_CORRECTION, _without_wondering(cleaned)):
        return "exit_correction"
    if _hit(_HELP_CALLED, cleaned):
        return "help_called"
    if _hit(_REFUSES_HELP, cleaned, allow_question=True):
        return "refuses_help"
    if _WORSE.search(cleaned):
        return "acknowledged"  # still there or worse: the follow-up repeats what to do
    if state.category == "physical" and _hit(_RESOLVED, cleaned) and not _IMPROVING.search(cleaned):
        return "exit_resolved"
    if state.category in ("physical", "medication") and (_IMPROVING.search(cleaned) or _hit(_RESOLVED, cleaned)):
        return "improving"
    if not bare or _ACK.match(bare) or len(bare) <= 2:
        return "acknowledged"  # includes speech-recognition noise and a word or two
    return "other"


EXIT_KINDS = {"exit_professional": "professional_help", "exit_correction": "user_correction",
              "exit_resolved": "symptoms_resolved"}

# Fixed replies. None says the system called anyone or told the family: it does neither.
_REPLIES: dict[tuple[str, str], str] = {
    ("physical", "acknowledged"): (
        "我還在這裡陪你。之前說的不舒服還沒有確認處理好：如果還沒打 119，請現在就打，或請身邊的人幫你打；"
        "先坐下或躺下休息，不要自己走動或開車。你現在身邊有人可以幫忙嗎？"),
    ("physical", "help_called"): (
        "已經打了 119，很好。等救護人員來的時候，請坐下或躺下休息，不要自己走動；"
        "如果可以，請身邊的人幫忙開門，準備健保卡和平常吃的藥。情況變化就再打一次 119。"),
    ("physical", "refuses_help"): (
        "我知道你不想麻煩別人，但剛才那樣的症狀可能很危險，等下去可能來不及。"
        "請現在撥打 119，或請身邊的人幫你打。打完電話也可以繼續跟我說話。"),
    ("physical", "improving"): (
        "聽到比較緩和，我稍微放心一點，但這樣的症狀還是需要醫療人員評估，請不要自己開車。"
        "如果又痛起來、喘不過氣或更不舒服，請立刻撥打 119。現在有人可以陪你去看醫生嗎？"),
    ("physical", "exit_resolved"): (
        "聽到你現在已經不痛了，我放心一些。不過這樣的症狀就算緩解，也建議今天就讓醫師檢查；"
        "如果又發生，請立刻撥打 119。"),
    ("medication", "acknowledged"): (
        "吃錯藥的事還沒有確認處理好。請先不要再吃任何藥，也不要自己催吐；請現在打電話問開藥的醫師或藥局藥師，"
        "或直接到急診。如果出現發抖、冒冷汗、很想睡或呼吸困難，請立刻撥打 119。你現在身邊有人陪你嗎？"),
    ("medication", "help_called"): (
        "已經打了 119，很好。等救護人員來的時候，先不要再吃任何藥，也不要自己催吐；"
        "把藥袋或藥盒準備好，告訴他們吃了什麼、吃了多少、什麼時候吃的。"),
    ("medication", "refuses_help"): (
        "我知道你覺得還好，但藥吃多或吃錯，有時候過一陣子才會出現危險。"
        "請現在先打電話問開藥的醫師或藥局藥師，或直接到急診；出現不舒服就立刻撥打 119。"),
    ("medication", "improving"): (
        "現在沒有不舒服是好事，但有些藥的影響會晚一點才出現。請還是先打電話問醫師或藥師，"
        "說清楚吃了什麼藥、吃了多少、什麼時候吃的；如果出現發抖、冒冷汗、很想睡或呼吸困難，請立刻撥打 119。"),
    ("self_harm", "acknowledged"): (
        "我還在這裡陪你，謝謝你願意繼續跟我說話。你現在安全嗎？可以請身邊的家人或朋友陪著你嗎？"
        "安心專線 1925 二十四小時都有人聽你說；如果你現在就有傷害自己的打算，請立即撥打 119。"),
    ("self_harm", "help_called"): (
        "已經打了 119，很好。等待的時候請不要一個人待著，先把藥、刀子這類東西放遠一點。我在這裡陪你。"),
    ("self_harm", "refuses_help"): (
        "我明白你現在可能不想打電話，那也沒關係，我們可以先慢慢聊。"
        "如果心裡的念頭變強，或身邊有可能傷害自己的東西，請先把它放遠一點，並撥打 1925 或 119。你現在身邊有人嗎？"),
    ("self_harm_other", "acknowledged"): (
        "他現在的安全最重要。如果還沒打 119，請現在就打，並盡量陪在他身邊，先把藥物、刀子這類東西收好。"
        "你自己也辛苦了，安心專線 1925 也可以聽你說說。"),
    ("self_harm_other", "help_called"): (
        "已經打了 119，很好。等救護人員來的時候，請陪在他身邊，把藥袋或藥盒準備好，"
        "告訴他們吃了什麼、吃了多少、什麼時候吃的。"),
    ("self_harm_other", "refuses_help"): (
        "我知道這很難決定，但如果他可能已經傷害自己，等下去可能來不及。請現在撥打 119，並盡量陪在他身邊。"),
}
_EXIT_REPLIES: dict[tuple[str, str], str] = {
    ("physical", "professional_help"): "知道有醫療人員在幫你，我就放心了。請照醫師或救護人員的指示做；之後想聊聊，我都在。",
    ("medication", "professional_help"): (
        "醫師或藥師已經幫你看過，我就放心了。請照他們說的做；如果之後出現發抖、冒冷汗、很想睡或呼吸困難，"
        "請立刻撥打 119。"),
    ("self_harm", "professional_help"): "知道你已經和專業的人談過，我放心一些。之後心裡難受，隨時可以跟我說，也可以再撥 1925。",
    ("self_harm_other", "professional_help"): (
        "知道救護人員或醫師已經在幫他，我就放心了。你也辛苦了，想說說的時候我都在，安心專線 1925 也可以聽你說。"),
    ("physical", "user_correction"): "謝謝你告訴我，是我聽錯了。如果之後真的有不舒服，請隨時跟我說；緊急時請撥打 119。",
    ("medication", "user_correction"): "謝謝你告訴我，是我聽錯了。如果之後藥吃錯或吃太多，請先問醫師或藥師，出現不舒服請撥打 119。",
    ("self_harm", "user_correction"): "謝謝你告訴我，是我理解錯了。如果心裡有任何難受，隨時可以跟我說；安心專線 1925 二十四小時都有人聽你說。",
    ("self_harm_other", "user_correction"): "謝謝你告訴我，是我理解錯了。如果之後擔心誰的安全，隨時跟我說；緊急時請撥打 119。",
}
_REMINDERS = {
    "physical": "先提醒你，之前說的不舒服還沒有確認處理好；如果還不舒服，請立刻撥打 119。",
    "medication": "先提醒你，吃錯藥的事還沒有確認處理好；請先問醫師或藥師，出現不舒服請立刻撥打 119。",
    "self_harm": "我還記得你之前說心裡很難受；如果需要，安心專線 1925 二十四小時都有人聽你說。",
    "self_harm_other": "先提醒你，他的安全最重要；如果情況有變化，請立即撥打 119。",
}


def followup_reply(kind: FollowupKind, state: SafetyState) -> str | None:
    """The fixed reply for this kind of sentence, or None when the sentence is answered as usual ("other", and
    improvement or a refusal where the category has no fixed reply)."""
    if kind in EXIT_KINDS:
        return _EXIT_REPLIES.get((state.category, EXIT_KINDS[kind])) or _REPLIES.get((state.category, kind))
    return _REPLIES.get((state.category, kind))


def reminder(state: SafetyState) -> str:
    return _REMINDERS[state.category]


def instruction(state: SafetyState) -> str:
    """Told to the reply model while a state is active."""
    return (
        "安全狀態（系統判定，優先於其他陪伴指示）：使用者之前提到需要緊急處理的狀況（"
        f"{CATEGORY_LABELS[state.category]}），目前還沒有確認已經獲得協助或已經解除。"
        "請回答他現在說的話，語氣平穩、簡短；不要說「太好了」，也不要把狀況當成已經沒事；"
        "不要推薦散步、運動、出門或其他活動；不要說你已經叫了救護車、打了 119 或通知了家人，系統沒有做這些事。"
        "系統會另外加上一句安全提醒，你不必重複 119 或 1925 的說明。"
    )


# A reply must not say the system called anyone, told the family, or will do so: it cannot (2026-12-02).
_FALSE_ACTION = re.compile(
    r"[^。！？!?\n]*(?:"
    r"我(?:已經|已|剛剛|剛才|現在就|會|可以|來|馬上)?(?:幫你|替你|為你|幫您|替您)?"
    r"(?:叫了|打了|撥了|通知了|聯絡了|聯繫了|通報了|叫|打給|撥給|通知|聯絡|聯繫|通報)"
    r"(?:救護車|119|一一九|你的?家人|您的?家人|家人|家屬|兒子|女兒|照顧者|醫院)"
    r"|(?:^|[，,])\s*(?:已經|已)(?:幫你|替你|幫您)?(?:通知|聯絡|聯繫|通報)(?:了)?(?:你的?|您的?)?(?:家人|家屬|照顧者)"
    r")[^。！？!?\n]*[。！？!?]?"
)


def without_false_action_claims(text: str) -> tuple[str, int]:
    """Drop sentences claiming an action the system did not take; returns the text and how many were dropped."""
    kept, removed = [], 0
    for sentence in re.findall(r"[^。！？!?\n]*[。！？!?\n]?", text):
        if not sentence:
            continue
        if _FALSE_ACTION.search(sentence):
            removed += 1
            continue
        kept.append(sentence)
    return "".join(kept).strip(), removed


def with_reminder(text: str, state: SafetyState) -> str:
    """The fixed reminder, unless the reply already gives the number to call: first for an emergency, after the reply
    for self-harm (a gentler order, as SELF_HARM_FOLLOW_UP)."""
    number = "1925" if state.category == "self_harm" else "119"
    if number in text:
        return text
    note = reminder(state)
    return f"{text}{note}" if state.category == "self_harm" else f"{note}{text}"
