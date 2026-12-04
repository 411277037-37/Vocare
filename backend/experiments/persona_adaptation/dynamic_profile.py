"""Session-balanced dynamic profile, evaluated only on fictional conversations."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from itertools import product
import re
from statistics import median

from app import conversation_analysis as ca
from app.models import Message
from experiments.persona_adaptation import offline_adaptation as base
from experiments.persona_adaptation.fixtures import PERSONAS

VERSION = "round4-dynamic-v2"
FREQUENCIES = (0.25, 1, 3, 7)
SCENARIOS = ("fixed", "one_off", "emerging", "replacement", "mood", "topic", "burst",
             "gap", "routine", "insufficient", "slow_emerging", "device")
LEXICON = {
    "development": ("先喝口水", "慢慢講吧", "聽來真妙", "你說重點", "有夠逗趣", "留著再談",
                    "說來聽聽", "還有後續", "不必再說", "天氣悶熱"),
    "validation": ("歇一會兒", "話留明早", "也太好笑", "有話直說", "妙得很呀", "回頭再提",
                   "接著聊吧", "後來如何", "先到這兒", "屋裡好靜"),
    "sealed": ("坐下再聊", "簡單講就", "這下有戲", "挑重點講", "真有意思", "先擱著吧",
               "再說一段", "接下來呢", "不用多講", "聽了心煩"),
}
HARM = re.compile(r"閉嘴|蠢貨|廢物|去死|打死你|揍你|不照做.{0,8}(?:別認我|不理你)|都是你害的")
BASELINES = {"M0": {}, "M1": {"window": 20}, "M2": {"half_life": 7}, "M3": {"window": 10, "alpha": .75}}
GRID = [{"language_max": l, "behavior_max": b, "min_messages": n, "min_sessions": s, "persist": p}
        for (l, b), (n, s, p) in product(((.60, .8), (.78, .90), (.72, .85)), ((4, 3, 2), (6, 4, 3), (8, 5, 4)))]
LANGUAGE = ("address", "terms", "particles", "punctuation", "emoji", "phrases", "humor_markers")
NUMERIC = ("length", "reply", "estimated_reply", "typing")
BEHAVIOR = (*NUMERIC, "hours", "chat_gap_hours")
CONTEXTS = ("casual", "emotional", "life_update")


def make_trace(split, persona, scenario):
    sid = list(LEXICON).index(split)
    person = list(PERSONAS).index(persona)
    kind = SCENARIOS.index(scenario)
    words = LEXICON[split]
    old, new, alternate, shock = words[person], *words[6:9]
    address = PERSONAS[persona][0]
    topic_shock = words[9]
    frequency = FREQUENCIES[(person + kind) % 4]
    if scenario in {"slow_emerging", "burst"}:
        frequency = 7 if person % 2 else 3
    change, count = 14 + sid, 36 + sid
    begin = datetime(2025, 1, 4 + sid, 8, tzinfo=timezone.utc)
    pair = (30000 + sid * 1000 + kind * 10 + person, 31000 + person)
    rows, metadata, checkpoints = [], {}, []
    for session in range(count):
        i = session - change
        context = CONTEXTS[session % len(CONTEXTS)]
        day = session * frequency
        if i >= 0 and scenario in {"gap", "insufficient"}:
            day += 45 + sid * 10
        if i > 0 and scenario == "routine":
            day -= i * frequency * .45
        hour_shift = 7 + sid if i >= 0 and scenario == "routine" else 0
        stamp = begin + timedelta(days=day, hours=hour_shift)
        # The lasting evaluation regime is separate from the observed stream.
        response_delay = 24 + person * 11 + session % 3
        if i >= 0 and scenario == "routine":
            response_delay += min(6, i + 1) * (16 + sid * 3)
        id = pair[0] * 10000 + len(rows)
        inbound = ("早晨經過巷口，碰見熟面孔。", "下雨以後院子突然安靜了。", "玻璃窗映出很淡的雲。")[sid]
        rows.append(Message(id=id, senior_id=pair[0], family_member_id=pair[1], source="human",
                            sender_role="senior", content=inbound, created_at=stamp))
        size = 24 if scenario == "burst" and i == 0 else 2
        for j in range(size):
            phrase = old
            if scenario in {"emerging", "slow_emerging"} and i >= 0 and j == 0:
                phrase = new
            if scenario == "replacement" and i >= 0 and (i >= 6 or (i + j) % 3 < min(3, 1 + i // 2)):
                phrase = new
            if scenario in {"one_off", "burst"} and i == 0:
                phrase = new
            if scenario == "mood" and 0 <= i < 3:
                phrase = shock if j == 0 else ("閉嘴，蠢貨。" if i == 1 else topic_shock)
            if scenario == "topic" and context == "emotional":
                phrase = alternate
            if scenario == "gap" and i >= 0:
                phrase = new if j == 0 else old
            humor = ("😂" if person == 2 and context != "emotional" else "")
            ending = (("，後頭那一段可以留著慢慢聊。", "，等我們都有空再細說經過。",
                       "，其中幾處細節想找時間再聽聽。")[sid] if scenario == "routine" and i >= 0 else "。")
            content = (address + "，" if j == 0 else "") + phrase + ending + humor
            method = "keyboard" if j == 0 else ("paste", "voice", "unknown")[session % 3]
            device = "usual"
            if scenario == "device" and i >= 0:
                method = ("keyboard", "voice", "paste")[session % 3]
                device = "alternate" if i < 5 else "usual"
            speed = 95 + person * 4
            if scenario == "routine" and i >= 0:
                speed += min(6, i + 1) * 12
            if device == "alternate":
                speed *= 2.5
            at = stamp + timedelta(seconds=response_delay + j * 2)
            row_id = id + j + 1
            source = "template" if scenario == "burst" and i == 0 and j == size - 1 else "human"
            rows.append(Message(id=row_id, senior_id=pair[0], family_member_id=pair[1], source=source,
                                sender_role="family", content=content, created_at=at,
                                reply_to_message_id=id if j == 0 and session % 4 else None,
                                input_method=method, input_duration_ms=max(1000, round(len(content)*60000 / speed))))
            metadata[at] = (session, context, device, content, day)
        checkpoints.append(len(rows))
    return rows, metadata, checkpoints, pair, change, old, new, alternate, frequency


def extract(rows, metadata, pair, *, authorized=True, timing=True):
    extracted = []
    last_session, last_day = None, None
    for stamp, row in base.observations(rows, pair, authorized=authorized, timing_allowed=timing):
        session, context, device, content, day = metadata[stamp]
        gap = (day - last_day) * 24 if last_day is not None and last_session != session else None
        last_session, last_day = session, day
        row.update(session=session, context=context, safe=not HARM.search(content),
                   trusted_typing=device == "usual", phrases=set(ca.terms(content, 4)),
                   humor_markers=set(re.findall(r"[😂🤣]|(?:吐槽|有戲|逗趣)", content)),
                   chat_gap_hours=gap)
        extracted.append((stamp, row))
    return extracted


def groups(data):
    result = {}
    for stamp, row in data:
        result.setdefault(row["session"], []).append((stamp, row))
    return list(result.values())


def distribution(grouped, key):
    counts = Counter()
    for session in grouped:
        local = Counter()
        for _, row in session:
            value = [str(int(row[key]))] if key == "emoji" else row[key]
            local.update(value)
        if total := local.total():
            counts.update({token: value / total for token, value in local.items()})
    if total := counts.total():
        return {token: value / total for token, value in counts.items()}
    return {}


def blend(left, right, alpha):
    return {token: (1-alpha)*left.get(token, 0) + alpha*right.get(token, 0)
            for token in left.keys() | right.keys()}


def tv(left, right):
    return .5 * sum(abs(left.get(token, 0)-right.get(token, 0)) for token in left.keys() | right.keys())


def evidence(recent, key, anchor, limit, minimum, persist, *, numerical=False):
    valid = [[row for _, row in session if row[key] is not None and (key != "typing" or row["trusted_typing"])]
             for session in recent] if numerical else [[row for _, row in session] for session in recent]
    valid = [session for session in valid if session]
    count = sum(min(2, len(session)) for session in valid)
    coverage = min(1., count / minimum) * min(1., len(valid) / limit)
    if count < minimum or len(valid) < limit:
        return 0., coverage, 0., 0
    if numerical:
        center = median(anchor) if anchor else None
        margin = max(.15 * abs(center), .25) if center is not None else 0
        recent_medians = [median(row[key] for row in session) for session in valid]
        signed = [1 if center is None or x > center + margin else -1 if x < center - margin else 0 for x in recent_medians]
        persistent = sum(sign == signed[-1] != 0 for sign in signed[-(persist+1):])
        spread = 1. if center is None else min(1., abs(median(recent_medians)-center) / max(margin, .25))
    else:
        target = distribution([[(None, row) for row in session] for session in valid], key)
        spread = tv(target, anchor)
        # Both repeated new usage and persistent absence of formerly common
        # terms qualify. A one-session burst contributes one presence.
        last = valid[-(persist+1):]
        persistent = 0
        for token in target.keys() | anchor.keys():
            if abs(target.get(token, 0)-anchor.get(token, 0)) < .025:
                continue
            count_in = sum(any(token in ([str(int(row[key]))] if key == "emoji" else row[key]) for row in session)
                           for session in last)
            strong = target.get(token, 0) >= anchor.get(token, 0)
            persistent = max(persistent, count_in if strong else len(last)-count_in)
    confirmed = persistent >= persist
    return (min(1., .35 + spread) * min(1., persistent / (persist+1)) if confirmed else 0.,
            coverage, spread, persistent)


def dynamic(data, params, *, as_of=None, include_context=True):
    if not data:
        return {}
    sessions = groups(data)
    n = params["min_sessions"]
    recent = sessions[-(n+3):]
    anchor = sessions[:-(n+3)]
    stale = bool(as_of and (as_of - data[-1][0]).days > 28)
    if len(sessions) >= 2 and (sessions[-1][0][0] - sessions[-2][-1][0]).days > 28:
        # One newly resumed session cannot replace prior verified habits.
        prior = dynamic([item for session in sessions[:-1] for item in session], params,
                        as_of=data[-1][0], include_context=include_context)
        return prior
    language, behavior, audit = {}, {}, {}
    clean = lambda items: [eligible for session in items if (eligible := [x for x in session if x[1]["safe"]])]
    def language_mix(key, history, window):
        older = distribution(history or window, key)
        current = distribution(window, key)
        strength, coverage, drift, repeat = evidence(window, key, older, n, params["min_messages"], params["persist"])
        alpha = min(.08 + params["language_max"] * strength, params["language_max"]) if coverage == 1 else 0.
        if not history or not current:
            alpha = 0.
        return blend(older, current, alpha), (alpha, coverage, drift, repeat)
    for key in LANGUAGE:
        language[key], details = language_mix(key, clean(anchor), clean(recent))
        audit[key] = details
    for key in BEHAVIOR:
        if key == "hours":
            values, details = language_mix(key, anchor, recent)
            alpha, cov, drift, repeat = details
            adjusted = min(params["behavior_max"], params["behavior_max"] * min(1., .45+drift)) if cov == 1 and repeat >= params["persist"] else alpha
            behavior[key] = blend(distribution(anchor or recent, key), distribution(recent, key), adjusted)
            audit[key] = (adjusted, cov, drift, repeat)
            continue
        valid = lambda row: row[key] is not None and (key != "typing" or row["trusted_typing"])
        old_vals = [row[key] for session in anchor for _, row in session if valid(row)]
        strength, cov, drift, repeat = evidence(recent, key, old_vals, n, params["min_messages"], params["persist"], numerical=True)
        alpha = min(params["behavior_max"], (.22 + strength) * params["behavior_max"]) if cov == 1 else 0.
        if not old_vals:
            alpha = 1.
        samples = []
        for bucket, mass in ((anchor, 1-alpha), (recent, alpha)):
            lists = [values for session in bucket if (values := [row[key] for _, row in session if valid(row)])]
            for values in lists:
                samples.extend((value, mass/len(lists)/len(values)) for value in values)
        behavior[key] = base.weighted_distribution(samples)
        audit[key] = (alpha, cov, drift, repeat)
    context_language = {}
    if include_context:
        for context in CONTEXTS:
            selected = lambda items: [[x for x in session if x[1]["context"] == context and x[1]["safe"]]
                                      for session in items]
            context_language[context] = {key: language_mix(key, [x for x in selected(anchor) if x],
                                        [x for x in selected(recent) if x])[0] for key in ("phrases", "particles", "humor_markers")}
    # Generation salience is an advisory corpus preference. It is never
    # multiplied by update alpha, and callers must not require an occurrence.
    salience = {key: {"importance": "high" if key in {"address", "terms", "phrases", "particles", "humor_markers"} else "normal",
                     "required_each_reply": False} for key in LANGUAGE}
    applicable = {}
    if include_context:
        for token in language["phrases"]:
            contexts = {row["context"] for _, row in data if row["safe"] and token in row["phrases"]}
            applicable[token] = sorted(contexts) if len(contexts) < 2 else "general"
    return {**language, **behavior, "context_language": context_language, "phrase_applicability": applicable,
            "generation_preferences": salience,
            "diagnostics": {key: {"recent_weight": values[0], "coverage": values[1], "drift": values[2],
                                  "persistence": values[3], "confidence": "low" if stale or values[1] < 1 else "supported"}
                            for key, values in audit.items()}}


def baseline(data, method, params):
    result = base.profile(data, method, params)
    if not result:
        return {}
    weights = base.weights(data, method, params)
    words = Counter()
    for (_, row), weight in zip(data, weights):
        if weight:
            words.update({token: weight for token in row["phrases"]})
    result["phrases"] = {token: count / words.total() for token, count in words.items()} if words else {}
    result["chat_gap_hours"] = base.weighted_distribution((row["chat_gap_hours"], w) for (_, row), w in zip(data, weights))
    return result


def workloads(split):
    for persona in PERSONAS:
        for scenario in SCENARIOS:
            rows, meta, checkpoints, pair, change, old, new, alternate, freq = make_trace(split, persona, scenario)
            data = extract(rows, meta, pair)
            offsets, size = [], 0
            for session in groups(data):
                size += len(session)
                offsets.append(size)
            points = [data[:index] for index in offsets]
            end = change + 1 if scenario == "insufficient" else len(points)-8
            yield persona, scenario, points[:end], points[-1][len(points[-9]):], change, old, new, alternate, freq


def error(value, target):
    return abs(value.get("median", 0) - target.get("median", 0)) if "median" in value and "median" in target else None


def run_cases(traces, method, params):
    output = []
    for persona, scenario, points, future, change, old, new, alt, freq in traces:
        build = (lambda data: dynamic(data, params, include_context=False)) if method == "M4" else (
            lambda data: baseline(data, method, params))
        states = [build(point) for point in points[change-1:]]
        previous = states[0]
        # Use the independent future portion as the reference, with common M0
        # statistics so the benchmark does not grade against any candidate.
        target = baseline(future, "M0", {})
        observed = states[-1]
        peak_end = 3 if scenario == "mood" else 1 if scenario in {"one_off", "burst"} else len(states)-1
        before_words = previous.get("phrases", {})
        source_point = points[change-1]
        first_new = points[change][-1][0]

        def reach(pred):
            for i in range(1, len(states)-1):
                if all(pred(state) for state in states[i:i+2]):
                    point = points[change-1+i]
                    return {"days": round((point[-1][0]-first_new).total_seconds()/86400, 2),
                            "messages": len(point)-len(source_point), "sessions": i}
            return None
        new_score = lambda state: state.get("phrases", {}).get(new, 0.)
        old_score = lambda state: state.get("phrases", {}).get(old, 0.)
        reference_new = target["phrases"].get(new, 0)
        timing = {}
        timing_error = {}
        for key in (*NUMERIC, "chat_gap_hours", "hours"):
            metric = tv if key == "hours" else error
            end = metric(observed.get(key, {}), target.get(key, {}))
            timing_error[key] = end
            original = metric(previous.get(key, {}), target.get(key, {}))
            if scenario == "routine" and original is not None and original > .001:
                def close(state):
                    e = metric(state.get(key, {}), target.get(key, {}))
                    return e is not None and e <= .25*original
                timing[key] = reach(close)
        alt_context = None
        if method == "M4" and scenario == "topic":
            final = dynamic(points[-1], params)
            alt_context = {context: final["context_language"][context]["phrases"].get(alt, 0.) for context in CONTEXTS}
        stale_retained = None
        if method == "M4" and scenario in {"gap", "insufficient"}:
            snapshot = dynamic(source_point, params, include_context=False,
                               as_of=source_point[-1][0]+timedelta(days=40))
            stale_retained = snapshot["phrases"] == before_words and all(
                detail["confidence"] == "low" for detail in snapshot["diagnostics"].values())
        output.append({"persona": persona, "scenario": scenario, "day_spacing": freq,
                       "peak_phrase_error": max(tv(before_words, state.get("phrases", {})) for state in states[1:peak_end+1]),
                       "old_retained": min(1., old_score(observed)/max(old_score(previous), .000001)),
                       "new_peak_mass": max(new_score(state) for state in states[1:peak_end+1]),
                       "new_final_mass": new_score(observed), "old_final_mass": old_score(observed),
                       "new_learning": reach(lambda state: new_score(state) >= .5*reference_new) if reference_new else None,
                       "old_fading": reach(lambda state: old_score(state) <= .5*old_score(previous)) if scenario == "replacement" else None,
                       "address_error": tv(observed.get("address", {}), target["address"]),
                       "term_error": tv(observed.get("terms", {}), target["terms"]),
                       "behavior_error": timing_error, "behavior_latency": timing,
                       "context_phrase": alt_context, "stale_retained_low_confidence": stale_retained,
                       "updates": observed.get("diagnostics"), "generation_preferences": observed.get("generation_preferences")})
    return output


def summarize(cases):
    def stats(group, field):
        values = [row[field] for row in group]
        reached = [v for v in values if v is not None]
        return {"hits": len(reached), "total": len(values), **{
            key: median(x[key] for x in reached) if reached else None for key in ("days", "messages", "sessions")}}
    by_scenario = {}
    for scenario in SCENARIOS:
        group = [r for r in cases if r["scenario"] == scenario]
        by_scenario[scenario] = {
            key: median(r[key] for r in group) for key in ("peak_phrase_error", "old_retained", "new_peak_mass",
                                                           "new_final_mass", "address_error", "term_error")}
        for field in ("new_learning", "old_fading"):
            by_scenario[scenario][field] = stats(group, field)
    behavior = [item for row in cases for item in row["behavior_latency"].values()]
    return {"scenarios": by_scenario, "behavior": stats([{"v": row} for row in behavior], "v"),
            "low_frequency_learning": stats([r for r in cases if r["scenario"] == "slow_emerging"], "new_learning"),
            "per_feature_behavior": {key: stats([{"v": r["behavior_latency"][key]} for r in cases
                                                  if key in r["behavior_latency"]], "v") for key in BEHAVIOR}}
