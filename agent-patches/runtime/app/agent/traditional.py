"""Keep shown and spoken replies in Traditional Chinese (2026-12-01).

The reply model sometimes slips into Simplified characters (seen in a real demo run: 「有什么想聊的别的事吗？」). Only
characters that do not exist in Big5 (the Traditional Chinese character set) are converted, one by one, plus 「么」 in
the common words 什么／怎么／这么…; nothing else is rewritten. A whole-sentence conversion would change correct
Traditional text (「里長」 to 「裡長」, 「台北」 to 「臺北」), so it is not used.
"""

from __future__ import annotations

import re
from functools import lru_cache

_ME = re.compile(r"(?<=[什怎這那多要為])么")


@lru_cache(maxsize=1)
def _converter():
    try:
        from opencc import OpenCC
    except ImportError:
        return None
    return OpenCC("s2t")


@lru_cache(maxsize=4096)
def _traditional(char: str) -> str:
    converter = _converter()
    if converter is None:
        return char
    try:
        char.encode("big5")
        return char          # exists in Traditional Chinese: leave it
    except UnicodeEncodeError:
        return converter.convert(char)


def to_traditional(text: str) -> str:
    if not text or _converter() is None:
        return text
    converted = "".join(_traditional(char) if "一" <= char <= "鿿" else char for char in text)
    return _ME.sub("麼", converted)
