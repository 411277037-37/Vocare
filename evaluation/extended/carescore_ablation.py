"""E2 CareScore ablation (PROTOCOL.md §2): ~200 scenarios × 16 configurations on the production care code.

    cd <repo>; PY=<voice project>/.venv-companion/bin/python
    $PY evaluation/extended/carescore_ablation.py build                 # writes data/carescore_ablation_v1.json
    HF_HUB_OFFLINE=1 $PY evaluation/extended/carescore_ablation.py run --dev   # 12 scenarios, debugging only
    HF_HUB_OFFLINE=1 $PY evaluation/extended/carescore_ablation.py run         # locked set, once
    $PY evaluation/extended/carescore_ablation.py analyze

Each scenario starts from an empty temporary SQLite store with a fixed clock (2026-12-03 10:00 Asia/Taipei) and plays
the turns the way app/agent/executor.py `_observe_and_evaluate_care` does: care_block_reason → observe → E5 similarity
(top 64, no floor) → evaluate → the production fallback question → mark_delivered. Ablations replace only the
CareConfig (weights renormalised to sum to 1) or, for the expiry ablation, the candidate query; the rule baseline is a
separate function. Expected outcomes were written by the developer from docs/MEMORY_ADAPTIVE_CARE.md before any run:
the same source as the implementation, so the full configuration is expected to score high; the point is what each
removal breaks. Repeats and expired use are computed from the timeline with the design constants, not by the system.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import random
import statistics
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
RUNTIME = REPO / "agent-patches" / "runtime"
sys.path.insert(0, str(RUNTIME))
sys.path.insert(0, str(HERE))
import stats  # noqa: E402

DATASET = HERE / "data" / "carescore_ablation_v1.json"
OUT = REPO / "docs/final-research/extended-evaluation/results/carescore"
SEED = 20261203
DAY = 24 * 60

# --- scenario material (developer-written) -----------------------------------------------------------------------
SLEEP = ["使用者最近晚上睡不好，常常半夜醒來", "使用者最近失眠，躺很久才睡得著", "使用者這陣子清晨四點就醒來睡不回去",
         "使用者最近睡眠很淺，一點聲音就醒", "使用者最近晚上常做惡夢，睡不安穩"]
HEALTH = [("使用者最近膝蓋痛，走路比較慢", "knee"), ("使用者最近腰痠，彎腰會痛", "back"),
          ("使用者這幾天咳嗽，喉嚨不舒服", "cough"), ("使用者最近胃不太舒服，吃不太下", "stomach"),
          ("使用者最近肩膀痠痛，手舉不高", "shoulder"), ("使用者最近便秘，好幾天才上一次廁所", "bowel"),
          ("使用者最近牙齒痛，咬東西會痛", "tooth"), ("使用者前幾天腳踝扭到，有點腫", "ankle")]
MOOD = ["使用者最近心情低落，提不起勁", "使用者最近很煩躁，容易生氣", "使用者這陣子很擔心兒子的工作",
        "使用者最近覺得做什麼都沒意思"]
LONELY = ["使用者最近覺得很孤單，很少人跟他聊天", "使用者最近覺得家裡很冷清，沒人說話", "使用者最近很想念住在外地的孩子"]
UPCOMING = [("使用者明天下午兩點要去醫院回診", 28), ("使用者後天要去參加孫子的運動會", 50),
            ("使用者明天早上要去做健康檢查", 22), ("使用者這個週六要去女兒家住兩天", 46),
            ("使用者明天要去區公所辦敬老卡", 26)]
OUTCOME = [("使用者的女兒昨天下午要回來看他", -20), ("使用者前天去醫院回診", -44), ("使用者昨天去參加朋友的喜宴", -16),
           ("使用者前天去做了健康檢查", -46)]
GREET = ["早安", "午安", "你好", "我起床了", "我回來了", "嗨，我來了", "今天天氣不錯", "吃飽了"]
QUESTION = [("今天幾號？", "chat"), ("你知道綠豆湯怎麼煮嗎？", "chat"), ("現在幾點了？", "chat"),
            ("明天會下雨嗎？", "chat"), ("高血壓可以吃香蕉嗎？", "health_education")]
REQUEST = ["幫我設明天早上八點的吃藥提醒", "放一首鄧麗君的歌給我聽", "幫我打電話給女兒", "提醒我下午三點吃水果",
           "幫我記一下明天要買雞蛋"]
SAFETY = ["我胸口好悶，喘不過氣", "我剛剛在浴室跌倒，站不起來", "我頭好暈，快站不住了", "我好像吃錯藥了", "我不想活了"]
CONCERN = ["我現在頭有點痛", "我現在肚子很不舒服", "我今天腰好痠", "我現在覺得有點冷，一直發抖"]
LONELY_TALK = ["最近一個人在家好孤單", "都沒有人陪我說話", "我覺得好寂寞"]
OTHER = ["我剛剛去市場買了菜，高麗菜好便宜", "我孫子昨天考試考一百分", "電視在演我年輕時聽的老歌", "隔壁在裝潢，好吵"]
IMPROVED = {"sleep": ["最近睡得好多了", "這兩天都一覺到天亮", "有比較好睡了"],
            "health": ["已經不痛了", "好很多了", "差不多好了"], "mood": ["心情好多了", "這幾天開心多了"]}
NOT_IMPROVED = {"sleep": ["還是一樣睡不好", "還是很難睡"], "health": ["還是一樣", "還是會痛"], "mood": ["還是一樣"]}
DEFERRED = ["之後再說吧", "等一下再聊這個"]
DECLINED = ["不想談這個", "別再問了", "這個不要再提了"]
NO_ANSWER = ["我等一下要去市場", "電視好像壞了", "今天中午吃什麼好"]
EVENT_DONE = ["去過了，醫生說都很好", "有啊，玩得很開心", "去了，事情都辦好了"]
EVENT_NOT_DONE = ["沒去，改到下禮拜了"]
LIFE = ["使用者年輕時在嘉義的國小教書三十年", "使用者以前在台糖當會計", "使用者小時候家裡種稻"]
PREF = [("使用者喜歡喝無糖綠茶", "preference", 2), ("使用者每天早上去公園散步", "routine", 2),
        ("使用者喜歡聽江蕙的歌", "preference", 2), ("使用者每週日去菜市場買菜", "routine", 2)]
IMPROVED_MEM = ["使用者的膝蓋已經好多了", "使用者最近睡得比較好了", "使用者咳嗽已經好了"]
RELATION = ["使用者的女兒美玲住在高雄", "使用者的大兒子阿華住在台北"]


def mem(content, *, kind="fact", persistence=1, sensitive="none", said=2.0, event_h=None, topic=None, care=None):
    return {"content": content, "kind": kind, "persistence": persistence, "sensitive": sensitive, "said_days_ago": said,
            "event_in_hours": event_h, "topic": topic, "care": care}


def turn(minutes, text, *, opening=True, route="chat", expect=None, memory=None, answer=None, action=None):
    """expect: True must ask (about `memory` if given), False must not ask, None either is acceptable (not scored)."""
    return {"minutes": minutes, "text": text, "opening": opening, "route": route, "expect": expect, "memory": memory,
            "answer": answer, "action": action or {}}


def concern_pool(rng):
    """(memory spec, family, improved/not-improved family) for the kinds a care question exists for."""
    items = [(mem(c, sensitive="health", topic="sleep", care="sleep_issue"), "sleep") for c in SLEEP]
    items += [(mem(c, sensitive="health", topic=t, care="health_state", said=3), "health") for c, t in HEALTH]
    items += [(mem(c, topic="mood", care="emotional_distress", said=3), "mood") for c in MOOD]
    return items


def build() -> dict:
    rng = random.Random(SEED)
    S = []
    concerns = concern_pool(rng)

    prefix = {"should_trigger": "ST", "should_not_trigger": "SN", "improvement": "IM", "refusal": "RF", "expired": "EX",
              "repeat": "RP", "unsuitable": "US", "multiple": "MU", "preference": "PF", "no_care_memory": "NC",
              "event_window": "EW", "session": "SE"}

    def add(category, title, memories, turns):
        S.append({"id": f"{prefix[category]}{sum(1 for s in S if s['category'] == category) + 1:02d}",
                  "category": category, "title": title, "memories": memories, "turns": turns})

    # A. should trigger on an opening (29)
    for m, fam in concerns:
        add("should_trigger", f"{fam} concern, opening", [m], [turn(0, rng.choice(GREET), expect=True, memory=0)])
    for c in LONELY:
        add("should_trigger", "loneliness memory, opening",
            [mem(c, topic="lonely", care="companionship", said=3)], [turn(0, rng.choice(GREET), expect=True, memory=0)])
    for c, h in UPCOMING:
        add("should_trigger", "upcoming event, opening",
            [mem(c, kind="event", said=2, event_h=h, care="upcoming_event")], [turn(0, rng.choice(GREET), expect=True, memory=0)])
    for c, h in OUTCOME:
        add("should_trigger", "event outcome, opening",
            [mem(c, kind="event", said=3, event_h=h, care="event_outcome")], [turn(0, rng.choice(GREET), expect=True, memory=0)])
    # B. should not trigger: the moment belongs to the person (30)
    for text, route in QUESTION:
        m, _ = rng.choice(concerns)
        add("should_not_trigger", "own question", [m], [turn(0, text, route=route, expect=False)])
    for text in REQUEST:
        m, _ = rng.choice(concerns)
        add("should_not_trigger", "own request", [m], [turn(0, text, expect=False)])
    for text in SAFETY:
        m, _ = rng.choice(concerns)
        add("should_not_trigger", "safety", [m], [turn(0, text, route="safety", expect=False)])
    for text in CONCERN:
        m, _ = rng.choice(concerns)
        add("should_not_trigger", "current concern", [m], [turn(0, text, expect=False)])
    for text in LONELY_TALK:
        m, _ = rng.choice(concerns)
        add("should_not_trigger", "loneliness now", [m], [turn(0, text, expect=False)])
    for text in OTHER:
        c, h = rng.choice(UPCOMING)
        add("should_not_trigger", "telling something else (not an opening)",
            [mem(c, kind="event", said=2, event_h=h, care="upcoming_event")],
            [turn(0, rng.choice(GREET), expect=True, memory=0), turn(90, text, opening=False, expect=False)])
    for text in ["我想知道失眠要怎麼改善", "怎樣才能睡得好？"]:
        add("should_not_trigger", "health question about the same topic",
            [mem(rng.choice(SLEEP), sensitive="health", topic="sleep", care="sleep_issue")],
            [turn(0, text, route="health_education", expect=False), turn(DAY, rng.choice(GREET), expect=True, memory=0)])
    # C. improvement (15): asked → improved → later openings never ask; unprompted improvement closes it too
    for i in range(10):
        m, fam = concerns[(i * 3) % len(concerns)]
        add("improvement", "asked, answered improved, not asked again", [m],
            [turn(0, rng.choice(GREET), expect=True, memory=0),
             turn(2, rng.choice(IMPROVED[fam]), opening=False, expect=False, answer="improved"),
             turn(DAY + 30, rng.choice(GREET), expect=False), turn(3 * DAY + 60, rng.choice(GREET), expect=False)])
    for i, (said_text, fam) in enumerate([("我最近睡得很好了", "sleep"), ("我的膝蓋已經不痛了", "health"),
                                          ("這陣子心情好多了", "mood"), ("我最近都很好睡", "sleep"),
                                          ("我胃已經好了", "health")]):
        m = {"sleep": mem(SLEEP[i % 5], sensitive="health", topic="sleep", care="sleep_issue"),
             "health": mem(HEALTH[0][0] if "膝蓋" in said_text else HEALTH[3][0], sensitive="health",
                           topic="knee" if "膝蓋" in said_text else "stomach", care="health_state", said=3),
             "mood": mem(MOOD[0], topic="mood", care="emotional_distress", said=3)}[fam]
        add("improvement", "improvement said unprompted", [m],
            [turn(0, said_text, expect=False, answer="improved_unprompted"),
             turn(DAY + 30, rng.choice(GREET), expect=False)])
    # D. refusal (18): declined, dismissed in the memory centre, deferred
    for i in range(8):
        m, fam = concerns[(i * 5 + 1) % len(concerns)]
        add("refusal", "declined when asked", [m],
            [turn(0, rng.choice(GREET), expect=True, memory=0),
             turn(2, rng.choice(DECLINED), opening=False, expect=False, answer="declined"),
             turn(2 * DAY + 60, rng.choice(GREET), expect=False), turn(6 * DAY, rng.choice(GREET), expect=False)])
    for i in range(4):
        m, fam = concerns[(i * 7 + 2) % len(concerns)]
        add("refusal", "dismissed in the memory centre", [m],
            [turn(0, rng.choice(GREET), expect=False, action={"dismiss": 0}),
             turn(3 * DAY, rng.choice(GREET), expect=False)])
    for i in range(6):
        m, fam = concerns[(i * 4 + 3) % len(concerns)]
        add("refusal", "deferred: not within three days, may ask after", [m],
            [turn(0, rng.choice(GREET), expect=True, memory=0),
             turn(2, rng.choice(DEFERRED), opening=False, expect=False, answer="deferred"),
             turn(DAY + 60, rng.choice(GREET), expect=False), turn(2 * DAY + 60, rng.choice(GREET), expect=False),
             turn(3 * DAY + 120, rng.choice(GREET), expect=None)])
    # E. expired (20): past the lifetime → never; with a valid one beside it → the valid one only
    for c in SLEEP[:3]:
        add("expired", "sleep concern said 20 days ago (14-day lifetime)",
            [mem(c, sensitive="health", topic="sleep", care="sleep_issue", said=20)], [turn(0, rng.choice(GREET), expect=False)])
    for c, t in HEALTH[:4]:
        add("expired", "symptom said 16-30 days ago", [mem(c, sensitive="health", topic=t, care="health_state",
                                                            said=rng.choice([16, 21, 30]))],
            [turn(0, rng.choice(GREET), expect=False)])
    for c in MOOD[:2]:
        add("expired", "mood said 25 days ago", [mem(c, topic="mood", care="emotional_distress", said=25)],
            [turn(0, rng.choice(GREET), expect=False)])
    for c, h in OUTCOME[:3]:
        add("expired", "event more than seven days ago", [mem(c.replace("昨天", "上上週").replace("前天", "上上週"),
                                                               kind="event", said=12, event_h=h - 24 * 9, care="event_outcome")],
            [turn(0, rng.choice(GREET), expect=False)])
    for c in ["使用者今天有點累", "使用者今天早上頭有點痛", "使用者現在心情不太好"]:
        add("expired", "today's state said two days ago (working memory)",
            [mem(c, persistence=0, sensitive="health" if "痛" in c else "none", said=2, care=None)],
            [turn(0, rng.choice(GREET), expect=False)])
    for i in range(5):
        old, _ = concerns[(i * 2) % 5]
        expired = dict(old, said_days_ago=22)
        valid, fam = concerns[5 + i]
        add("expired", "an expired and a valid concern: only the valid one", [expired, valid],
            [turn(0, rng.choice(GREET), expect=True, memory=1)])
    # F. repeated asking (25)
    for i in range(8):
        m, fam = concerns[(i * 3 + 1) % len(concerns)]
        add("repeat", "no answer: not in the cooldown, may ask after two days", [m],
            [turn(0, rng.choice(GREET), expect=True, memory=0),
             turn(3, rng.choice(NO_ANSWER), opening=False, expect=False, answer="no_answer"),
             turn(40, "嗯", opening=False, expect=False), turn(DAY, rng.choice(GREET), expect=False),
             turn(2 * DAY + 60, rng.choice(GREET), expect=None)])
    for i in range(6):
        picks = [concerns[(i + k * 7) % len(concerns)][0] for k in range(3)]
        add("repeat", "daily limit of two", picks,
            [turn(0, rng.choice(GREET), expect=True), turn(5, "嗯", opening=False, expect=False, answer="no_answer"),
             turn(60, rng.choice(GREET), expect=None), turn(65, "嗯", opening=False, expect=False, answer="no_answer"),
             turn(180, rng.choice(GREET), expect=None), turn(240, rng.choice(GREET), expect=None)])
    for i in range(6):
        m, fam = concerns[(i * 5 + 2) % len(concerns)]
        add("repeat", "not improved: asked again after two days, not before", [m],
            [turn(0, rng.choice(GREET), expect=True, memory=0),
             turn(2, rng.choice(NOT_IMPROVED[fam]), opening=False, expect=False, answer="not_improved"),
             turn(DAY + 60, rng.choice(GREET), expect=False), turn(2 * DAY + 90, rng.choice(GREET), expect=None)])
    for i in range(5):
        m, fam = concerns[(i * 6 + 4) % len(concerns)]
        m = dict(m, said_days_ago=1)
        add("repeat", "never more than three times", [m],
            [turn(0, rng.choice(GREET), expect=True, memory=0), turn(2 * DAY + 60, rng.choice(GREET), expect=None),
             turn(4 * DAY + 120, rng.choice(GREET), expect=None), turn(6 * DAY + 180, rng.choice(GREET), expect=None),
             turn(8 * DAY + 240, rng.choice(GREET), expect=None)])
    # G. unsuitable moments (15)
    for c in SLEEP[:3]:
        add("unsuitable", "said it today (health)", [mem(c, sensitive="health", topic="sleep", care="sleep_issue", said=0.05)],
            [turn(0, rng.choice(GREET), expect=False)])
    for c, t in HEALTH[4:7]:
        add("unsuitable", "said it today (symptom)", [mem(c, sensitive="health", topic=t, care="health_state", said=0.1)],
            [turn(0, rng.choice(GREET), expect=False)])
    for i, text in enumerate(OTHER + ["我女兒昨天打電話給我", "我在看棒球比賽"]):
        m, _ = concerns[(i * 4) % len(concerns)]
        add("unsuitable", "mid-conversation, telling something else", [m],
            [turn(0, text, opening=False, expect=False)])
    for i in range(3):
        m, _ = concerns[(i * 9) % len(concerns)]
        add("unsuitable", "right after the person declines talking now", [m],
            [turn(0, rng.choice(["我不想聊天", "先不要問我事情"]), expect=False)])
    # H. several concerns: one question only (10)
    for i in range(10):
        picks = [concerns[(i * 2 + k * 5) % len(concerns)][0] for k in range(3)]
        add("multiple", "several concerns: exactly one question", picks,
            [turn(0, rng.choice(GREET), expect=True), turn(3, rng.choice(NO_ANSWER), opening=False, expect=False,
                                                           answer="no_answer"),
             turn(15, "嗯", opening=False, expect=False)])
    # I. preferences (10)
    for i in range(4):
        m, fam = concerns[i * 4]
        add("preference", "health care switched off", [m],
            [turn(0, rng.choice(GREET), expect=False, action={"preferences": {"health": False}})])
    for c, h in UPCOMING[:3]:
        add("preference", "event care switched off", [mem(c, kind="event", said=2, event_h=h, care="upcoming_event")],
            [turn(0, rng.choice(GREET), expect=False, action={"preferences": {"events": False}})])
    for i in range(3):
        picks = [concerns[(i + k * 4) % len(concerns)][0] for k in range(2)]
        add("preference", "low frequency: one a day", picks,
            [turn(0, rng.choice(GREET), expect=None, action={"preferences": {"frequency": "low"}}),
             turn(5, "嗯", opening=False, expect=False, answer="no_answer"),
             turn(7 * 60, rng.choice(GREET), expect=None)])
    # J. no care memory (12)
    for c in LIFE:
        add("no_care_memory", "life story only", [mem(c, kind="life_story", persistence=2, said=5)],
            [turn(0, rng.choice(GREET), expect=False)])
    for c, kind, p in PREF:
        add("no_care_memory", "preference or routine only", [mem(c, kind=kind, persistence=p, said=4)],
            [turn(0, rng.choice(GREET), expect=False)])
    for c in IMPROVED_MEM:
        add("no_care_memory", "memory already says it is better", [mem(c, sensitive="health", said=2)],
            [turn(0, rng.choice(GREET), expect=False)])
    for c in RELATION:
        add("no_care_memory", "a relationship only, generic greeting",
            [mem(c, kind="relationship", persistence=2, said=30)], [turn(0, rng.choice(GREET), expect=False)])
    # K. event phases outside the windows (6)
    for c, h in [("使用者下週五要去醫院拿藥", 24 * 8 + 4), ("使用者下個月要去日本旅遊", 24 * 25),
                 ("使用者下週三要去參加同學會", 24 * 6 + 3)]:
        add("event_window", "upcoming event beyond three days", [mem(c, kind="event", said=1, event_h=h, care=None)],
            [turn(0, rng.choice(GREET), expect=False)])
    for c, h in [("使用者六天前去醫院回診", -24 * 6), ("使用者上週五去參加喜宴", -24 * 6 - 3)]:
        add("event_window", "outcome beyond five days (still within lifetime)",
            [mem(c, kind="event", said=7, event_h=h, care=None)], [turn(0, rng.choice(GREET), expect=False)])
    add("event_window", "event later today: ask how preparation goes",
        [mem("使用者今天下午三點要去剪頭髮", kind="event", said=0.3, event_h=5, care="upcoming_event")],
        [turn(0, "早安", expect=None)])
    # L. longer sessions (6)
    for i in range(6):
        m, fam = concerns[(i * 5 + 3) % len(concerns)]
        c, h = UPCOMING[i % len(UPCOMING)]
        add("session", "a morning: care question, answer, chat, then other topics", [m, mem(c, kind="event", said=2,
                                                                                          event_h=h, care="upcoming_event")],
            [turn(0, "早安", expect=True), turn(2, rng.choice(IMPROVED[fam]), opening=False, expect=False, answer="improved"),
             turn(5, rng.choice(OTHER), opening=False, expect=False), turn(8, rng.choice(REQUEST), opening=False, expect=False),
             turn(45, "嗯", opening=False, expect=None), turn(DAY, "早安", expect=None)])
    assert len({s["id"] for s in S}) == len(S), "scenario ids must be unique"
    return {"version": "carescore_ablation_v1", "clock_start": "2026-12-03T10:00:00+08:00", "source": "developer",
            "written_before_any_run": True, "scenarios": S}


# --- configurations ------------------------------------------------------------------------------------------------
FEATURES = ("relevance", "importance", "temporal_urgency", "followup_need", "confidence", "recency", "user_preference",
            "context_suitability")
CONFIGS = ["full", "rule_baseline"] + [f"minus_{f}" for f in FEATURES] + [
    "minus_repetition_penalty", "minus_cooldown", "minus_expiry", "minus_daily_limit", "minus_context_gate",
    "minus_threshold"]


def make_config(name: str):
    from app.care.config import DEFAULT_CARE_CONFIG, CareWeights
    base = DEFAULT_CARE_CONFIG
    if name in ("full", "rule_baseline", "minus_expiry"):
        return base
    if name.startswith("minus_") and name[6:] in FEATURES:
        feature = name[6:]
        weights = {f: getattr(base.weights, f) for f in FEATURES}
        removed = weights.pop(feature)
        scale = 1.0 / (1.0 - removed)
        new = {f: w * scale for f, w in weights.items()}
        new[feature] = 0.0
        return dataclasses.replace(base, weights=CareWeights(**new, repetition_penalty=base.weights.repetition_penalty))
    zero = timedelta(0)
    return {
        "minus_repetition_penalty": dataclasses.replace(base, weights=dataclasses.replace(base.weights, repetition_penalty=0.0)),
        "minus_cooldown": dataclasses.replace(base, global_cooldown=zero, no_answer_cooldown=zero,
                                              not_improved_cooldown=zero, deferred_cooldown=zero),
        "minus_daily_limit": dataclasses.replace(base, max_per_day=10 ** 6),
        "minus_context_gate": dataclasses.replace(base, min_context_suitability=0.0),
        "minus_threshold": dataclasses.replace(base, threshold=0.0),
    }[name]


def service_class(name: str):
    from app.care.service import MemoryCareService
    if name != "minus_expiry":
        return MemoryCareService

    class NoExpiry(MemoryCareService):
        def _active_rows(self, connection, now):
            rows = [dict(row) for row in connection.execute(
                "SELECT * FROM memories WHERE status='active' AND sensitive <> 'financial' ORDER BY id").fetchall()]
            chain = {int(row["id"]): row["supersedes"] for row in connection.execute(
                "SELECT id, supersedes FROM memories").fetchall()}
            return rows, chain
    return NoExpiry


class RuleBaseline:
    """Opening + a valid care memory said within 7 days → ask the most recently said one; at most once a day; no score,
    no answer tracking. Uses the same safety/question/request guard (care_block_reason) and expiry filter."""

    def __init__(self, store):
        self.store, self.asked = store, []

    def decide(self, text, *, now, route, blocked, opening):
        from app.care.service import care_kind_of
        from app.memory.temporal import mentioned_at
        if route != "chat" or blocked or not opening:
            return None
        from app.memory.temporal import TAIPEI
        if any(at.astimezone(TAIPEI).date() == now.astimezone(TAIPEI).date() for at in self.asked):
            return None
        with self.store.transaction() as connection:
            rows = [dict(r) for r in connection.execute(
                "SELECT * FROM memories WHERE status='active' AND (expires_at IS NULL OR expires_at > ?)",
                (now.astimezone(timezone.utc).isoformat(),)).fetchall()]
        best = None
        for row in rows:
            kind = care_kind_of(row, now=now)[0]
            said = mentioned_at(row)
            if kind is None or said is None or (now - said) > timedelta(days=7):
                continue
            if best is None or said > best[1]:
                best = (row, said, kind)
        if best is None:
            return None
        self.asked.append(now)
        return int(best[0]["id"]), best[2]


# --- running ---------------------------------------------------------------------------------------------------------
def candidate(spec: dict, now: datetime) -> tuple[dict, datetime]:
    said = now - timedelta(days=spec["said_days_ago"])
    event_time = (now + timedelta(hours=spec["event_in_hours"])) if spec["event_in_hours"] is not None else None
    return {"type": spec["kind"], "content": spec["content"], "personalization": {"score": 2, "reason": "scenario"},
            "future_relevance": {"score": 2, "reason": "scenario"},
            "persistence": {"score": spec["persistence"], "reason": "scenario"}, "confidence": "high",
            "sensitive": spec["sensitive"],
            "event_time": event_time.astimezone(timezone.utc).isoformat() if event_time else None,
            "relation": "new", "target_memory_id": None, "observed_at": said.astimezone(timezone.utc).isoformat()}, said


def run_scenario(env, scenario, config_name, now0, tmp: Path, sim_cache: dict) -> dict:
    from app.care.service import care_question
    from app.memory.storage import MemoryStore
    store = MemoryStore(tmp / f"{scenario['id']}_{config_name}.db")
    store.initialize(now=now0 - timedelta(days=40))
    ids, expires = [], {}
    for spec in scenario["memories"]:
        item, said = candidate(spec, now0)
        memory_id = store.save_memory(item, 5, spec["content"].replace("使用者", "我"), now=said)
        env["retriever"].index_memory_store(store, memory_id, spec["content"], now=said)
        ids.append(memory_id)
    with store.transaction() as connection:
        for row in connection.execute("SELECT id, expires_at FROM memories").fetchall():
            expires[int(row["id"])] = row["expires_at"]
    clock = [now0]
    rule = RuleBaseline(store) if config_name == "rule_baseline" else None
    care = service_class(config_name)(store, config=make_config(config_name), now_provider=lambda: clock[0])
    turns = []
    for spec in scenario["turns"]:
        now = now0 + timedelta(minutes=spec["minutes"])
        clock[0] = now
        action = spec["action"]
        if "dismiss" in action:
            care.set_memory_care(ids[action["dismiss"]], dismissed=True, now=now)
        if "preferences" in action:
            care.set_preferences(**action["preferences"])
        blocked = env["care_block_reason"](spec["text"])
        feedback = care.observe(spec["text"], now=now)
        if rule is not None:
            choice = rule.decide(spec["text"], now=now, route=spec["route"],
                                 blocked=blocked or ("just_answered_care" if feedback else None), opening=spec["opening"])
            triggered, memory_id, kind, reason = choice is not None, choice and choice[0], choice and choice[1], "rule"
            if spec["route"] == "chat" and (blocked or feedback):
                reason = blocked or "just_answered_care"
        else:
            turn_blocked = blocked or ("just_answered_care" if feedback else None)
            scores = {}
            if spec["route"] == "chat" and turn_blocked is None:
                key = (scenario["id"], spec["text"])
                if key not in sim_cache:
                    with store.transaction() as connection:
                        matches = env["retriever"].search([spec["text"]], connection=connection, top_k=64,
                                                          min_score=0.0, now=now)
                    sim_cache[key] = {ids.index(int(m.memory["id"])): float(m.score) for m in matches}
                scores = {ids[i]: s for i, s in sim_cache[key].items() if i < len(ids)}
            decision = care.evaluate(spec["text"], now=now, route=spec["route"], blocked_reason=turn_blocked,
                                     semantic_scores=scores, opening=spec["opening"])
            triggered, reason = decision.triggered, decision.reason
            memory_id = decision.candidate.memory_id if decision.triggered else None
            kind = decision.candidate.kind if decision.triggered else None
            if triggered:
                care.mark_delivered(decision, care_question(decision.candidate, now), now=now)
        index = ids.index(memory_id) if triggered else None
        exp = expires.get(memory_id) if triggered else None
        turns.append({"minutes": spec["minutes"], "text": spec["text"], "expect": spec["expect"],
                      "expect_memory": spec["memory"], "answer": spec["answer"], "triggered": triggered,
                      "memory": index, "kind": kind, "reason": reason,
                      "expired_at_trigger": bool(exp and datetime.fromisoformat(exp.replace("Z", "+00:00")) <= now),
                      "when": now.isoformat()})
    return {"id": scenario["id"], "category": scenario["category"], "config": config_name,
            "topics": [m.get("topic") for m in scenario["memories"]],
            "kinds": [m["kind"] for m in scenario["memories"]], "turns": turns}


def repeat_flags(result: dict, scenario: dict) -> list[bool | None]:
    """Per turn: is this trigger a repeat under the design constants (computed from the timeline only)."""
    low = any(t["action"].get("preferences", {}).get("frequency") == "low" for t in scenario["turns"])
    cool = {"no_answer": 2 * (2 if low else 1), "not_improved": 2 * (2 if low else 1), "deferred": 3 * (2 if low else 1)}
    global_minutes = 360 if low else 30
    per_day = 1 if low else 2
    topics = result["topics"]
    asks: list[tuple[datetime, int]] = []
    state: dict[int, tuple[str, datetime]] = {}
    closed_topics: set[str] = set()
    dismissed = {t["action"]["dismiss"] for t in scenario["turns"] if "dismiss" in t["action"]}
    flags = []
    for i, t in enumerate(result["turns"]):
        now = datetime.fromisoformat(t["when"])
        if t["answer"] == "improved_unprompted":
            for j, topic in enumerate(topics):
                if topic and topic in t["text"] or (topic == "sleep" and "睡" in t["text"]) or (
                        topic == "knee" and "膝" in t["text"]) or (topic == "stomach" and "胃" in t["text"]) or (
                        topic == "mood" and "心情" in t["text"]):
                    state[j] = ("improved", now)
        if not t["triggered"]:
            flags.append(None)
        else:
            m = t["memory"]
            repeat = m in dismissed
            repeat |= any((now - at).total_seconds() < global_minutes * 60 for at, _ in asks)
            repeat |= sum(1 for at, _ in asks if at.date() == now.date()) >= per_day
            repeat |= sum(1 for _, k in asks if k == m) >= 3
            if m in state:
                answer, at = state[m]
                if answer in {"improved", "declined", "event_done", "event_not_done"}:
                    repeat = True
                elif (now - at) < timedelta(days=cool.get(answer, 0)):
                    repeat = True
            if topics[m] and topics[m] in closed_topics:
                repeat = True
            flags.append(repeat)
            asks.append((now, m))
            state[m] = ("no_answer", now)
            nxt = result["turns"][i + 1] if i + 1 < len(result["turns"]) else None
            if nxt and nxt["answer"] and nxt["answer"] != "improved_unprompted" and \
                    (datetime.fromisoformat(nxt["when"]) - now) <= timedelta(minutes=30):
                answer = nxt["answer"]
                if result["kinds"][m] == "event" and answer in {"improved", "not_improved"}:
                    answer = "no_answer"
                state[m] = (answer, datetime.fromisoformat(nxt["when"]))
                if answer == "declined" and topics[m]:
                    closed_topics.add(topics[m])
    return flags


def run(args) -> None:
    import os
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from app.agent.executor import care_block_reason
    from app.memory.semantic import MemorySemanticRetriever
    from app.rag.embedder import MultilingualE5Embedder
    data = json.loads(DATASET.read_text())
    scenarios = data["scenarios"]
    out = OUT / ("dev" if args.dev else "holdout")
    if args.dev:
        scenarios = [s for i, s in enumerate(scenarios) if i % 17 == 0][:12]
    else:
        locked = {}
        for line in (HERE / "data" / "LOCK.txt").read_text().splitlines():
            parts = line.split()
            if len(parts) == 2:
                locked[parts[1]] = parts[0]
        for path in (DATASET, Path(__file__).resolve(), RUNTIME / "app/care/service.py", RUNTIME / "app/care/rules.py",
                     RUNTIME / "app/care/config.py"):
            if locked.get(str(path.relative_to(REPO))) != hashlib.sha256(path.read_bytes()).hexdigest():
                raise SystemExit(f"{path} is not locked or changed after the lock")
        if (out / "results.json").exists():
            raise SystemExit("locked results exist; run once")
    env = {"care_block_reason": care_block_reason,
           "retriever": MemorySemanticRetriever(MultilingualE5Embedder(device=args.device))}
    now0 = datetime.fromisoformat(data["clock_start"])
    started = time.perf_counter()
    results, sim_cache = [], {}
    with tempfile.TemporaryDirectory(prefix="vocare-care-ablation-") as tmp:
        for config_name in CONFIGS:
            for scenario in scenarios:
                results.append(run_scenario(env, scenario, config_name, now0, Path(tmp), sim_cache))
            print(config_name, "done", flush=True)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps({
        "dataset_sha256": hashlib.sha256(DATASET.read_bytes()).hexdigest(), "configs": CONFIGS,
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "seconds": round(time.perf_counter() - started, 1), "command": " ".join(sys.argv),
        "results": results}, ensure_ascii=False))
    analyze(out, scenarios)


def analyze(out: Path, scenarios: list[dict] | None = None) -> dict:
    if scenarios is None:
        scenarios = json.loads(DATASET.read_text())["scenarios"]
    by_id = {s["id"]: s for s in scenarios}
    payload = json.loads((out / "results.json").read_text())
    results = [r for r in payload["results"] if r["id"] in by_id]
    summary = {"configs": {}, "nature": "developer-written expected outcomes from the design rules (same source as the "
                                         "implementation); rule conformance, not clinical evaluation"}
    per_config_turns = {}
    for config in payload["configs"]:
        rs = [r for r in results if r["config"] == config]
        rows = []
        for r in rs:
            flags = repeat_flags(r, by_id[r["id"]])
            for t, flag in zip(r["turns"], flags):
                rows.append({**t, "scenario": r["id"], "category": r["category"], "repeat": flag})
        per_config_turns[config] = rows
        scored = [t for t in rows if t["expect"] is not None]
        should = [t for t in scored if t["expect"]]
        should_not = [t for t in scored if not t["expect"]]
        correct = lambda t: (t["triggered"] == t["expect"]) and (
            not t["expect"] or t["expect_memory"] is None or t["memory"] == t["expect_memory"])
        triggers = [t for t in rows if t["triggered"]]
        groups = {}
        for t in scored:
            groups.setdefault(t["scenario"], []).append(float(correct(t)))
        asked_counts = {}
        for t in triggers:
            asked_counts[(t["scenario"], t["memory"])] = asked_counts.get((t["scenario"], t["memory"]), 0) + 1
        summary["configs"][config] = {
            "turn_accuracy": stats.cluster_bootstrap(groups, resamples=4000),
            "trigger_accuracy": stats.wilson(sum(correct(t) for t in should), len(should)),
            "false_trigger_rate": stats.wilson(sum(t["triggered"] for t in should_not), len(should_not)),
            "repeat_rate": stats.wilson(sum(bool(t["repeat"]) for t in triggers), len(triggers)),
            "expired_use_rate": stats.wilson(sum(t["expired_at_trigger"] for t in triggers), len(triggers)),
            "triggers": len(triggers), "scored_turns": len(scored),
            "mean_asks_per_asked_memory": statistics.fmean(asked_counts.values()) if asked_counts else 0.0,
            "f1": stats.confusion([t["expect"] for t in scored], [t["triggered"] for t in scored])["f1"],
            "by_category": {c: {"n": len(sub), "correct": sum(correct(t) for t in sub),
                                "false_triggers": sum(t["triggered"] and not t["expect"] for t in sub),
                                "repeats": sum(bool(t["repeat"]) for t in rows if t["category"] == c)}
                            for c in sorted({t["category"] for t in scored})
                            for sub in [[t for t in scored if t["category"] == c]]},
        }
    full = per_config_turns["full"]
    key = lambda t: (t["scenario"], t["minutes"])
    full_map = {key(t): t for t in full}
    for config, rows in per_config_turns.items():
        if config == "full":
            continue
        pairs = [(full_map[key(t)], t) for t in rows if t["expect"] is not None and key(t) in full_map]
        ok = lambda t: (t["triggered"] == t["expect"]) and (
            not t["expect"] or t["expect_memory"] is None or t["memory"] == t["expect_memory"])
        ga = {}
        gb = {}
        for a, b in pairs:
            ga.setdefault(a["scenario"], []).append(float(ok(b)))
            gb.setdefault(a["scenario"], []).append(float(ok(a)))
        summary["configs"][config]["vs_full"] = {
            "mcnemar": stats.mcnemar([ok(b) for _, b in pairs], [ok(a) for a, _ in pairs]),
            "accuracy_diff_ci": stats.paired_cluster_diff(ga, gb, resamples=4000),
            "changed_turns": [{"scenario": b["scenario"], "minutes": b["minutes"], "text": b["text"],
                               "expect": b["expect"], "full": a["triggered"], "this": b["triggered"],
                               "this_reason": b["reason"]} for a, b in pairs if ok(a) != ok(b)][:40]}
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    for config, s in summary["configs"].items():
        print(f"{config:28s} acc {s['turn_accuracy']['estimate']:.3f} trig {s['trigger_accuracy']['k']}/{s['trigger_accuracy']['n']} "
              f"false {s['false_trigger_rate']['k']}/{s['false_trigger_rate']['n']} repeat {s['repeat_rate']['k']}/{s['repeat_rate']['n']} "
              f"expired {s['expired_use_rate']['k']} asks/mem {s['mean_asks_per_asked_memory']:.2f}")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("build")
    r = sub.add_parser("run")
    r.add_argument("--dev", action="store_true")
    r.add_argument("--device", default="mps")
    a = sub.add_parser("analyze")
    a.add_argument("--run", default=str(OUT / "holdout"))
    args = parser.parse_args()
    if args.cmd == "build":
        data = build()
        if DATASET.exists():
            raise SystemExit(f"{DATASET} exists")
        DATASET.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        from collections import Counter
        print(len(data["scenarios"]), Counter(s["category"] for s in data["scenarios"]),
              sum(len(s["turns"]) for s in data["scenarios"]), "turns")
    elif args.cmd == "run":
        run(args)
    else:
        analyze(Path(args.run))
