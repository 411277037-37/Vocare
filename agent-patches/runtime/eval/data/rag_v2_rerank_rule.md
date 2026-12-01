# v2 fix round 2: lightweight reranker (pre-registered 2026-09-30, before any accuracy measurement)

Context: round 1 (eval/data/rag_v2_fix_rule.md) found no feasible A/B candidate; production stays A.
Only latency of this variant was measured (DEV questions): float16, max_length 256, pool 8 ->
added median 118.4 ms, total P95 151.3 ms. No accuracy of it has been looked at.
The round-1 held-out set (eval/data/rag_v2_fix_holdout.json) has NOT been run on any configuration.

## Single candidate C'
cosine >= 0.85 -> hybrid ranking -> pool 8 (no margin before reranking)
-> bge-reranker-v2-m3 @953dc6f6, float16 on MPS, max_length 256, raw logit
-> evidence gate: best < T_r -> no evidence; else keep chunks >= T_r -> max 5.
T_r grid: from floor to ceil (step 0.1) of DEV best scores (answerable + OOD combined).

## DEV and feasibility: identical to round 1 (F1-F4, same DEV sets, v1 as reference).
Choose the lowest T_r with maximum total DEV OOD rejected (old 23 + new 16) among feasible T_r.
If no T_r is feasible: keep A.

## Confirmation (once) on eval/data/rag_v2_fix_holdout.json — same criteria as round 1:
answerable Top-3 >= 22/24, <= 1 no-result, Top-1 >= A's Top-1, OOD rejected >= A's.
Pass -> recommend enabling C' in production. Fail -> keep A. No further tuning on these questions.
