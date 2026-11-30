"""Jokes from a short checked list instead of the model's own.

Asked for a joke, gpt-oss-20b mostly translated English bar jokes and puns that do not work in Chinese
("酒保說：「這裡不賣鴨子飲料。」", 2026-11-13 reply DEV). These are well-known riddles that need no English,
and none is about death, illness, age or the body.
"""

from __future__ import annotations

import random
import re
from collections.abc import Sequence

JOKES: tuple[tuple[str, str], ...] = (
    ("什麼車最長？", "塞車"),
    ("哪一種布剪不斷？", "瀑布"),
    ("什麼東西越洗越髒？", "水"),
    ("什麼瓜不能吃？", "傻瓜"),
    ("什麼牛不吃草？", "蝸牛"),
    ("什麼門永遠關不上？", "球門"),
    ("什麼路最窄？", "冤家路窄"),
    ("一年裡哪個月有二十八天？", "每個月都有"),
    ("什麼東西明明是你的，別人卻用得比你多？", "你的名字"),
    ("什麼字大家都會念錯？", "「錯」這個字"),
    ("為什麼飛機飛那麼高，都不會撞到星星？", "因為星星會「閃」"),
    ("什麼人一年只上一天班？", "聖誕老公公"),
    ("什麼東西要打破了才能吃？", "雞蛋"),
    ("天氣越熱，什麼東西爬得越高？", "溫度計"),
    ("小明的媽媽有三個兒子，老大叫大毛，老二叫二毛，老三叫什麼？", "叫小明"),
    ("什麼東西越生氣就越大？", "脾氣"),
    ("什麼東西有很多牙齒，卻從來不咬人？", "梳子"),
    ("什麼東西你的左手拿得到，右手永遠拿不到？", "你的右手肘"),
    ("什麼東西有四隻腳，卻不會走路？", "桌子"),
    ("什麼書在書店裡買不到？", "秘書"),
    ("什麼帽子不能戴在頭上？", "螺絲帽"),
    ("什麼東西天天被人踩，卻從來不生氣？", "地板"),
)
OPENERS = ("好啊，考你一個：", "來，猜猜看：", "好，說一個給你聽：")
MORE_QUESTION = "要不要再聽一個？"
ALL_TOLD_REPLY = "我會的笑話都講完了，換你講一個給我聽好不好？"

# "講個笑話給我聽" "我想聽笑話" "來個冷笑話" "你會講笑話嗎"; not "我講個笑話給你聽" or "不要講笑話了".
_ASKS_JOKE = re.compile(
    r"(?:講|說|來|聽)[^，。！？?,]{0,6}?(?:冷笑話|笑話|腦筋急轉彎)"
    r"|(?:有沒有|有什麼|有啥|知道什麼)[^，。！？?,]{0,6}?(?:冷笑話|笑話|腦筋急轉彎)"
)
# Someone else telling jokes ("我孫子很會講笑話") is sharing, not a request.
_NOT_A_REQUEST = re.compile(
    r"(?<!給)我(?:來|也|先)?(?:講|說)|給你聽|(?<!要)不要|(?<!特)別|不用|不想|不好笑|聽過|聽到"
    r"|(?:孫子|孫女|兒子|女兒|老伴|先生|太太|朋友|鄰居|同學|他|她)[^，。！？你]{0,4}(?:講|說)"
)
_MORE = re.compile(
    r"^(?:好|好啊|好呀|好的|要|要啊|嗯|還要|還想聽|再一個|再來一個|再講一個|再說一個|再來|再講|再說)[。！!～~，,\s]*$"
)


def asks_for_joke(text: str, history: Sequence[dict[str, str]] = ()) -> bool:
    """A request for a joke, or a yes to "要不要再聽一個？" right after one."""
    text = text.strip()
    if _ASKS_JOKE.search(text) and not _NOT_A_REQUEST.search(text):
        return True
    last = next((str(turn.get("content", "")) for turn in reversed(history) if turn.get("role") == "assistant"), "")
    return last.endswith(MORE_QUESTION) and bool(_MORE.match(text))


def joke_reply(history: Sequence[dict[str, str]] = (), rng: random.Random | None = None) -> str:
    """One joke not yet told in this conversation, question and answer together."""
    rng = rng or random.Random()
    said = "\n".join(str(turn.get("content", "")) for turn in history if turn.get("role") == "assistant")
    fresh = [joke for joke in JOKES if joke[0] not in said]
    if not fresh:
        return ALL_TOLD_REPLY
    question, answer = rng.choice(fresh)
    return f"{rng.choice(OPENERS)}{question}……答案是：{answer}！{MORE_QUESTION}"
