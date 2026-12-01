# v2 fix round 4: selective window fallback (pre-registered 2026-09-30, before implementation or any measurement)

Round 3 (full windowing, eval/data/rag_v2_window_rule.md) failed F4 latency; production stays C'.
The round-3 held-out (eval/data/rag_v2_window_holdout.json) is still unused and is NOT used in
this round's DEV phase. The latency limits are the same as rounds 1-3 and are not relaxed.

## Single candidate S (no parameters to tune)
Stage 1 is exactly C': cosine >= 0.85 -> hybrid ranking -> pool 8 -> bge-reranker-v2-m3
float16 MPS max_length 256 -> evidence gate T_r = -3.1 -> max 5 chunks.
Fallback runs only if BOTH hold:
1. no candidate reaches -3.1 in stage 1, and
2. at least one pool candidate's [CLS] query [SEP][SEP] passage [SEP] exceeds 256 tokens.
Fallback: only truncated candidates are rescored with the round-3 window segmentation (unchanged);
their score = max window score. Non-truncated candidates keep their stage-1 score (not re-run).
Re-sort by (reranker score, hybrid score); same evidence gate -3.1; same max 5.
Queries accepted by stage 1 are returned exactly as C' returns them.
T_r is fixed at -3.1 (no grid).

## DEV (same sets as round 3)
dev 18, val 18, new 20, old OOD 23, new OOD 16, round-2 held-out (24 + 20).
Feasible only if all hold:
- F1: dev and val no regression vs v1 reference (Top-1 >=, Top-3 >=, MRR >= ref - 0.02, 0 no-result)
- F2: new Top-3 >= 18, no-result <= 1
- F3: old OOD rejected >= v1 reference - 2
- F4: added median latency vs A <= 150 ms and total P95 <= 300 ms, over all DEV questions
      (same protocol as round 3: 3 warm-up queries, per-question total_ms)
- F5: round-2 held-out answerable Top-3 >= 22, no-result <= 1
- S1: every DEV query that C' accepts returns identical results under S
- S2: improvement over C' on DEV: fewer answerable no-results or more Top-3 hits (all answerable DEV sets)
For comparison only (not selection): A (cosine only), B (full windowing, T_r -3.1), C'.

## Confirmation (once, only after the user approves, only if DEV feasible)
On eval/data/rag_v2_window_holdout.json, S vs C' (T_r -3.1), same criteria as round 3:
1. S Top-3 >= C' Top-3, S Top-1 >= C' Top-1, S no-result <= C' no-result
2. strict improvement: S Top-3 > C' Top-3 or S no-result < C' no-result
3. S OOD rejected >= C' OOD rejected
Pass -> adopt S. Fail -> keep C'. DEV infeasible -> keep C', held-out stays unused.
