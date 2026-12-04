"""Fixture-only comparison of profile updates, using production feature definitions."""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
import math
from statistics import median

from app import conversation_analysis as ca
from experiments.persona_adaptation.fixtures import PERSONAS, START, fixture

SCENARIOS = ("stable", "mood", "warm", "brief", "reply", "typing_hours", "gap", "noise")
GRIDS = {
    "M0": [{}],
    "M1": [{"window": n} for n in (5, 10, 20)],
    "M2": [{"half_life": n} for n in (3, 7, 14)],
    "M3": [{"window": n, "alpha": a} for n in (5, 10, 20) for a in (.25, .50, .75)],
}
CHANGE = {"warm": ("terms", "emoji"), "brief": ("length",), "reply": ("reply", "estimated_reply"),
          "typing_hours": ("typing", "hours"), "gap": ("terms", "emoji")}
PERSISTENT = set(CHANGE)
TRANSIENT = {"mood", "noise"}
KEYS = ("address", "terms", "length", "reply", "estimated_reply", "typing", "hours", "emoji", "punctuation", "particles")
SPLITS = {"development": (0, 24, 55), "validation": (100, 27, 59), "sealed": (200, 30, 63)}
WARMS = {
    "development": ("哇喔，挺有意思啦！😊", "好耶，這段還想多聽一點！"),
    "validation": ("嘿，講得好有畫面喔！😊", "這個真有趣耶，再說些細節吧！"),
    "sealed": ("咦，聽起來好生動耶！😊", "可以接著聊喔，這一段真有意思！"),
}


def thread(split, persona, scenario):
    seed, change, count = SPLITS[split]
    pair = (700 + seed, 800 + list(PERSONAS).index(persona))
    # Hold out message IDs, dates, timing patterns and transition wording by split.
    source = fixture(persona, count, start=seed, offset=10000, pair=pair)
    address = PERSONAS[persona][0]
    rows = []
    for day in range(count):
        block = source[day * 4:day * 4 + 4]
        amplitude = max(0, min(1, (day - change + 1) / 8))
        for index, row in enumerate(block):
            row.created_at += timedelta(days=35 if scenario == "gap" and day >= change else 0)
            if row.sender_role == "family":
                text = row.content.replace("（" + str(seed + day + 1) + "）", "")
                if persona == "drift":
                    style = PERSONAS[persona]
                    text = f"{address}，{style[index][day % 2]}"
                if scenario in ("warm", "brief", "gap"):
                    if scenario == "brief":
                        text = f"{address}，" + ("好。" if index == 1 else "收到。") if day >= change else (
                            f"{address}，我想把這一段完整說清楚，也想聽你說說事情後來怎麼發展。")
                    elif day < change:
                        text = f"{address}，" + ("嗯。" if index == 1 else "知道。")
                    else:
                        text = f"{address}，" + WARMS[split][(index + day) % 2]
                if scenario == "mood" and change <= day < change + 3:
                    text = "別講了！" if index == 1 else "只講重點。"
                if scenario == "noise" and change <= day <= change + 1:
                    if index == 1:
                        row.source = ("ai_generated", "template")[day - change]
                        text = "外來文句" * 18
                    elif day == change:
                        text = "偶發長篇" * 22
                        row.input_method = "paste"
                row.content = text
                if scenario == "typing_hours":
                    speed = 95 + (seed // 100) * 8 + (70 + (seed // 100) * 9) * amplitude
                    row.input_duration_ms = int(max(1000, len(text) * 60000 / speed))
                if scenario == "reply":
                    row.created_at += timedelta(seconds=(120 + seed // 10) * amplitude)
                if index == 1 and day % 3 == 0:
                    row.reply_to_message_id = None
            if scenario == "typing_hours" and day >= change + 7:
                row.created_at += timedelta(hours=7 + seed // 100)
            if row.input_duration_ms:
                row.input_started_at = row.created_at - timedelta(milliseconds=row.input_duration_ms + 500)
            rows.append(row)
    return rows, change, count


def observations(rows, pair, *, authorized, timing_allowed):
    if not authorized:
        return []
    selected = [row for row in rows if (row.senior_id, row.family_member_id) == pair]
    by_id = {row.id: row for row in selected if row.source == "human"}
    result = []
    for previous, row in zip([None, *selected], selected):
        if row.sender_role != "family" or row.source != "human":
            continue
        text = row.content.strip()
        link = by_id.get(row.reply_to_message_id)
        reply = ((row.created_at - link.created_at).total_seconds()
                 if link and link.sender_role != "family" and link.created_at < row.created_at else None)
        estimate = ((row.created_at - previous.created_at).total_seconds()
                    if row.reply_to_message_id is None and previous and previous.id in by_id
                    and previous.sender_role != "family" and
                    (row.created_at - previous.created_at).total_seconds() <= ca.SESSION_GAP else None)
        typing = (len(text) * 60000 / row.input_duration_ms if timing_allowed and row.input_method == "keyboard"
                  and row.input_duration_ms and row.input_duration_ms >= 1000 else None)
        result.append((row.created_at, {
            "address": set(ca.ADDRESS.findall(text)), "terms": set(ca.terms(text, 2)),
            "length": len(text), "reply": reply, "estimated_reply": estimate, "typing": typing,
            "hours": [row.created_at.astimezone(ca.TZ).hour], "emoji": bool(ca.EMOJI.search(text)),
            "punctuation": ca.PUNCT.findall(text), "particles": set(ca.PARTICLE.findall(text)),
        }))
    return result


def weighted_distribution(values):
    entries = sorted((value, weight) for value, weight in values if value is not None and weight > 0)
    if len(entries) < 3:
        return {}
    if all(weight == entries[0][1] for _, weight in entries):
        return ca.distribution([value for value, _ in entries])
    total = sum(weight for _, weight in entries)
    def quantile(q):
        cumulative = 0
        for value, weight in entries:
            cumulative += weight
            if cumulative >= q * total:
                return round(value, 2)
        return round(entries[-1][0], 2)
    return {"n": len(entries), "p25": quantile(.25), "median": quantile(.5), "p75": quantile(.75)}


def weights(data, method, params):
    n = len(data)
    if method == "M0":
        return [1.] * n
    now = data[-1][0]
    if method == "M2":
        return [2 ** (-(now - stamp).total_seconds() / 86400 / params["half_life"]) for stamp, _ in data]
    # Windows are elapsed days, not counts of messages. Both mixture components
    # have unit mass before weighting, so a busy period cannot dilute alpha.
    recent = [(now - stamp).total_seconds() < 86400 * params["window"] for stamp, _ in data]
    if method == "M1":
        return [float(value) for value in recent]
    alpha = params["alpha"]
    return [(1 - alpha) / n + (alpha / sum(recent) if is_recent else 0) for is_recent in recent]


def profile(data, method="M0", params=None):
    if len(data) < ca.MIN_MESSAGES:
        return {}
    paired = [(features, weight) for (_, features), weight in zip(data, weights(data, method, params or {})) if weight]
    if len(paired) < ca.MIN_MESSAGES:
        return {}
    output = {}
    for key in ("length", "reply", "estimated_reply", "typing"):
        output[key] = weighted_distribution((features[key], weight) for features, weight in paired)
    for key in ("address", "terms", "hours", "punctuation", "particles"):
        counts, support = Counter(), Counter()
        for features, weight in paired:
            counts.update({token: count * weight for token, count in Counter(features[key]).items()})
            support.update(set(features[key]))
        if key in ("address", "terms", "particles"):
            counts = dict(sorted(((token, value) for token, value in counts.items() if support[token] >= 2),
                                 key=lambda item: (-round(item[1], 12), item[0]))[:12])
        mass = sum(counts.values())
        output[key] = {token: value / mass for token, value in counts.items()} if mass else {}
    output["emoji"] = sum(features["emoji"] * weight for features, weight in paired) / sum(w for _, w in paired)
    return output


def errors(result, truth):
    if not result or not truth:
        return {}
    output = {}
    for key in KEYS:
        current, target = result[key], truth[key]
        if key in ("length", "reply", "estimated_reply", "typing"):
            quantiles = [name for name in ("p25", "median", "p75") if name in current and name in target]
            if quantiles:
                output[key] = sum(abs(current[name] - target[name]) for name in quantiles) / len(quantiles)
        elif key == "emoji":
            output[key] = abs(current - target)
        else:
            output[key] = (.5 * sum(abs(current.get(token, 0) - target.get(token, 0))
                                    for token in current.keys() | target.keys())
                           if current and target else float(bool(current) != bool(target)))
    return output


def median_metrics(rows):
    return {key: round(median(row[key] for row in rows if key in row), 4)
            for key in KEYS if any(key in row for row in rows)}


def corpus(split):
    for persona in PERSONAS:
        for scenario in SCENARIOS:
            rows, change, count = thread(split, persona, scenario)
            pair = rows[0].senior_id, rows[0].family_member_id
            days = [observations(rows[:4 * n], pair, authorized=True, timing_allowed=True) for n in range(1, count + 1)]
            before = profile(days[change - 1])
            # Score against a separate, unobserved continuation of the final regime.
            # The estimator never receives these later fixture messages.
            if scenario in PERSISTENT:
                after = profile([row for row in days[-1] if row[0] >= rows[4 * (count - 12)].created_at])
            else:
                after = before
            yield persona, scenario, days[:-12], change, before, after


def evaluate(data, method, params):
    output = []
    for persona, scenario, days, change, before, after in data:
        end = [errors(profile(day, method, params), after) for day in days]
        movement = errors(before, after)
        latency = {}
        for key in CHANGE.get(scenario, ()):
            if movement.get(key, 0) <= .0001:
                continue
            for index in range(change, len(end) - 2):
                if all(point.get(key, math.inf) <= movement[key] * .25 for point in end[index:index + 3]):
                    latency[key] = index - change + 1
                    break
            else:
                latency[key] = None
        shock, recovery = {}, {}
        if scenario in TRANSIENT:
            duration = 3 if scenario == "mood" else 2
            sensitivity = [errors(profile(day, method, params), before) for day in days[change:change + duration]]
            shock = {key: round(max(row[key] for row in sensitivity if key in row), 4)
                     for key in KEYS if any(key in row for row in sensitivity)}
            tolerance = {"length": 2., "reply": 5., "estimated_reply": 5., "typing": 10.}
            for key in shock:
                threshold = tolerance.get(key, .1)
                if shock[key] <= threshold:
                    recovery[key] = 0
                    continue
                recovery[key] = next((i + 1 for i, point in enumerate(end[change + duration:])
                                      if point.get(key, math.inf) <= threshold), None)
        output.append({"persona": persona, "scenario": scenario, "adaptation_days": latency,
                       "stable_before_error": median_metrics([errors(profile(day, method, params), before)
                                                              for day in days[max(8, change - 7):change]]),
                       "end_error": median_metrics(end[-5:]), "shock": shock, "recovery_days": recovery})
    return output


def summarize(rows):
    def speed(field):
        keys = {key for row in rows for key in row[field]}
        result = {}
        for key in sorted(keys):
            values = [row[field][key] for row in rows if row[field].get(key) is not None]
            result[key] = {"median_days_observed": median(values) if values else None,
                           "reached": len(values), "trials": sum(key in row[field] for row in rows)}
        return result
    return {"adaptation": speed("adaptation_days"), "recovery": speed("recovery_days"),
            "stable_before_error": median_metrics([row["stable_before_error"] for row in rows if row["scenario"] == "stable"]),
            "stable_end_error": median_metrics([row["end_error"] for row in rows if row["scenario"] == "stable"]),
            "changed_end_error": median_metrics([row["end_error"] for row in rows if row["scenario"] in PERSISTENT]),
            "abnormal_peak_error": {scenario: median_metrics([row["shock"] for row in rows if row["scenario"] == scenario])
                                    for scenario in sorted(TRANSIENT)}}


def tune(data):
    comparisons, chosen = {}, {}
    for method, candidates in GRIDS.items():
        evaluated = [(params, summarize(evaluate(data, method, params))) for params in candidates]
        # Predefined lexicographic criteria, with raw measures kept separate.
        # Protect temporary tone first, among candidates that adapt to at least
        # half of the measurable trials. No weighted overall score.
        def priority(item):
            _, report = item
            reached = sum(value["reached"] for value in report["adaptation"].values())
            trials = sum(value["trials"] for value in report["adaptation"].values())
            return (reached * 2 < trials,
                    report["abnormal_peak_error"]["mood"]["terms"],
                    report["changed_end_error"]["length"],
                    report["changed_end_error"]["reply"], -reached)
        chosen[method] = min(evaluated, key=priority)[0]
        comparisons[method] = [{"params": params, "metrics": metrics} for params, metrics in evaluated]
    return chosen, comparisons
