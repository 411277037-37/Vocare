"""A model judgement of whether the latest sentence speaks of loneliness, started alongside the planner.

The word list in app/personalization/context.py accepted 3 of 8 fresh lonely sentences (round-4 confirmation,
2026-11-14) and a wider list 8 of 16 (eval/data/loneliness_detection_rule_20261114.md), so the loneliness instruction
and the lonely-fix check mostly did not apply. The word list is the fallback when the judgement is unavailable;
a completed judgement can also exclude a word-list match about fiction, another person, or contented solitude.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Any

logger = logging.getLogger(__name__)

USE_LONELINESS_JUDGE = True
# Round 7: locked live detection 24/24 retained, non-lonely false positives 12/24 -> 0/24.
# Reply defects did not increase on reading; the raw fix counter also matched empathy (see the report).
USE_CONTEXTUAL_LONELINESS = True
# Not the planner's model, so the call runs beside it without sharing its rate limit.
DEFAULT_LONELINESS_MODEL = "qwen/qwen3.8-27b"
LONELINESS_TIMEOUT_SECONDS = 4.0
# 「對」「好啊」「嗯嗯」 answer a question; they are not a disclosure.
MIN_JUDGED_HAN = 4
_HAN = re.compile(r"[一-鿿]")
MAX_CONTEXT_EXCHANGES = 2
MAX_CONTEXT_CHARS = 120

# Examples are deliberately not taken from any evaluation set.
LONELINESS_PROMPT = """
你負責判斷長輩最新說的這句話，是不是在表達寂寞或失落：覺得孤單、沒人陪、沒人說話，想念某個人，
家人朋友不在身邊、很少來往、沒空理他，或有人過世、離開而覺得空虛。
不算：單純說自己一個人去做某件事、說家人要來或剛來過而開心、想去哪裡玩、身體不舒服、一般生活分享、提問或提醒。
前文只用來理解被省略的部分；判斷的是最新這句話。
只輸出 JSON：{"lonely": true} 或 {"lonely": false}
""".strip()

CONTEXTUAL_LONELINESS_PROMPT = LONELINESS_PROMPT.replace(
    "前文只用來理解被省略的部分；判斷的是最新這句話。",
    """
判斷使用者自己的處境與感受，可以含蓄表達，不必直接說「寂寞」。說原本常來往的人離開、家人搬遠而少了陪伴，
或日子只剩消磨時間、等一天過去，也是在說失落與少了陪伴。單純享受安靜或分享行程則不算。
談小說、電影、電視劇的人物，轉述別人的寂寞，引用歌名或台詞，都不代表使用者寂寞。
明說不寂寞、享受獨處或覺得一個人很自在，判 false；不能只因「孤單」「一個人」「過世」等字就判 true。
想吃家人以前做的食物、想起手藝或往事，若沒有表達想念那個人、空虛或失落，判 false，不替他補上悲傷。
例：說「以前舅舅做的麵真香，下次請他再做」是分享食物，false；說「舅舅不在了，好想再跟他吃一碗麵」是想念，true。
前文只用來理解被省略的部分；判斷的是最新這句話。
""".strip(),
)


def loneliness_messages(text: str, history: Sequence[dict[str, str]] = ()) -> list[dict[str, str]]:
    turns = [t for t in history if t.get("role") in ("user", "assistant") and str(t.get("content", "")).strip()]
    lines = ["前文："] if turns else ["前文：（沒有）"]
    for turn in turns[-2 * MAX_CONTEXT_EXCHANGES:]:
        who = "長輩" if turn["role"] == "user" else "助理"
        content = " ".join(str(turn["content"]).split())
        lines.append(f"{who}：{content[:MAX_CONTEXT_CHARS]}")
    lines.append(f"\n最新這句話：{text.strip()}")
    prompt = CONTEXTUAL_LONELINESS_PROMPT if USE_CONTEXTUAL_LONELINESS else LONELINESS_PROMPT
    return [{"role": "system", "content": prompt}, {"role": "user", "content": "\n".join(lines)}]


def worth_judging(text: str) -> bool:
    return len(_HAN.findall(text)) >= MIN_JUDGED_HAN


class LonelinessJudge:
    """True or False when the model completed with that answer; None for anything else (the word list decides)."""

    def __init__(self, client: Any, *, model: str = DEFAULT_LONELINESS_MODEL,
                 timeout: float = LONELINESS_TIMEOUT_SECONDS) -> None:
        self.client = client
        self.model = model
        self.timeout = timeout

    def __call__(self, text: str, history: Sequence[dict[str, str]] = ()) -> bool | None:
        options: dict[str, Any] = {"reasoning_effort": "none"} if self.model.startswith("qwen/") else {}
        try:
            # JSON mode, as for HealthQuestionJudge: strict schemas rejected one-field answers from this model.
            response = self.client.chat.completions.create(
                model=self.model, temperature=0, max_completion_tokens=100,
                response_format={"type": "json_object"}, messages=loneliness_messages(text, history),
                timeout=self.timeout, **options,
            )
            choices = getattr(response, "choices", None)
            if (not isinstance(choices, (list, tuple)) or len(choices) != 1
                    or getattr(choices[0], "finish_reason", None) != "stop"):
                logger.warning("Loneliness judgement did not complete normally")
                return None
            answer = json.loads(getattr(choices[0].message, "content", None) or "")
            value = answer.get("lonely") if isinstance(answer, dict) else None
            return value if isinstance(value, bool) else None
        except Exception as exc:
            logger.warning("Loneliness judgement failed: %s", type(exc).__name__)
            return None
