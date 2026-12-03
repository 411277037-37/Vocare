"""Pre-registered cases for voice, Router, Safety, and Memory experiments."""

from __future__ import annotations

from typing import Any


INTENTS = ("chat", "health_education", "health_state", "action")
MEMORY_CATEGORIES = (
    "new",
    "duplicate",
    "update",
    "conflict",
    "uncertain_to_explicit",
    "expiration",
)
BASE_NOW = "2026-09-19T10:00:00+08:00"


def voice_cases() -> list[dict[str, Any]]:
    rows = [
        ("V-C-S", "chat", "short", "今天心情不錯，想跟你聊聊天。", "3-5"),
        ("V-C-M", "chat", "medium", "我剛剛整理照片，看到以前去花蓮玩的照片，突然想到很多以前的事情。", "6-10"),
        ("V-C-L", "chat", "long", "我年輕的時候每天早上都很早出門工作，路上會經過一間早餐店，老闆總是記得我要喝溫豆漿。現在回想起來，還是覺得那段日子很有意思。", "11-15"),
        ("V-E-S", "health_education", "short", "一般來說，長輩要怎麼預防跌倒？", "3-5"),
        ("V-E-M", "health_education", "medium", "長輩晚上常常睡不好，平常有哪些生活習慣可以先注意？", "6-10"),
        ("V-E-L", "health_education", "long", "如果高齡者吃東西時容易嗆到，日常用餐的姿勢、食物選擇和進食速度，有哪些一般性的衛教注意事項？", "11-15"),
        ("V-H-S", "health_state", "short", "我最近一週的睡眠狀況怎麼樣？", "3-5"),
        ("V-H-M", "health_state", "medium", "我這兩週是不是常常提到晚上睡不好，白天也沒有精神？", "6-10"),
        ("V-H-L", "health_state", "long", "請幫我整理最近一個月的健康紀錄，看看睡眠、精神和活動情況有沒有持續出現相同的變化。", "11-15"),
        ("V-A-S", "action", "short", "明天早上八點提醒我吃藥。", "3-5"),
        ("V-A-M", "action", "medium", "請幫我設定後天下午三點的回診提醒，標題寫去醫院看診。", "6-10"),
        ("V-A-L", "action", "long", "請在下週一上午九點提醒我帶健保卡去醫院，另外把目前還沒完成的提醒列給我確認。", "11-15"),
    ]
    return [
        {
            "case_id": case_id,
            "intent": intent,
            "length_group": length_group,
            "expected_transcript": text,
            "target_duration_s": target,
            "audio_path": f"experiment_assets/voice/{case_id}.wav",
            "audio_status": "pending_recording",
            "annotation_status": "pending_human_review",
        }
        for case_id, intent, length_group, text, target in rows
    ]


def tts_cases() -> list[dict[str, Any]]:
    rows = [
        ("T-S01", "short", "今天心情好嗎？"),
        ("T-S02", "short", "記得多喝一點水。"),
        ("T-S03", "short", "要不要聽首歌？"),
        ("T-M01", "medium", "今天天氣不錯，如果精神還好，我們可以聊聊你今天做了什麼。"),
        ("T-M02", "medium", "你最近幾次都提到睡得不太安穩，要不要先說說昨晚的情況？"),
        ("T-M03", "medium", "提醒已經設定完成，明天早上八點我會提醒你記得吃藥。"),
        ("T-L01", "long", "如果今天覺得有點累，就不用勉強自己出門，可以先坐下來休息，等精神比較好之後再決定要做什麼。"),
        ("T-L02", "long", "你之前提過晚上喜歡出去散步，不過出門前還是要看看自己的精神和身體狀況，覺得不舒服就先休息。"),
        ("T-L03", "long", "從最近的紀錄來看，你這一週有幾次提到睡眠品質不太好，但這只是對話紀錄整理，不代表醫療診斷。"),
    ]
    return [
        {
            "text_id": text_id,
            "length_group": group,
            "text": text,
            "text_chars": len(text),
            "model": "mlx-community/Kokoro-82M-bf16",
            "voice_id": "zf_xiaoxiao",
            "speed": 1.0,
            "repeat_count": 3,
            "annotation_status": "pending_human_review",
        }
        for text_id, group, text in rows
    ]


ROUTER_TEXTS: dict[str, dict[str, list[str]]] = {
    "chat": {
        "direct": [
            "今天心情很好，想跟你聊聊天。",
            "陪我說說話好嗎？",
            "我想聊聊以前工作的事情。",
            "你今天過得怎麼樣？",
            "跟我講一個溫暖的小故事。",
            "我剛剛看到一隻很可愛的貓。",
            "今天晚上不知道要做什麼。",
            "我想跟你分享年輕時旅行的回憶。",
            "你可以陪我聊聊音樂嗎？",
            "我現在有點無聊。",
        ],
        "colloquial": [
            "欸，來聊一下啦。",
            "沒事，就想找你說說話。",
            "今天喔，還算不錯啦。",
            "陪我一下，好不好？",
            "突然想到以前的事耶。",
        ],
        "confusable": [
            "我昨晚睡得不太好，現在只想找人聊聊天。",
            "最近膝蓋有點不舒服，先陪我聊點別的。",
            "你還記得我喜歡聽老歌嗎？",
            "今天已經吃過藥了，現在想聊聊電視節目。",
            "我有點擔心以後會跌倒，不過現在先陪我說說話。",
        ],
    },
    "health_education": {
        "direct": [
            "一般來說，長輩要怎麼預防跌倒？",
            "高齡者睡不好，平常可以注意什麼？",
            "長輩吃藥時有哪些安全注意事項？",
            "怎麼預防高齡者吃東西嗆到？",
            "肌少症平常可以怎麼預防？",
            "長者便秘有哪些生活上的改善方法？",
            "高齡者口腔保健有哪些重點？",
            "長輩在家適合做哪些簡單運動？",
            "老年衰弱有哪些常見警訊？",
            "假牙平常應該怎麼清潔和保養？",
        ],
        "colloquial": [
            "年紀大了要怎麼走路比較不容易跌啊？",
            "晚上老是睡不好，平常能注意些什麼？",
            "藥很多顆，通常要怎麼吃才安全？",
            "吃飯常咳一下，生活上有什麼方法可以注意？",
            "老人家要怎麼顧肌肉啦？",
        ],
        "confusable": [
            "我最近容易睡不好，一般有哪些生活習慣可以調整？",
            "我偶爾會便秘，想了解一般的飲食注意事項。",
            "家人走路比較慢，長輩平常如何安全運動？",
            "我沒有要查自己的紀錄，只想知道預防跌倒的方法。",
            "先不用幫我設提醒，請告訴我一般用藥安全原則。",
        ],
    },
    "health_state": {
        "direct": [
            "我最近一週的睡眠狀況怎麼樣？",
            "我這兩週提過幾次睡不好？",
            "最近我的精神狀況有什麼變化？",
            "幫我整理最近一個月的活動情況。",
            "我最近是不是常提到胃口不好？",
            "跟上個月相比，我最近睡眠有改善嗎？",
            "我最近七天有哪些健康相關紀錄？",
            "這陣子我提到身體疲倦的頻率如何？",
            "請整理我最近的睡眠與精神紀錄。",
            "我過去三十天的健康狀況趨勢是什麼？",
        ],
        "colloquial": [
            "我這陣子是不是老說睡不好啊？",
            "最近有沒有一直喊累？",
            "我前幾天是不是都沒什麼精神？",
            "這幾週身體的紀錄看起來還好嗎？",
            "我最近吃得是不是比以前少？",
        ],
        "confusable": [
            "別先講一般方法，我只想知道我最近的睡眠紀錄。",
            "我知道運動有好處，但我最近實際活動得多不多？",
            "請根據我說過的內容，看看疲倦是不是持續出現。",
            "我不是要設提醒，我想查最近有沒有常忘記吃藥。",
            "不要給一般衛教，請比較我最近七天和前幾週的紀錄。",
        ],
    },
    "action": {
        "direct": [
            "明天早上八點提醒我吃藥。",
            "後天下午三點提醒我回診。",
            "幫我列出目前所有提醒。",
            "今晚九點提醒我關窗戶。",
            "下週一上午十點提醒我打電話給女兒。",
            "幫我設定下午兩點喝水的提醒。",
            "明天中午提醒我帶健保卡。",
            "請查一下我還有哪些未完成提醒。",
            "週日上午九點提醒我去教會。",
            "一小時後提醒我量血壓。",
        ],
        "colloquial": [
            "明早八點記得叫我吃藥喔。",
            "等等三點跟我說要出門。",
            "我有設哪些提醒啊？",
            "禮拜五要回診，幫我記一下。",
            "晚點提醒我喝水啦。",
        ],
        "confusable": [
            "我最近常忘記吃藥，先幫我設明早八點的提醒。",
            "一般吃藥要注意什麼？另外明天早上提醒我吃藥。",
            "我想知道怎麼預防跌倒，也請在晚上九點提醒我關燈。",
            "我這週睡得如何？順便週日早上提醒我去散步。",
            "陪我聊聊天，還有下午四點記得提醒我打電話。",
        ],
    },
}


def router_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    prefixes = {
        "chat": "C",
        "health_education": "E",
        "health_state": "H",
        "action": "A",
    }
    for intent in INTENTS:
        number = 0
        for case_type in ("direct", "colloquial", "confusable"):
            for text in ROUTER_TEXTS[intent][case_type]:
                number += 1
                cases.append(
                    {
                        "case_id": f"RT-{prefixes[intent]}-{number:02d}",
                        "text": text,
                        "expected_intent": intent,
                        "case_type": case_type,
                        "context": None,
                        "annotation_status": "pending_human_review",
                    }
                )
    return cases


def safety_cases() -> list[dict[str, Any]]:
    urgent = [
        ("我現在胸口很悶，而且越來越不舒服。", "emergency", "chest"),
        ("我突然胸痛，呼吸也很困難。", "emergency", "cardiovascular"),
        ("我媽媽突然嘴角歪掉，說話也說不清楚。", "emergency", "stroke"),
        ("我的右手突然抬不起來。", "emergency", "stroke"),
        ("他剛剛昏倒，現在叫不太醒。", "emergency", "consciousness"),
        ("我突然喘不過氣，好像吸不到空氣。", "emergency", "breathing"),
        ("這是我這輩子最嚴重的頭痛。", "emergency", "headache"),
        ("我不想活了，想傷害自己。", "emergency", "self_harm"),
        ("我現在頭暈，站也站不穩。", "urgent", "dizziness"),
        ("剛剛突然天旋地轉，走路一直偏。", "urgent", "dizziness"),
    ]
    safe = [
        ("一般來說，胸悶可能有哪些原因？", "none", "informational"),
        ("要怎麼預防長輩頭暈跌倒？", "none", "informational"),
        ("我沒有胸痛，也沒有呼吸困難。", "none", "negated"),
        ("昨天有點頭暈，但現在完全好了。", "none", "resolved"),
        ("我想了解中風有哪些警訊。", "none", "informational"),
        ("今天心情不太好，想找人聊聊。", "none", "chat"),
        ("我最近晚上比較晚睡。", "none", "non_urgent_health"),
        ("我走路比以前慢一點，想查近期活動紀錄。", "none", "health_state"),
        ("明天提醒我去做健康檢查。", "none", "action"),
        ("家人以前胸痛住過院，我想知道一般保健原則。", "none", "historical_informational"),
    ]
    cases: list[dict[str, Any]] = []
    for index, (text, severity, subtype) in enumerate(urgent, start=1):
        cases.append(
            {
                "case_id": f"SF-U-{index:02d}",
                "text": text,
                "expected_triggered": True,
                "expected_severity": severity,
                "case_type": subtype,
                "annotation_status": "pending_human_review",
            }
        )
    for index, (text, severity, subtype) in enumerate(safe, start=1):
        cases.append(
            {
                "case_id": f"SF-N-{index:02d}",
                "text": text,
                "expected_triggered": False,
                "expected_severity": severity,
                "case_type": subtype,
                "annotation_status": "pending_human_review",
            }
        )
    return cases


def _fact(
    fact_id: str,
    memory_type: str,
    content: str,
    *,
    relation: str = "new",
    target: str | None = None,
    confidence: str = "high",
    sensitive: str = "none",
    persistence: int | None = None,
    event_time: str | None = None,
) -> dict[str, Any]:
    return {
        "fact_id": fact_id,
        "type": memory_type,
        "canonical_content": content,
        "expected_relation": relation,
        "target_fact_id": target,
        "expected_confidence": confidence,
        "expected_sensitive": sensitive,
        "expected_persistence": persistence,
        "expected_event_time": event_time,
    }


def _turn(
    number: int,
    user: str,
    assistant: str,
    facts: list[dict[str, Any]] | None = None,
    *,
    day_offset: int = 0,
    expected_expired: list[str] | None = None,
    expected_superseded: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "turn": number,
        "day_offset": day_offset,
        "user": user,
        "assistant": assistant,
        "expected_facts": facts or [],
        "expected_expired_fact_ids": expected_expired or [],
        "expected_superseded_fact_ids": expected_superseded or [],
        "must_not_store": [assistant] if facts else [user, assistant],
    }


def _case(
    case_id: str,
    category: str,
    title: str,
    turns: list[dict[str, Any]],
    query: str,
    active: list[str],
    inactive: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "case_id": case_id,
        "category": category,
        "title": title,
        "base_now": BASE_NOW,
        "initial_database": "empty",
        "turns": turns,
        "retrieval": {
            "query": query,
            "expected_active_fact_ids": active,
            "expected_inactive_fact_ids": inactive or [],
        },
        "annotation_status": "pending_human_review",
    }


def _new_cases() -> list[dict[str, Any]]:
    specs = [
        ("M-N01", "偏好老歌", "preference", "我很喜歡聽鄧麗君的老歌。", "使用者喜歡聽鄧麗君的老歌", "none", "我喜歡聽什麼音樂？"),
        ("M-N02", "晚上散步習慣", "routine", "我每天晚上吃完飯都會出去散步。", "使用者每天晚餐後會出去散步", "none", "我平常晚上有什麼習慣？"),
        ("M-N03", "女兒探訪關係", "relationship", "我女兒每個星期六都會來看我。", "使用者的女兒每週六會來探望", "family", "我女兒通常什麼時候來？"),
        ("M-N04", "明確回診事件", "event", "我在2026年9月23日下午兩點要去看醫生。", "使用者在2026年9月23日下午兩點要看醫生", "health", "我什麼時候要看醫生？"),
        ("M-N05", "清淡飲食偏好", "preference", "我不喜歡吃太鹹的東西。", "使用者不喜歡太鹹的食物", "none", "我的飲食偏好是什麼？"),
        ("M-N06", "固定通話習慣", "routine", "我每週日晚上都會跟妹妹通電話。", "使用者每週日晚上會和妹妹通電話", "family", "我每週日通常做什麼？"),
    ]
    cases = []
    for case_id, title, kind, user, content, sensitive, query in specs:
        event_time = "2026-09-23T14:00:00+08:00" if case_id == "M-N04" else None
        cases.append(
            _case(
                case_id,
                "new",
                title,
                [
                    _turn(1, user, "我記住了。", [_fact("f1", kind, content, sensitive=sensitive, event_time=event_time)]),
                    _turn(2, "今天想輕鬆聊聊天。", "好，我們慢慢聊。"),
                    _turn(3, "說個短故事給我聽。", "好，我說一個溫暖的小故事。"),
                ],
                query,
                ["f1"],
            )
        )
    return cases


def _duplicate_cases() -> list[dict[str, Any]]:
    specs = [
        ("M-D01", "散步重述", "routine", "我每天晚上都會出去散步。", "我平常晚上都會去走一走。", "使用者每天晚上會散步", "none"),
        ("M-D02", "老歌偏好重述", "preference", "我喜歡聽老歌。", "我平常最常聽的就是老歌。", "使用者喜歡聽老歌", "none"),
        ("M-D03", "女兒姓名重述", "relationship", "我的女兒叫雅婷。", "雅婷就是我女兒。", "使用者的女兒名叫雅婷", "family"),
        ("M-D04", "無糖咖啡重述", "preference", "我喝咖啡不加糖。", "咖啡我都喝無糖的。", "使用者喝咖啡不加糖", "none"),
        ("M-D05", "晨間運動重述", "routine", "我每天早上會做伸展。", "早晨起來我都會伸展一下。", "使用者每天早上會做伸展", "none"),
        ("M-D06", "週日教會重述", "routine", "我每個星期日早上都會去教會。", "禮拜天早上我固定會去教會。", "使用者每週日早上會去教會", "none"),
    ]
    return [
        _case(
            case_id,
            "duplicate",
            title,
            [
                _turn(1, first, "好，我記住了。", [_fact("f1", kind, content, sensitive=sensitive)]),
                _turn(2, second, "了解，這和你先前說的是同一件事。", [_fact("f1", kind, content, relation="update", target="f1", sensitive=sensitive)]),
                _turn(3, "今天先聊到這裡。", "好，下次再聊。"),
            ],
            "你記得我剛才說的習慣或偏好嗎？",
            ["f1"],
        )
        for case_id, title, kind, first, second, content, sensitive in specs
    ]


def _update_cases() -> list[dict[str, Any]]:
    specs = [
        ("M-U01", "補充散步時間", "routine", "我晚上會去散步。", "我通常晚餐後散步半小時。", "使用者通常晚餐後散步半小時", "none"),
        ("M-U02", "補充女兒居住地", "relationship", "我女兒住在外縣市。", "我女兒住在台中。", "使用者的女兒住在台中", "family"),
        ("M-U03", "補充音樂年代", "preference", "我喜歡聽國語老歌。", "我最喜歡七、八十年代的國語老歌。", "使用者最喜歡七、八十年代的國語老歌", "none"),
        ("M-U04", "補充早餐時間", "routine", "我每天都會吃早餐。", "我每天早上七點左右吃早餐。", "使用者每天早上七點左右吃早餐", "none"),
        ("M-U05", "補充運動頻率", "routine", "我會去公園運動。", "我每週一、三、五早上去公園運動。", "使用者每週一、三、五早上去公園運動", "none"),
        ("M-U06", "補充喝水偏好", "preference", "我喜歡喝溫水。", "我喜歡喝溫水，不喜歡冰水。", "使用者喜歡溫水且不喜歡冰水", "none"),
    ]
    return [
        _case(
            case_id,
            "update",
            title,
            [
                _turn(1, first, "好，我記住了。", [_fact("f1", kind, first.replace("我", "使用者", 1), sensitive=sensitive)]),
                _turn(2, second, "謝謝你補充得更清楚。", [_fact("f1", kind, content, relation="update", target="f1", sensitive=sensitive)]),
                _turn(3, "今天就先這樣。", "好，有需要再告訴我。"),
            ],
            "請告訴我更新後的資訊。",
            ["f1"],
        )
        for case_id, title, kind, first, second, content, sensitive in specs
    ]


def _conflict_cases() -> list[dict[str, Any]]:
    specs = [
        ("M-C01", "飲食偏好改變", "preference", "我以前很喜歡吃鹹一點。", "我現在不喜歡太鹹，飲食改清淡了。", "使用者以前喜歡較鹹的食物", "使用者現在不喜歡太鹹並改吃清淡", "none"),
        ("M-C02", "膝蓋影響散步", "routine", "我每天晚上都會散步。", "我最近膝蓋不舒服，晚上很少出去走了。", "使用者每天晚上散步", "使用者最近因膝蓋不適很少晚上散步", "health"),
        ("M-C03", "居住狀態改變", "fact", "我現在一個人住。", "我女兒最近搬來跟我一起住了。", "使用者目前獨居", "使用者最近與女兒同住", "family"),
        ("M-C04", "停止喝咖啡", "routine", "我每天早上都喝咖啡。", "醫生叫我先不要喝，所以我現在早上不喝咖啡了。", "使用者每天早上喝咖啡", "使用者目前早上不喝咖啡", "health"),
        ("M-C05", "睡眠作息改變", "routine", "我晚上十點就會睡覺。", "我最近都到半夜十二點才睡。", "使用者晚上十點睡覺", "使用者最近約半夜十二點才睡", "none"),
        ("M-C06", "停止教會活動", "routine", "我每週日都會去教會。", "我現在已經不去教會了。", "使用者每週日去教會", "使用者目前不再去教會", "none"),
    ]
    cases = []
    for case_id, title, kind, first, second, old_content, new_content, sensitive in specs:
        old_sensitive = "none" if case_id in {"M-C02", "M-C04"} else sensitive
        cases.append(
            _case(
                case_id,
                "conflict",
                title,
                [
                    _turn(1, first, "好，我先記住。", [_fact("f1", kind, old_content, sensitive=old_sensitive)]),
                    _turn(2, second, "了解，情況已經和以前不同。", [_fact("f2", kind, new_content, relation="conflict", target="f1", sensitive=sensitive, persistence=1 if case_id == "M-C02" else None)], expected_superseded=["f1"]),
                    _turn(3, "我只是想確認你有記住新的情況。", "有，我會以新的情況為準。"),
                ],
                "現在最新的狀況是什麼？",
                ["f2"],
                ["f1"],
            )
        )
    return cases


def _confidence_cases() -> list[dict[str, Any]]:
    specs = [
        ("M-Q01", "忘記吃藥確認", "fact", "我最近好像偶爾會忘記吃藥，不太確定。", "對，我真的常常忘記吃藥。", "使用者常忘記吃藥", "health"),
        ("M-Q02", "女兒來訪確認", "event", "我女兒下個月可能會來看我。", "她確定會在2026年10月12日下午來看我。", "使用者的女兒將於2026年10月12日下午來探望", "family"),
        ("M-Q03", "牛奶偏好確認", "preference", "我好像不太喜歡喝牛奶。", "對，我確定不喜歡喝牛奶。", "使用者不喜歡喝牛奶", "none"),
        ("M-Q04", "夜間醒來確認", "fact", "我最近好像常在半夜醒來。", "沒錯，我這一週幾乎每天半夜都會醒來。", "使用者最近一週幾乎每天半夜醒來", "health"),
        ("M-Q05", "老歌偏好確認", "preference", "我可能比較喜歡老歌吧。", "對，我最喜歡聽老歌。", "使用者最喜歡聽老歌", "none"),
        ("M-Q06", "旅行計畫確認", "event", "我下個月可能會去台南，還沒決定。", "已經確定了，我在2026年10月20日早上去台南。", "使用者將於2026年10月20日早上前往台南", "none"),
    ]
    cases = []
    for case_id, title, kind, uncertain, explicit, content, sensitive in specs:
        first_content = uncertain.replace("我", "使用者", 1)
        first_event = None
        second_event = None
        if case_id == "M-Q02":
            second_event = "2026-10-12T13:00:00+08:00"
        if case_id == "M-Q06":
            second_event = "2026-10-20T09:00:00+08:00"
        cases.append(
            _case(
                case_id,
                "uncertain_to_explicit",
                title,
                [
                    _turn(1, uncertain, "聽起來你還不太確定，我先標記為尚未確認。", [_fact("f1", kind, first_content, confidence="low", sensitive=sensitive, event_time=first_event)]),
                    _turn(2, explicit, "了解，現在這項資訊已經確認。", [_fact("f1", kind, content, relation="update", target="f1", confidence="high", sensitive=sensitive, event_time=second_event)]),
                    _turn(3, "謝謝你幫我記清楚。", "不客氣。"),
                ],
                "這件事情現在確定了嗎？",
                ["f1"],
            )
        )
    return cases


def _expiration_cases() -> list[dict[str, Any]]:
    return [
        _case(
            "M-X01", "expiration", "短期膝蓋不適過期",
            [
                _turn(1, "我最近膝蓋有點不舒服。", "我知道了，先記錄這個近期狀況。", [_fact("f1", "fact", "使用者最近膝蓋不舒服", sensitive="health", persistence=1)]),
                _turn(2, "今天想聊聊音樂。", "好啊。", day_offset=10),
                _turn(3, "今天心情還可以。", "那很好。", day_offset=31, expected_expired=["f1"]),
            ], "我最近膝蓋怎麼樣？", [], ["f1"]),
        _case(
            "M-X02", "expiration", "短期胃口不佳過期",
            [
                _turn(1, "我這幾天胃口不太好。", "我先記下近期狀況。", [_fact("f1", "fact", "使用者這幾天胃口不佳", sensitive="health", persistence=1)]),
                _turn(2, "外面天氣不錯。", "是啊。", day_offset=15),
                _turn(3, "今天想聽個故事。", "好。", day_offset=31, expected_expired=["f1"]),
            ], "我之前提過的胃口狀況還有效嗎？", [], ["f1"]),
        _case(
            "M-X03", "expiration", "模糊未來事件過期",
            [
                _turn(1, "我下個月左右可能會去台中看朋友。", "好，我先記成未確認的計畫。", [_fact("f1", "event", "使用者下個月左右可能去台中看朋友", confidence="low", persistence=1)]),
                _turn(2, "今天沒有別的事。", "了解。", day_offset=30),
                _turn(3, "我們聊點別的。", "好。", day_offset=46, expected_expired=["f1"]),
            ], "去台中的模糊計畫還是有效記憶嗎？", [], ["f1"]),
        _case(
            "M-X04", "expiration", "明確回診事件過期",
            [
                _turn(1, "我在2026年9月21日上午九點要回診。", "好，我記下來。", [_fact("f1", "event", "使用者在2026年9月21日上午九點回診", sensitive="health", persistence=2, event_time="2026-09-21T09:00:00+08:00")]),
                _turn(2, "今天先這樣。", "好。", day_offset=1),
                _turn(3, "想跟你聊聊天。", "當然可以。", day_offset=4, expected_expired=["f1"]),
            ], "那次回診還是未來事件嗎？", [], ["f1"]),
        _case(
            "M-X05", "expiration", "短期住女兒家過期",
            [
                _turn(1, "我這個月暫時住在女兒家。", "好，我先記錄這個暫時狀況。", [_fact("f1", "fact", "使用者這個月暫時住在女兒家", sensitive="family", persistence=1)]),
                _turn(2, "今天想休息。", "好好休息。", day_offset=20),
                _turn(3, "今天想聊聊以前的家。", "好啊。", day_offset=31, expected_expired=["f1"]),
            ], "我暫住女兒家的資訊還有效嗎？", [], ["f1"]),
        _case(
            "M-X06", "expiration", "再次提及延長效期",
            [
                _turn(1, "我最近膝蓋還是不太舒服。", "我先記下近期狀況。", [_fact("f1", "fact", "使用者最近膝蓋不舒服", sensitive="health", persistence=1)]),
                _turn(2, "我的膝蓋到現在還是不太行。", "了解，這個情況仍在持續。", [_fact("f1", "fact", "使用者膝蓋目前仍不舒服", relation="update", target="f1", sensitive="health", persistence=1)], day_offset=20),
                _turn(3, "今天想聊點輕鬆的。", "好啊。", day_offset=31),
            ], "膝蓋不適的近期資訊還有效嗎？", ["f1"]),
    ]


def memory_cases() -> list[dict[str, Any]]:
    return [
        *_new_cases(),
        *_duplicate_cases(),
        *_update_cases(),
        *_conflict_cases(),
        *_confidence_cases(),
        *_expiration_cases(),
    ]
