"""Fictional messages only. Each persona is an independent conversation."""
from datetime import datetime, timedelta, timezone

from app.models import Message
from app.schemas import MessageOut

PERSONAS = {
    "gentle": ("媽媽", ("慢慢來喔，我想先聽聽你的感受。", "不用急，找個舒服的位置坐一下。"),
               ("謝謝你願意多和我聊一點", "有些事情可以慢慢說，不用一次說完"),
               180, 16500),
    "brief": ("爸爸", ("嗯。", "知道。"), ("好。", "收到。"), 70, 3800),
    "humor": ("阿公", ("這比我的好運還罕見耶！", "這畫面可以入選今日吐槽。😂"),
              ("聽起來連路過的麻雀都要笑了", "笑點比晚餐還早報到"),
              32, 5400),
    "direct": ("阿嬤", ("先說重點！", "不用繞圈，先講清楚。"),
               ("一句話說完。", "就講你最在意的。"), 12, 4200),
    "lively": ("媽咪", ("好耶！😄", "哇喔，真有趣啦！😊"),
               ("嘿嘿，太可愛啦！", "快說快說，我想聽耶！"), 7, 2800),
    "drift": ("爺爺", ("明白。", "好。"), ("收到。", "記下了。"), 100, 4200),
}
LATE = ("爺爺", ("慢慢說喔，我想聽你多講一點！😊", "太有意思啦，我們把細節一點一點聊清楚！🙂"),
        ("我有聽到你的心情，謝謝你說出來", "看到你留意那些小事，我也覺得很有意思"), 19, 7400)
TOPICS = ("河堤散步", "黃昏花園", "窗邊麻雀", "街角茶館", "雨後草地", "路邊桂花")
EVALUATION = (
    "今天在河堤散步遇到老朋友，想跟你分享。",
    "昨天在窗邊看到一隻小麻雀，你想聽牠做了什麼嗎？",
)
START = datetime(2026, 10, 1, tzinfo=timezone.utc)


def fixture(key, sessions=12, *, start=0, offset=0, pair=(901, 902)):
    style = PERSONAS[key]
    messages = []
    for n in range(start, start + sessions):
        changing = key == "drift" and (n >= 18 or (n >= 12 and n % 2 == 0))
        address, openings, endings, delay, duration = LATE if changing else style
        topic = TOPICS[n % len(TOPICS)]
        # A fixture rotates topic, phrasing, timing, and keyboard duration.
        begin = START + timedelta(days=n, hours=n % 4)
        base_id = offset + 4 * n
        opening = f"{address}，{openings[n % 2]}"
        detail = endings[n % 2]
        if key in {"gentle", "humor"} or changing:
            detail += f"。也想聽聽{topic}的後續"
        if key == "gentle" and n % 4 == 0:
            detail += "。你可以先挑一件最想分享的小事，不用急著整理順序，也可以休息一下，想到哪裡再說到哪裡，想留到下次再聊也可以。"
        for order, (role, text, elapsed, method, measured, reply) in enumerate((
            ("senior", f"第{n + 1}回的小事，是在{topic}看到一件趣事。", 0, "unknown", None, None),
            ("family", opening, delay + n % 5, "keyboard", duration + n % 3 * 300, base_id + 1),
            ("family", f"{detail}（{n + 1}）", delay + n % 5 + 3 + n % 6,
             ("paste", "voice", "unknown", "keyboard")[n % 4], duration + 1200, None),
            ("senior", f"我後來又想起與{topic}有關的另一件小事。", delay + n % 5 + 14, "unknown", None, None),
        ), 1):
            stamp = begin + timedelta(seconds=elapsed)
            message = Message(id=base_id + order, senior_id=pair[0], family_member_id=pair[1],
                              sender_role=role, source="human", content=text, created_at=stamp,
                              reply_to_message_id=reply, input_method=method,
                              input_duration_ms=measured,
                              input_started_at=stamp - timedelta(milliseconds=measured + 500) if measured else None)
            # Validate the same contract that serves the production message list.
            MessageOut.model_validate(message)
            messages.append(message)
    return messages
