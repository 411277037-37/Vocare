"""Deterministic, per-conversation descriptive statistics for consented messages."""
from collections import Counter
from math import floor
import re
from zoneinfo import ZoneInfo

MIN_MESSAGES = 5
SESSION_GAP = 30 * 60
PROFILE_VERSION = 1
ROLES = ("senior", "family")
TZ = ZoneInfo("Asia/Taipei")

ADDRESS = re.compile(r"爸爸|媽媽|阿公|阿嬤|爺爺|奶奶|姊姊|姐姐|哥哥|弟弟|妹妹|寶貝|媽咪|爸比")
PARTICLE = re.compile(r"[啦喔哦呀囉耶嘛欸哩嗯嘿]")
OPENING = re.compile(r"^(早安|午安|晚安|你好|您好|哈囉|嗨|嘿|在嗎)")
CLOSING = re.compile(r"(晚安|再見|拜拜|掰掰|保重|回頭聊|明天聊|早點休息)[。！!～~\s]*$")
WORDS = re.compile(r"[A-Za-z]{2,}|[\u3400-\u9fff]+")
PUNCT = re.compile(r"[，。！？、；：,.!?;:…～~]")
EMOJI = re.compile(r"(?:[\U0001F1E6-\U0001F1FF]{2}|[\U0001F300-\U0001FAFF\u2600-\u27BF])"
                   r"(?:\ufe0f|[\U0001F3FB-\U0001F3FF])?"
                   r"(?:\u200d[\U0001F300-\U0001FAFF\u2600-\u27BF](?:\ufe0f|[\U0001F3FB-\U0001F3FF])?)*")


def distribution(values):
    ordered = sorted(values)
    if len(ordered) < 3:
        return {"n": len(ordered), "status": "insufficient_data"}

    def quantile(q):
        position = (len(ordered) - 1) * q
        lo = floor(position)
        return round(ordered[lo] + (ordered[min(lo + 1, len(ordered) - 1)] - ordered[lo]) * (position - lo), 2)

    return {"n": len(ordered), "p25": quantile(.25), "median": quantile(.5), "p75": quantile(.75)}


def frequent(values):
    counts = Counter(item for row in values for item in set(row))
    return [{"text": item, "messages": count} for item, count in
            sorted(counts.items(), key=lambda entry: (-entry[1], entry[0]))[:12] if count >= 2]


def terms(text, size):
    for word in WORDS.findall(text):
        if word.isascii():
            if size == 2:
                yield word.lower()
        else:
            yield from (word[i:i + size] for i in range(len(word) - size + 1))


def language(messages, confidence, intervals):
    texts = [m.content.strip() for m in messages]
    lengths = list(map(len, texts))
    result = {
        "sample_count": len(texts), "confidence_level": confidence,
        "addresses": frequent(ADDRESS.findall(t) for t in texts),
        "terms": frequent(terms(t, 2) for t in texts),
        "particles": frequent(PARTICLE.findall(t) for t in texts),
        "phrases": frequent(terms(t, 4) for t in texts),
        "length_chars": distribution(lengths),
        "punctuation": dict(Counter(p for t in texts for p in PUNCT.findall(t))),
        "emoji_count": sum(len(EMOJI.findall(t)) for t in texts),
        "messages_with_emoji": sum(bool(EMOJI.search(t)) for t in texts),
        "emoji_message_ratio": round(sum(bool(EMOJI.search(t)) for t in texts) / len(texts), 3),
        "length_mix": {"short": sum(n <= 20 for n in lengths), "long": sum(n > 60 for n in lengths),
                       "total": len(lengths)},
        "consecutive_short_ratio": {"count": sum(len(a.content.strip()) <= 20 and len(b.content.strip()) <= 20
                                                  for a, b in intervals), "total": len(intervals)},
        "openings": frequent(OPENING.findall(t) for t in texts),
        "closings": frequent(CLOSING.findall(t) for t in texts),
    }
    for key in ("length_mix", "consecutive_short_ratio"):
        group = result[key]
        group.update({f"{name}_ratio" if name != "count" else "ratio": round(count / group["total"], 3)
                      if group["total"] else None for name, count in list(group.items()) if name != "total"})
    return result


def cohort(rows, source, timing_allowed):
    # Keep actual adjacency. An excluded message interrupts estimated reply
    # links and consecutive sends, even though its text is never analyzed.
    previous_by_id = {row.id: previous for previous, row in zip([None, *rows], rows)}
    eligible = {row.id: row for row in rows if row.source == source}
    sessions, current = [], []
    for row in eligible.values():
        if current and (row.created_at - current[-1].created_at).total_seconds() > SESSION_GAP:
            sessions.append(current)
            current = []
        current.append(row)
    if current:
        sessions.append(current)

    language_profiles, behavior_profiles = {}, {}
    for role in ROLES:
        own = [row for row in eligible.values() if row.sender_role == role]
        confidence = "insufficient_data" if len(own) < MIN_MESSAGES else (
            "low" if source == "unknown" or len(own) < 20 else "medium"
        )
        if confidence == "insufficient_data":
            language_profiles[role] = behavior_profiles[role] = {
                "sample_count": len(own), "confidence_level": confidence,
            }
            continue

        consecutive, explicit, estimated, durations = [], [], [], []
        initiations = participated = 0
        for session in sessions:
            if any(row.sender_role == role for row in session):
                participated += 1
                initiations += session[0].sender_role == role
                if len(session) >= 2:
                    durations.append((session[-1].created_at - session[0].created_at).total_seconds())
            for row in session:
                if row.sender_role != role:
                    continue
                linked = eligible.get(row.reply_to_message_id)
                if linked and linked.sender_role != role and linked.created_at < row.created_at:
                    explicit.append((row.created_at - linked.created_at).total_seconds())
                previous = previous_by_id[row.id]
                if (previous and previous.id in eligible
                        and (row.created_at - previous.created_at).total_seconds() <= SESSION_GAP):
                    if previous.sender_role == role:
                        consecutive.append((previous, row))
                    elif row.reply_to_message_id is None:
                        estimated.append((row.created_at - previous.created_at).total_seconds())

        speeds = []
        if timing_allowed and source == "human":
            speeds = [len(row.content.strip()) * 60000 / row.input_duration_ms for row in own
                      if row.input_method == "keyboard" and row.input_duration_ms and row.input_duration_ms >= 1000]
        language_profiles[role] = language(own, confidence, consecutive)
        behavior_confidence = (
            "medium" if confidence == "medium" and len(explicit) + len(estimated) >= 3 else "low"
        )
        behavior_profiles[role] = {
            "sample_count": len(own), "confidence_level": behavior_confidence,
            "keyboard_chars_per_minute": {**distribution(speeds), "basis": "client_reported"},
            "explicit_reply_seconds": distribution(explicit),
            "estimated_reply_seconds": distribution(estimated),
            "local_send_hours": {"timezone": TZ.key, "counts": dict(sorted(Counter(
                row.created_at.astimezone(TZ).hour for row in own).items()))},
            "session_duration_seconds": distribution(durations),
            "conversation_starts": {"count": initiations, "participated_sessions": participated,
                                    "ratio": round(initiations / participated, 3) if participated else None},
            "consecutive_send_seconds": distribution([
                (b.created_at - a.created_at).total_seconds() for a, b in consecutive
            ]),
        }
    return language_profiles, behavior_profiles


def analyze(rows, *, timing_allowed, include_unknown):
    lang, behavior = cohort(rows, "human", timing_allowed)
    contributors = [value["confidence_level"] for value in lang.values()]
    good = [level for level in contributors if level != "insufficient_data"]
    confidence = min(good, key=("low", "medium").index) if good else "insufficient_data"
    output = {
        "language_profile": {"authenticated_submission": lang},
        "behavior_profile": {"authenticated_submission": behavior},
        "sample_count": sum(item["sample_count"] for item in lang.values()),
        "confidence_level": confidence,
        "profile_version": PROFILE_VERSION,
    }
    if include_unknown:
        unknown_lang, unknown_behavior = cohort(rows, "unknown", False)
        output["language_profile"]["unknown_supplement"] = unknown_lang
        output["behavior_profile"]["unknown_supplement"] = unknown_behavior
    return output
