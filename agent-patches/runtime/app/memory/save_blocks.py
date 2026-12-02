"""Recognize conservative, single-preference rules without retaining evidence.

The parser version is part of the stored fingerprint namespace. Expand the
recognized language compatibly or introduce a new namespace for new rules.
"""
from __future__ import annotations

import re
import unicodedata


PREFERENCE_BLOCK_PREFIX = "preference-v1:"

_SUBJECT = r"(?:使用者|長者本人|长者本人|本人|我)?"
_HABIT = r"(?:平常|平時|平时|一向|一直|目前|現在|现在|向來|向来|通常|最|特別|特别)*"
_VERB = r"(?P<verb>不是很喜歡|不是很喜欢|不再喜歡|不再喜欢|不太喜歡|不太喜欢|不太愛|不太爱|不喜歡|不喜欢|不愛|不爱|討厭|讨厌|偏好|偏愛|偏爱|喜歡|喜欢|愛|爱)"
_OBJECT = r"(?P<object>[\w\u3400-\u9fff]{1,32})"
_ACTION = r"(?P<action>飲用|饮用|喝|吃|聽|听|看|打|玩)?"
_FORWARD = re.compile(rf"^{_SUBJECT}{_HABIT}{_VERB}{_ACTION}{_OBJECT}$")
_INVERTED = re.compile(rf"^{_SUBJECT}{_HABIT}{_VERB}{_ACTION}(?:的)?(?:飲料|饮料|食物|音樂|音乐|節目|节目)?(?:就是|是){_OBJECT}$")
_AGGREGATE = re.compile(r"和|以及|及其|而且|但是|因為|因为|或是|或者|不過|不过|的時候|的时候|有時|有时|可能|想要|並且|并且|每天|晚上|早上|最近")
_DRINK = re.compile(r"茶|咖啡|豆[漿浆]|[果蔬]汁|牛奶|飲料|饮料")
_ACTIONS = {"飲用": "drink", "饮用": "drink", "喝": "drink", "吃": "eat",
            "聽": "listen", "听": "listen", "看": "watch", "打": "play", "玩": "play"}


def preference_key(text: str) -> str | None:
    """Return a signed claim key for supported direct preference statements.

    The key is transient. Callers must store only the keyed fingerprint.
    Compound, conditional and uncertain claims have no automatic block option.
    """
    value = unicodedata.normalize("NFKC", text).casefold().strip().rstrip("。.！! ")
    value = re.sub(r"\s+", "", value)
    if not value or _AGGREGATE.search(value):
        return None
    match = _INVERTED.fullmatch(value) or _FORWARD.fullmatch(value)
    if match is None:
        return None
    target = match["object"].removesuffix("了")
    if not target or target.startswith(("的", "要", "去")) or re.search(r"不|沒有|没有|還是|还是", target):
        return None
    polarity = "dislikes" if match["verb"].startswith(("不", "討", "讨")) else "likes"
    action = _ACTIONS.get(match["action"] or "")
    if action is None:
        action = "drink" if _DRINK.search(target) else "general"
    return f"{polarity}:{action}:{target}"


def preference_reversal(previous: str, proposed: str, source: str) -> bool:
    """A direct assertion reversing exactly the same recognized preference."""
    old, new = preference_key(previous), preference_key(proposed)
    if not old or not new or old == new or old.split(":", 1)[1] != new.split(":", 1)[1]:
        return False
    for sentence in re.split(r"[。！？!?；;\n]", source):
        if re.search(r"如果|假如|假設|假设|要是|可能|也許|也许", sentence):
            continue
        if any(preference_key(clause) == new for clause in re.split(r"[，,]", sentence)):
            return True
    return False
