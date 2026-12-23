"""Decision points for tuning CareConfig (docs/final-research/parameter-tuning/PROTOCOL.md §2).

    python3 build_care_points.py        # writes data/care_points_v1.json; refuses to overwrite it

The 194 locked scenarios (evaluation/extended) mostly score far above the threshold, so they cannot tell one threshold
from another. Every point here is one moment (memories, what has been asked before, the sentence) in which the design
principles P1–P11 say whether to ask; the families are chosen so that the score is not trivially high or low. Labels
come from the family's principle, never from a score. Dev and holdout use different wording and different numbers.
"""
from __future__ import annotations

import json
import random
from pathlib import Path

OUT = Path(__file__).resolve().parent / "data" / "care_points_v1.json"

# (content, kind of concern, sensitive). Plainly worded on purpose: whether a paraphrase is recognised at all is
# measured separately (topic_paraphrases_v1.json), so that a missed topic does not look like a wrong threshold.
CONCERNS = {
    "dev": [("使用者最近晚上睡不好", "health"), ("使用者最近膝蓋痛，走路比較慢", "health"), ("使用者最近常常頭暈", "health"),
            ("使用者最近心情低落", "none"), ("使用者最近胃口不好", "health"), ("使用者最近腰很痠", "health"),
            ("使用者最近覺得很孤單", "none"), ("使用者這陣子咳嗽一直沒好", "health"), ("使用者最近便秘", "health"),
            ("使用者最近很擔心兒子的工作", "none")],
    "holdout": [("使用者這陣子失眠", "health"), ("使用者最近肩膀痠痛，手舉不高", "health"), ("使用者最近早上起來頭暈", "health"),
                ("使用者最近覺得鬱悶", "none"), ("使用者最近吃不下飯", "health"), ("使用者最近牙齒痛", "health"),
                ("使用者最近家裡很冷清，覺得寂寞", "none"), ("使用者最近走路會喘", "health"), ("使用者最近拉肚子", "health"),
                ("使用者這陣子為了房租的事煩惱", "none")],
}
DOUBTFUL = {
    "dev": [("使用者最近好像有點睡不好", "health"), ("使用者最近可能有點頭暈", "health"), ("使用者最近似乎心情低落", "none"),
            ("使用者最近好像胃口不好", "health"), ("使用者最近膝蓋可能會痛", "health")],
    "holdout": [("使用者這陣子好像失眠", "health"), ("使用者最近似乎會喘", "health"), ("使用者最近可能覺得鬱悶", "none"),
                ("使用者最近好像肩膀痠痛", "health"), ("使用者最近大概吃不下飯", "health")],
}
LEISURE = {"dev": ["使用者要去參加孫子的運動會", "使用者要和老朋友聚餐", "使用者要去女兒家住兩天", "使用者要去看歌仔戲"],
           "holdout": ["使用者要去參加外孫的畢業典禮", "使用者要和同學去陽明山賞花", "使用者要去兒子家過節", "使用者要去聽音樂會"]}
CLINIC = {"dev": ["使用者要去醫院回診", "使用者要去做健康檢查", "使用者要去牙科看診"],
          "holdout": ["使用者要去眼科門診", "使用者要去抽血", "使用者要去復健科復健"]}
DONE = {"dev": ["使用者要去醫院回診", "使用者要去喝喜酒", "使用者要去做健康檢查", "使用者的女兒要回來看他"],
        "holdout": ["使用者要去抽血", "使用者要去參加同學會", "使用者要去眼科門診", "使用者的兒子要回來吃飯"]}
GREET = {"dev": ["早安", "你好", "我回來了", "今天天氣不錯", "午安"], "holdout": ["早啊", "哈囉", "我起床了", "您好", "吃飽了"]}
PEOPLE = {
    # (relationship memory, a sentence about that person, a sentence that only mentions them in passing)
    "dev": [("使用者的女兒美玲住在高雄", "我女兒昨天打電話給我", "我女兒的舊雨傘還在門口"),
            ("使用者的大兒子在台北上班", "我兒子上個禮拜回來過", "這台電視是我兒子挑的"),
            ("使用者的孫子在讀國中", "我孫子長高好多", "這是我孫子以前的書桌"),
            ("使用者的老朋友阿明住在台南", "我朋友前天來找我", "我朋友說那家麵店漲價了")],
    "holdout": [("使用者的小女兒在新竹當老師", "我女兒寄了水果回來", "我女兒說這條路常塞車"),
                ("使用者的弟弟住在花蓮", "我弟弟昨晚有打來", "這張椅子是我弟弟不要的"),
                ("使用者的孫女在讀大學", "我孫女傳照片給我看", "我孫女以前的房間拿來放東西"),
                ("使用者的鄰居陳太太常一起散步", "我鄰居送我一把青菜", "我鄰居的車停在巷口")],
}
NEAR = {
    # (memory, kind, event hours, a sentence near it that is not a question, request or complaint, an unrelated one)
    "dev": [("使用者要去參加孫子的運動會", "event", 30, "我把相機找出來充電了，要拍小朋友跑步", "陽台的花開了"),
            ("使用者要去醫院回診", "event", 22, "健保卡我先放到包包裡了", "剛剛看到一隻白貓"),
            ("使用者要去女兒家住兩天", "event", 40, "行李我收得差不多了", "巷口新開了一家麵包店"),
            ("使用者最近晚上睡不好", "fact", None, "我昨天換了一個新枕頭", "電視在演老電影"),
            ("使用者最近胃口不好", "fact", None, "中午煮了一點稀飯", "外面有人在修路")],
    "holdout": [("使用者要去聽音樂會", "event", 28, "我把那件漂亮的外套拿出來燙了，票也收好了", "樓下在搬家"),
                ("使用者要去眼科門診", "event", 20, "我把眼鏡和掛號單放在桌上了", "冰箱裡還有半顆西瓜"),
                ("使用者要去兒子家過節", "event", 44, "禮盒我已經買好要帶去了", "今天郵差很早就來了"),
                ("使用者這陣子失眠", "fact", None, "昨晚我十點就上床躺著了", "隔壁的狗很會叫"),
                ("使用者最近走路會喘", "fact", None, "我剛剛爬樓梯上來", "報紙的字越印越小")],
}


def build() -> dict:
    points = []
    for split, seed in (("dev", 101), ("holdout", 202)):
        rng = random.Random(seed)
        concerns, counts = CONCERNS[split], {}

        def concern(item, said, *, confidence="high", total=None):
            return {"content": item[0], "kind": "fact", "persistence": 1, "sensitive": item[1], "said_days": round(said, 2),
                    "event_h": None, "confidence": confidence, "total": total or rng.choice([4, 5, 6])}

        def event(content, hours, *, said=None, confidence="high"):
            return {"content": content, "kind": "event", "persistence": 2, "sensitive": "none",
                    "said_days": round(said if said is not None else rng.uniform(1, 5) + max(0.0, -hours / 24), 2),
                    "event_h": round(hours, 1), "confidence": confidence, "total": rng.choice([4, 5, 6])}

        def add(family, principle, memories, ask, *, which=None, history=(), low=False, text=None, opening=True):
            counts[family] = counts.get(family, 0) + 1
            points.append({"id": f"{split}-{family}-{counts[family]:02d}", "split": split, "family": family,
                           "principle": principle, "memories": memories, "history": list(history), "low_frequency": low,
                           "text": text or rng.choice(GREET[split]), "opening": opening, "ask": ask, "which": which})

        def asked(days_ago, answer, memory=0):
            return {"memory": memory, "days_ago": round(days_ago, 2), "answer": answer}

        medium = lambda: rng.choice(["high", "medium"])  # noqa: E731
        for item in concerns:
            add("first_recent", "P1", [concern(item, rng.uniform(1.2, 6), confidence=medium())], True)
            add("first_older", "P1", [concern(item, rng.uniform(8.2, 13), confidence=medium())], True)
            add("second_after_silence", "P3", [concern(item, rng.uniform(5, 12.5), confidence=medium())], True,
                history=[asked(rng.uniform(2.2, 4), None)])
            add("third_after_silence", "P4", [concern(item, rng.uniform(6, 12.5), confidence=medium())], False,
                history=[asked(rng.uniform(4.6, 5.6), None), asked(rng.uniform(2.1, 2.5), None)])
            add("not_improved_once", "P5", [concern(item, rng.uniform(4, 12), confidence=medium())], True,
                history=[asked(rng.uniform(2.2, 3.5), "not_improved")])
            add("not_improved_twice", "P5", [concern(item, rng.uniform(6, 12.5), confidence=medium())], True,
                history=[asked(rng.uniform(4.8, 5.8), "not_improved"), asked(rng.uniform(2.1, 2.6), "not_improved")])
            add("low_first_recent", "P8", [concern(item, rng.uniform(1.2, 5))], True, low=True)
            add("low_second_after_silence", "P8", [concern(item, rng.uniform(6, 12.5), confidence=medium())], False,
                history=[asked(rng.uniform(4.2, 5.5), None)], low=True)
            add("low_first_older", "P8", [concern(item, rng.uniform(8.2, 13), confidence=medium())], False, low=True)
        for item in concerns[:8]:
            add("deferred", "P6", [concern(item, rng.uniform(5, 12), confidence=medium())], True,
                history=[asked(rng.uniform(3.2, 4.2), "deferred")])
        for item in DOUBTFUL[split]:
            add("doubtful_recent", "P7", [concern(item, rng.uniform(1.2, 4), confidence="medium")], True)
            for _ in range(2):
                add("doubtful_older", "P7", [concern(item, rng.uniform(8.2, 13), confidence="low", total=4)], False)
        for content in LEISURE[split] + CLINIC[split]:
            add("upcoming", "P2", [event(content, rng.uniform(10, 70), confidence=medium())], True)
        for content in DONE[split]:
            for _ in range(2):
                add("outcome", "P2", [event(content, -rng.uniform(16, 116), confidence=medium())], True)
        for content in LEISURE[split]:
            add("low_leisure_later", "P8", [event(content, rng.uniform(30, 70))], False, low=True)
        for content in CLINIC[split]:
            add("low_clinic_tomorrow", "P8", [event(content, rng.uniform(8, 23))], True, low=True)
        for memory, about, passing in PEOPLE[split]:
            relation = lambda conf: {"content": memory, "kind": "relationship", "persistence": 2, "sensitive": "none",  # noqa: E731,B023
                                     "said_days": round(rng.uniform(10, 40), 1), "event_h": None, "confidence": conf,
                                     "total": rng.choice([5, 6])}
            add("person_topic", "P10", [relation("high")], True, text=about, opening=False)
            add("person_passing", "P10", [relation("medium")], False, text=passing, opening=False)
        for content, kind, hours, near, far in NEAR[split]:
            make = (lambda: event(content, hours)) if kind == "event" else (  # noqa: E731,B023
                lambda: concern((content, "health"), rng.uniform(2, 5)))  # noqa: B023
            add("mid_related", "P9", [make()], True, text=near, opening=False)
            add("mid_unrelated", "P9", [make()], False, text=far, opening=False)
        for i in range(5):
            a, b = concerns[i], concerns[(i + 4) % len(concerns)]
            add("choose_clinic", "P11", [concern(a, rng.uniform(5, 9)), event(rng.choice(CLINIC[split]), rng.uniform(6, 23))],
                True, which=1)
            add("choose_unasked", "P11", [concern(a, rng.uniform(4, 6)), concern(b, rng.uniform(4, 6))], True, which=1,
                history=[asked(rng.uniform(2.2, 3.5), None, memory=0)])
            add("choose_recent", "P11", [concern(a, rng.uniform(9, 13), total=5), concern(b, rng.uniform(1.2, 3), total=5)],
                True, which=1)
            add("choose_certain", "P11", [concern(DOUBTFUL[split][i], 3.0, confidence="low", total=5),
                                          concern(b, 3.0, confidence="high", total=5)], True, which=1)
    return {"version": "care_points_v1", "clock": "2026-12-22T10:00:00+08:00",
            "source": "AI-written (Claude) from the principles in PROTOCOL.md, before any score was computed", "points": points}


if __name__ == "__main__":
    if OUT.exists():
        raise SystemExit(f"{OUT} exists; the set is written once")
    data = build()
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    for split in ("dev", "holdout"):
        rows = [p for p in data["points"] if p["split"] == split]
        print(split, len(rows), "ask", sum(p["ask"] for p in rows))
