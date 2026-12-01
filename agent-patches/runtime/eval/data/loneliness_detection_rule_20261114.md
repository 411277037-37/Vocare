# Wider loneliness detection (pre-registered 2026-11-14, before the widening was written)

Why: in the round-4 confirmation `mentions_loneliness` accepted only 3 of 8 lonely sentences (missed: 「我先生過世兩年了…」
「老朋友一個一個都走了。」「以前熱熱鬧鬧的，現在都沒人來了。」「我很想我的孫女…」「兒子工作很忙，打電話都說沒空。」),
so the loneliness instruction and the lonely-fix check mostly did not apply. Those misses are now DEV.

OFF = `mentions_loneliness` as of the round-4 confirmation; ON = after the widening. Offline, no LLM:
`eval/data/loneliness_detection_confirm_20261114.json` (16 lonely, 16 not lonely), run once.
1. Lonely accepted: ON >= 12/16 and ON >= OFF + 4.
2. Not lonely accepted: ON <= 2/16 and ON <= OFF + 1.
Pass -> keep. Fail -> report; the widening is reverted unless the failure is explained by something outside it.
