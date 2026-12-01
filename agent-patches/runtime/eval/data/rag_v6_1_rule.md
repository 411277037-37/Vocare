# Corpus v6.1: the v6 pages with a re-selected reranker threshold (pre-registered 2026-10-25, before any v6.1 run)

Why: v6 (`eval/data/rag_v6_rule.md`) failed DEV narrowly (elder Top-3 22 → 28, +6 < +8; h04 rank 1 → 2). All 22
remaining elder misses have content but are stopped by the gate: their best gold passage scores mostly −2 to −3.5
against T_r −1.8 (`eval/README.md`, Corpus v6). The person was told the trade-off (about 11 more elder questions for
about 2 more out-of-scope answers on DEV) and agreed to loosen it through this procedure ("好", 2026-10-25), which is
taken as approval to run the one confirmation if DEV passes. The v6 held-out has not been run and is used here.

Disclosure: this rule is written after seeing v6's DEV result and an offline score analysis of the elder misses on
DEV; the held-out (written and locked before any v6 document existed) has not been seen.

## Candidate
- Index: `health_education_v6_c220.sqlite3` unchanged (54 documents; `eval/data/rag_v6_rule.md`).
- Pipeline as production except T_r, chosen from {−1.8, −2.0, −2.2, −2.4, −2.6, −2.8, −3.0}. Cosine gate 0.85, pool 8,
  hybrid margin and everything else unchanged.
- Labels: as in the v6 rule, plus one correction found after the v6 run and fixed here by content: h04
  (低血糖的時候可以吃什麼？) gold + 919 (919 says what to eat: 15-20 g of sugar, glucose tablets, sugar, juice, honey).

## Selection on DEV (P = production v4.3 at −1.8, same day)
A threshold is admissible if:
- S1 DEV answerables (105): Top-1 >= P, Top-3 >= P, no-result <= P.
- S2 DEV OOD (78): rejected >= P − 2.
- S3 elder questions without gold (10): answered <= P + 1.
- S4 median added latency vs cosine-only A <= 150 ms, P95 <= 300 ms.
Choose the admissible threshold with the most elder Top-3 hits; ties go to the stricter (higher) threshold.
Feasible only if the chosen threshold has elder Top-3 >= P + 8 and loses no elder question P has in Top-3.

## Confirmation (once) — eval/data/rag_v6_holdout.json
1. new topics: Top-3 >= 7/10 and > P
2. regression: Top-3 >= P and no-result <= P
3. unanswerable: rejected >= P − 1
Pass -> production v6.1 (verify_production_rag updated, ALL PASSED). Fail -> v4.3 stays.
Paper: every RAG number is reported again for v6.1 (the threshold changes); the v4.3 numbers describe v4.3.
