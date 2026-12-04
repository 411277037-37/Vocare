"""Feature-specific recent weighting and confirmation on new fictional timelines."""
from collections import Counter
from datetime import timedelta
from itertools import product
import re
from statistics import median

from experiments.persona_adaptation import offline_adaptation as base
from experiments.persona_adaptation.fixtures import PERSONAS

WORDS = {
    "development": (
        ("先歇會兒，這事留到吃完晚飯再慢慢講。", "嗯，知道了。", "這場雨像是專程等我拿傘才停。", "先講哪一段出問題。", "欸真的耶，這樣好玩多了！😊", "都整理好了，放著就行。"),
        ("原來如此，慢慢說喔，我想知道後來怎麼樣。😊", "哇，這事居然還有後續！"),
        ("讓我安靜一下，今天實在沒心情。", "好啦，先不要一直提。"),
    ),
    "validation": (
        ("覺得累就坐一下，等舒服些再把剛才那段接下去。", "行，明白。", "這杯茶濃得好像自己也想上班。", "把要緊的部分先說。", "哈囉，這個也太可愛啦！😄", "可以，先記著。"),
        ("太有意思啦，那後頭發生什麼事呀？🙂", "這樣喔，光聽你說就很有畫面！"),
        ("今天聽夠了，改天再談。", "這件事到此為止好嗎。"),
    ),
    "sealed": (
        ("先吃點東西墊胃，等有精神了再聊後來發生的事。", "好，了解。", "電風扇一開就搶到發言權，誰都插不上話。", "說清楚重點就可以。", "嘿嘿，聽起來熱鬧得很耶！🌻", "有空再接著看。"),
        ("咦，這還真有意思耶，接下來呢？😊", "嗯哼，這樣講就很清楚啦！"),
        ("先停一下，現在真的不想聽。", "夠了啦，讓我清靜一會兒。"),
    ),
}
SCENARIOS = (*base.SCENARIOS, "sparse")
CHANGES = {**base.CHANGE, "sparse": ("reply", "typing")}
GRID = [{"language": lang, "behavior": behavior, "minimum": minimum, "persist": persist}
        for lang, behavior, minimum, persist in product((.2, .4), (.65, .8), (6, 10), (3, 5))]
HARM = re.compile(r"廢物|蠢貨|閉嘴|去死|打死你|弄死你|白痴|白癡|揍你")
LANGUAGE = {"address", "terms", "emoji", "punctuation", "particles"}
NUMERIC = {"length", "reply", "estimated_reply", "typing"}


def create_thread(split, persona, scenario):
    rows, change, count = base.thread(split, persona, "stable")
    neutral, warm, mood = WORDS[split]
    number = list(PERSONAS).index(persona)
    address = PERSONAS[persona][0]
    position = list(WORDS).index(split)
    for day in range(count):
        fraction = min(1, max(0, (day - change + 1) / 7))
        for i, row in enumerate(rows[day * 4:day * 4 + 4]):
            shift = 2 * day if scenario == "sparse" else 35 if scenario == "gap" and day >= change else 0
            hours = 7 + position if scenario == "typing_hours" and day >= change + 6 else 0
            row.created_at += timedelta(days=shift, hours=hours)
            if row.sender_role != "family":
                row.content = ("巷口換了新招牌，差點沒認出來。" if i == 0 else "下次經過再仔細看看。")
                continue
            # Distinct Mandarin cohorts per split, with authored transient and durable changes.
            text = neutral[number] if i == 1 else ("嗯，這樣就好。" if day % 2 else "這句我有聽進去。")
            if scenario in ("warm", "gap"):
                text = warm[(i + day) % 2] if day >= change else ("好。" if i == 1 else "嗯，知道。")
            if scenario == "brief":
                text = ("好，明白。" if day >= change else
                        neutral[position * 2] + "有些細節可以分兩段講，我會比較容易了解你的意思。")
            if scenario == "mood" and change <= day < change + 3:
                text = mood[(i + day) % 2]
                if i == 1 and day == change:
                    text = "閉嘴，蠢貨。"
            if scenario == "noise" and day in (change, change + 1):
                if i == 1:
                    row.source = ("template", "ai_generated")[day - change]
                else:
                    text = "那張海報上所有字我都複製過來了。" * 6
                    row.input_method = "paste"
            row.content = f"{address}，{text}" if i == 1 else text
            if scenario in ("typing_hours", "sparse"):
                speed = 82 + position * 13 + fraction * (70 + position * 10)
                row.input_duration_ms = max(1000, round(len(row.content) * 60000 / speed))
            if scenario in ("reply", "sparse"):
                row.created_at += timedelta(seconds=fraction * (145 + position * 25))
            if row.input_duration_ms:
                row.input_started_at = row.created_at - timedelta(milliseconds=row.input_duration_ms + 300)
    return rows, change, count


def annotate(rows, permitted=True):
    pair = rows[0].senior_id, rows[0].family_member_id
    full = base.observations(rows, pair, authorized=permitted, timing_allowed=True)
    # No hostile observation enters either language component. Keep actual
    # adjacency in production extraction and preserve independent behavior.
    admissible = {row.created_at for row in rows if row.sender_role == "family" and not HARM.search(row.content)}
    return [(stamp, {**item, "safe_language": stamp in admissible}) for stamp, item in full]


def m4(data, params):
    if len(data) < 5:
        return {}
    now = data[-1][0]
    recent = [row for row in data if (now - row[0]).days < 12]
    clean = [row for row in data if row[1]["safe_language"]]
    clean_recent = [row for row in recent if row[1]["safe_language"]]
    boundary = now - timedelta(days=12)
    prior = [row for row in clean if row[0] < boundary]
    anchor = base.profile(prior)
    recent_profile = base.profile(clean_recent)
    # Require repeated evidence on distinct interaction dates, measured
    # against the long-term vocabulary prior. A lone spike cannot open the gate.
    daily = {}
    for stamp, item in clean_recent:
        daily.setdefault(stamp.astimezone(base.ca.TZ).date(), []).append(item)
    # Group both turns of one local chat day for confirmation.
    anchor_terms = set(anchor.get("terms", {}))
    distinct = [sum(not bool(item["terms"] & anchor_terms) or
                    len(item["terms"] - anchor_terms) / max(1, len(item["terms"])) >= .7 for item in items)
                >= len(items) / 2 for items in daily.values()]
    persisted = (len(clean_recent) >= params["minimum"] and anchor and recent_profile
                 and len(distinct) >= params["persist"] and all(distinct[-params["persist"]:])
                 and base.errors(recent_profile, anchor)["terms"] >= .35)
    lang_alpha = params["language"] if persisted else .05
    behavior_alpha = params["behavior"]
    selection = lambda alpha: {"window": 12, "alpha": alpha}
    language = base.profile(clean, "M3", selection(lang_alpha)) if len(clean_recent) >= params["minimum"] else base.profile(clean)
    behavior = base.profile(data, "M3", selection(behavior_alpha))
    fallback = base.profile(data)
    for key in (*NUMERIC, "hours"):
        local = sum((item[key] is not None) if key in NUMERIC else bool(item[key]) for _, item in recent)
        if local < params["minimum"]:
            behavior[key] = fallback[key]
    return {**behavior, **{key: language.get(key, {} if key != "emoji" else 0) for key in LANGUAGE},
            "low_recent_confidence": [key for key in (*sorted(NUMERIC), "hours")
                                     if sum(bool(item[key]) for _, item in recent) < params["minimum"]] +
            (list(sorted(LANGUAGE)) if len(clean_recent) < params["minimum"] else [])}


def traces(split):
    for persona in PERSONAS:
        for scenario in SCENARIOS:
            rows, change, count = create_thread(split, persona, scenario)
            points = [annotate(rows[:4 * day]) for day in range(1, count + 1)]
            before = base.profile(points[change - 1])
            after = base.profile(points[-1][-24:]) if scenario in CHANGES else before
            yield persona, scenario, points[:-12], change, before, after


def long_intervals(split):
    """Explicit long links plus adjacent no-link cases (never infer across the session boundary)."""
    durations = [3600, 14400, 86400, 604800]
    rows, _, _ = create_thread(split, "gentle", "stable")
    samples = []
    for index, seconds in enumerate(durations):
        a, b = rows[index * 4:index * 4 + 2]
        b.created_at = a.created_at + timedelta(seconds=seconds)
        b.reply_to_message_id = a.id
        linked = annotate([a, b])[0][1]["reply"]
        b.reply_to_message_id = None
        unlinked = annotate([a, b])[0][1]["estimated_reply"]
        samples.append({"ground_truth_seconds": seconds, "linked_seconds": linked, "unlinked_seconds": unlinked})
    return samples


def evaluate(data, method, params):
    import math
    results = []
    for persona, scenario, points, change, before, after in data:
        estimated = [(m4(day, params) if method == "M4" else base.profile(day, method, params)) for day in points]
        end = [base.errors(current, after) for current in estimated]
        shift = base.errors(before, after)
        speeds = {}
        for key in CHANGES.get(scenario, ()):
            if shift.get(key, 0) > .0001:
                speeds[key] = next((i - change + 1 for i in range(change, len(end) - 2)
                                    if all(e.get(key, math.inf) <= shift[key] * .25 for e in end[i:i+3])), None)
        width = {"mood": 3, "noise": 2}.get(scenario, 0)
        peak = {key: max(row[key] for row in end[change:change+width] if key in row)
                for key in base.KEYS if width and any(key in row for row in end[change:change+width])}
        results.append({"persona": persona, "scenario": scenario, "latency": speeds, "peak": peak,
                        "end_error": base.median_metrics(end[-5:]),
                        "recent_low_confidence": estimated[-1].get("low_recent_confidence", [])})
    return results


def summarize(rows):
    behavior = [v for row in rows for k, v in row["latency"].items() if k in NUMERIC | {"hours"}]
    hits = [v for v in behavior if v is not None]
    return {"mood_terms": median(row["peak"]["terms"] for row in rows if row["scenario"] == "mood"),
            "mood_particles": median(row["peak"]["particles"] for row in rows if row["scenario"] == "mood"),
            "noise_terms": median(row["peak"]["terms"] for row in rows if row["scenario"] == "noise"),
            "behavior_hits": len(hits), "behavior_trials": len(behavior),
            "behavior_latency": median(hits) if hits else None,
            "stable_error": base.median_metrics([row["end_error"] for row in rows if row["scenario"] == "stable"]),
            "by_scenario": {s: base.median_metrics([row["end_error"] for row in rows if row["scenario"] == s])
                            for s in SCENARIOS}}
