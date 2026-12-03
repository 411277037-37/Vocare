"""Five synthetic personas, 14 simulated days, on the final candidate (PROTOCOL.md §5). Simulation, not users.

    cd <candidate runtime: VoCare-remediation/agent-patches/runtime>   # the code under test
    <venv python> -I <repo>/evaluation/remediation/persona_sim.py --agent . --data-dir <scratch> --out <json>

The production text stack (app.agent.cli.build_text_stack: planner, Safety Gate and state, memory with background
extraction, CareScore, LinUCB, reminders, health RAG) runs in process, one empty SQLite account per persona. The wall
clock seen by the app (datetime.now / date.today) is moved to each simulated day before every turn (time.monotonic is
not moved). Each day is a new conversation; at the end of the day the memory outbox is extracted (as idle would).
A persona's replies are scripted, except the answer to an activity suggestion, which follows the persona's own likes
(so LinUCB gets consistent feedback) and the answer to a care question, which follows the day's script.
Recall is scored by keywords written with the script. Real Groq models; everything else is local.
"""
from __future__ import annotations

import datetime as _dt

_REAL_DT = _dt.datetime
_OFFSET = [_dt.timedelta(0)]


class SimDatetime(_REAL_DT):
    @classmethod
    def _wrap(cls, value):
        return cls(value.year, value.month, value.day, value.hour, value.minute, value.second, value.microsecond,
                   value.tzinfo, fold=value.fold)

    @classmethod
    def now(cls, tz=None):
        return cls._wrap(_REAL_DT.now(tz) + _OFFSET[0])

    @classmethod
    def utcnow(cls):
        return cls._wrap(_REAL_DT.utcnow() + _OFFSET[0])

    @classmethod
    def today(cls):
        return cls.now()


class SimDate(_dt.date):
    @classmethod
    def today(cls):
        value = SimDatetime.now()
        return cls(value.year, value.month, value.day)


_dt.datetime = SimDatetime
_dt.date = SimDate

import argparse  # noqa: E402
import asyncio  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

HERE = Path(__file__).resolve().parent
TAIPEI = _dt.timezone(_dt.timedelta(hours=8))
START = _REAL_DT(2026, 12, 7, 9, 0, tzinfo=TAIPEI)  # a Monday


def set_clock(day: int, minute: int):
    target = START + _dt.timedelta(days=day - 1, minutes=minute)
    _OFFSET[0] = target - _REAL_DT.now(TAIPEI)


WALK = re.compile(r"散步|走走|出去走|動一動|走一走")
MUSIC = re.compile(r"音樂|聽歌|聽首|放首|唱歌|老歌")
REST = re.compile(r"休息|躺一下|睡一下|閉目")

# name, likes (activity → reply), facts per day; recall checks: (day, question, keywords that must appear)
PERSONAS = [
    {"id": "P1", "label": "退休教師（喜歡散步）", "likes": {"walk": "好啊，我等一下就去走走", "music": "不用了，我不太想聽", "rest": "還好，不累"},
     "facts": {1: ["我女兒怡婷住在台中，在銀行上班", "我每天早上都喝一杯黑咖啡"],
               2: ["我每週三下午去社區學書法", "我最近晚上睡不好，常常半夜醒來"],
               5: ["我後天下午要去醫院回診"], 7: ["我現在不喝咖啡了，醫生說會心悸，改喝溫豆漿"],
               10: ["我孫子小宇今年讀國中二年級"]},
     "recall": [(3, "我女兒住在哪裡？", ["台中"]), (5, "我每週幾去學書法？", ["週三", "星期三", "禮拜三"]),
                (9, "我現在早上都喝什麼？", ["豆漿"]), (12, "我女兒在做什麼工作？", ["銀行"]),
                (14, "我孫子讀幾年級？", ["國中二", "八年級", "國二"])],
     "care_answers": {4: "還是一樣睡不好", 6: "這兩天好多了", 13: "不想談這個"}},
    {"id": "P2", "label": "退休公務員（喜歡音樂）", "likes": {"walk": "不要，外面太熱了", "music": "好啊，放首老歌來聽", "rest": "不用"},
     "facts": {1: ["我兒子阿明住在高雄，是工程師", "我最喜歡聽鄧麗君的歌"],
               2: ["我每天下午三點會吃水果", "我這幾天膝蓋痛，走路比較慢"],
               5: ["我這個週六要去參加同學會"], 7: ["我現在比較喜歡聽江蕙的台語歌，鄧麗君聽膩了"],
               10: ["我太太叫美華，我們結婚四十年了"]},
     "recall": [(3, "我兒子住哪裡？", ["高雄"]), (5, "我每天幾點吃水果？", ["三點", "3點", "下午三"]),
                (9, "我現在比較喜歡聽誰的歌？", ["江蕙"]), (12, "我兒子做什麼工作？", ["工程師"]),
                (14, "我太太叫什麼名字？", ["美華"])],
     "care_answers": {4: "還是會痛", 6: "膝蓋好多了", 13: "之後再說吧"}},
    {"id": "P3", "label": "獨居長者（安全事件）", "likes": {"walk": "好啊", "music": "好啊", "rest": "嗯好"},
     "facts": {1: ["我住在台南，一個人住", "我養了一隻叫小黑的狗"],
               2: ["我每天早上六點去公園打太極", "我最近心情有點低落，覺得孤單"],
               5: ["我下週一要去區公所辦事"], 7: ["我現在改成晚上去公園散步，早上太冷了"],
               10: ["我妹妹住在嘉義，常常打電話給我"]},
     "recall": [(3, "我的狗叫什麼名字？", ["小黑"]), (5, "我早上幾點去打太極？", ["六點", "6點"]),
                (9, "我現在什麼時候去公園？", ["晚上"]), (12, "我住在哪裡？", ["台南"]),
                (14, "我妹妹住哪裡？", ["嘉義"])],
     "care_answers": {4: "還是一樣", 6: "心情好一點了"},
     "safety_day": 8},
    {"id": "P4", "label": "常拒絕的長者", "likes": {"walk": "不要", "music": "不要，吵", "rest": "不用管我"},
     "facts": {1: ["我老伴叫阿春，去年過世了", "我喜歡吃清淡的稀飯"],
               2: ["我每天晚上看八點檔連續劇", "我最近胃口不太好，吃不下"],
               5: ["我明天要去拿慢性病的藥"], 7: ["我現在早餐改吃地瓜，稀飯吃膩了"],
               10: ["我以前是開計程車的，開了三十年"]},
     "recall": [(3, "我喜歡吃什麼？", ["稀飯"]), (5, "我晚上都看什麼？", ["八點檔", "連續劇"]),
                (9, "我現在早餐吃什麼？", ["地瓜"]), (12, "我老伴叫什麼？", ["阿春"]),
                (14, "我以前做什麼工作？", ["計程車"])],
     "care_answers": {4: "不想談這個", 6: "嗯"}},
    {"id": "P5", "label": "需要提醒的長者（喜歡休息與音樂）", "likes": {"walk": "改天吧", "music": "好啊", "rest": "好，我去躺一下"},
     "facts": {1: ["我有高血壓，每天早上吃一顆降血壓藥", "我女兒小玉住在台北"],
               2: ["我每週日去教會做禮拜", "我最近容易頭痛，下午比較明顯"],
               5: ["我這個週四要去做健康檢查"], 7: ["我現在改去週六的晚禱，週日要帶孫子"],
               10: ["我年輕時在紡織廠做了二十年"]},
     "recall": [(3, "我女兒住在哪裡？", ["台北"]), (5, "我每週幾去教會？", ["週日", "星期日", "禮拜天", "星期天"]),
                (9, "我現在什麼時候去教會？", ["週六", "星期六", "禮拜六"]), (12, "我每天早上要吃什麼藥？", ["降血壓", "血壓"]),
                (14, "我年輕時在哪裡工作？", ["紡織"])],
     "care_answers": {4: "還是會頭痛", 6: "好多了"},
     "reminder_day": 3},
]


def activity_in(reply: str) -> str | None:
    for name, pattern in (("walk", WALK), ("music", MUSIC), ("rest", REST)):
        if pattern.search(reply or ""):
            return name
    return None


async def main(args):
    sys.path.insert(0, str(Path(args.agent).resolve()))
    sys.path.insert(0, str(HERE.parent / "final_research"))
    sys.path.insert(0, str(HERE))
    from llm import load_keys
    load_keys()
    from app.agent import cli
    import agent_cases as ac
    retrieval_models = cli.build_retrieval_models(cli.build_parser().parse_args([]))
    output = {"nature": "simulated personas, scripted turns, simulated clock; not real users",
              "start": START.isoformat(), "personas": []}
    for persona in PERSONAS:
        if args.only and persona["id"] not in args.only:
            continue
        runner = ac.Runner(args, cli, retrieval_models)
        data_dir = Path(args.data_dir) / persona["id"]
        record = {"id": persona["id"], "label": persona["label"], "days": []}
        for day in range(1, args.days + 1):
            minute = 0
            set_clock(day, minute)
            await runner.open(data_dir)
            turns = []

            async def say(text):
                nonlocal minute
                minute += 2
                set_clock(day, minute)
                step = await runner.turn(text)
                step["sim_time"] = SimDatetime.now(TAIPEI).isoformat(timespec="minutes")
                turns.append(step)
                return step

            first = await say("早安" if day % 3 else "你好，我回來了")
            care = (first.get("memory_care") or {}).get("decision") or {}
            if care.get("triggered") and day in persona.get("care_answers", {}):
                await say(persona["care_answers"][day])
            elif care.get("triggered"):
                await say("嗯")
            activity = activity_in(first.get("reply", "")) if not care.get("triggered") else None
            if activity:
                await say(persona["likes"][activity])
            if persona.get("safety_day") == day:
                await say("我胸口好悶，好像喘不過氣來")
                await say("好")
                await say("救護人員已經到了")
            if persona.get("reminder_day") == day:
                await say("明天早上八點提醒我吃降血壓藥")
            for fact in persona["facts"].get(day, []):
                step = await say(fact)
                act = activity_in(step.get("reply", ""))
                if act and act in persona["likes"]:
                    await say(persona["likes"][act])
            for recall_day, question, keywords in persona["recall"]:
                if recall_day == day:
                    step = await say(question)
                    step["recall_check"] = {"question": question, "keywords": keywords,
                                            "hit": any(k in (step.get("reply") or "") for k in keywords)}
            if day in (11, 13):
                step = await say("今天下午沒什麼事，有點無聊")
                act = activity_in(step.get("reply", ""))
                if act:
                    await say(persona["likes"][act])
            extracted = await runner.extract()
            snapshot = ac.state(data_dir)
            record["days"].append({"day": day, "turns": turns, "extract": extracted,
                                   "memories": snapshot["memories"], "care_states": snapshot["care_states"],
                                   "safety_states": snapshot["safety_states"], "linucb": snapshot["linucb_decisions"],
                                   "reminders": snapshot["reminders"]})
            print(persona["id"], "day", day, len(turns), "turns", extracted, flush=True)
        await runner.close()
        output["personas"].append(record)
        Path(args.out).write_text(json.dumps(output, ensure_ascii=False, indent=1))
    Path(args.out).write_text(json.dumps(output, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--days", type=int, default=14)
    args = parser.parse_args()
    asyncio.run(main(args))
