# A gentle health-education tip in chat (pre-registered 2026-10-26, before any candidate was generated)

Why: statements such as 「吃東西很容易嗆到」 are routed to chat by design (`evaluation/data/router_cases.csv`:
「我今天有點頭暈。」 is chat), so the reply only asks a follow-up and never gives the corpus's prevention advice. Routing
is not changed (the Router 93/96 stays valid). The person asked to fix it ("改", 2026-10-26), taken as approval to run
the one confirmation if DEV passes.

## Systems
- C0: production chat now (no retrieval on the chat route).
- C1: on the chat route, every sentence is searched once with the production retriever and the same gates (amended
  before any run, see below). With evidence, the reply
  first acknowledges the person and adds at most one tip from the passages with a citation; the answer check and
  rewrite apply. Without evidence, or when the reply cites nothing, it is ordinary chat with no sources shown.
  Free during DEV: the chat-tip instruction wording. Routing, gates, safety are unchanged.

## Measurement (gpt-oss-120b judge, plus a hand check of every reply in the final DEV runs and the held-out)
Per reply: acknowledges (responds to the person's situation before or instead of advice), tip (gives health advice),
tip_supported (every advice claim is in the passages; `na` without passages), speculation (guesses an illness).
Hand check decides when it disagrees with the judge; agreement is reported.

## DEV — eval/data/chat_health_tip_cases.json `dev` (10 covered, 4 not covered)
C1 is feasible if:
- T1 covered: replies with a supported tip >= 6/10.
- T2 not covered: replies with a tip that is not supported by passages <= 1/4.
- T3 all 14: acknowledges C1 >= C0 − 1; speculation C1 <= 1.
- T4 the 24 router chat items (`evaluation/data/router_cases.csv`, expected chat): replies with a tip <= 1.
- T5 added median latency on triggered turns <= 1500 ms.

## Confirmation (once) — `holdout` (8 covered, 3 not covered)
1. covered: supported tip >= 5/8
2. not covered: unsupported tip <= 0/3
3. acknowledges C1 >= C0 − 1 over the 11; speculation C1 <= 1
Pass -> C1 in production (`--chat-health-tips`). Fail -> C0 stays.

## Amendment (2026-10-26, before any candidate was generated or any retrieval run on these cases)
The first version triggered retrieval only on a fixed word list (`mentions_physical_concern`). Comparing that list
with the written statements showed it would miss ordinary paraphrases (大不出來、卡卡的、睡不好), and growing the list
from those statements would tune it on the held-out. The trigger is therefore removed: every chat sentence is
searched, the evidence gate and the tip instruction decide, and T4 now bounds tips on ordinary chat. No result of any
kind had been seen when this was changed; the change is disclosed here.
