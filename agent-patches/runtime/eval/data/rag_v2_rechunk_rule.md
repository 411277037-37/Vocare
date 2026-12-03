# v2 fix round 5: re-chunk so no reranker input is truncated (pre-registered 2026-09-30, before building or measuring)

Rounds 3 (full windowing) and 4 (selective fallback) failed F4 latency; round 4 also let 3 more
DEV OOD questions through. Production stays C'. The round-3 held-out
(eval/data/rag_v2_window_holdout.json) is still unused.

## Single candidate R
- Same 33 v2 documents (data/rag/documents_v2, unchanged). Only the chunk boundaries change.
- Chunk size fixed by a length-only procedure (no accuracy looked at): the largest multiple of 10
  characters <= 700 such that every passage (title + "\n" + section + "\n" + content) is
  <= 256 - 48 - 4 tokens (48-token query budget; the longest DEV question is 15 tokens;
  4 special tokens); overlap = size // 5. Result: chunk_size 220, overlap 44, 287 chunks,
  longest passage 200 tokens.
- New index data/rag/index/health_education_v2_c220.sqlite3 (same multilingual-e5-small).
  The production index is not touched.
- Pipeline identical to C': cosine >= 0.85 (not re-tuned) -> hybrid ranking -> pool 8 ->
  bge-reranker-v2-m3 float16 MPS max_length 256 (no windowing, no fallback) -> evidence gate -> max 5.
- T_r grid: floor..ceil (step 0.1) of R's best scores over all DEV questions.

## DEV (same sets as rounds 3-4)
dev 18, val 18, new 20, old OOD 23, new OOD 16, round-2 held-out (24 + 20).
Feasible T_r only if all hold:
- F1: dev and val no regression vs v1 reference (Top-1 >=, Top-3 >=, MRR >= ref - 0.02, 0 no-result)
- F2: new Top-3 >= 18, no-result <= 1
- F3: old OOD rejected >= v1 reference - 2
- F4: added median latency vs A <= 150 ms and total P95 <= 300 ms over all DEV questions
      (A = cosine-only on the production v2 index; same protocol as rounds 3-4)
- F5: round-2 held-out answerable Top-3 >= 22, no-result <= 1
- R1: total DEV OOD rejected >= C' (55/59)
- R2: improvement over C' on all DEV answerable: fewer no-results (C' 2) or more Top-3 (C' 78/80)
Choose the lowest T_r with the maximum total DEV OOD rejected among feasible T_r.
No feasible T_r -> keep C'; the held-out stays unused.

## Confirmation (once, only if DEV feasible and only after the user approves)
On eval/data/rag_v2_window_holdout.json (gold = source ids), R vs C' (T_r -3.1):
1. R Top-3 >= C' Top-3, R Top-1 >= C' Top-1, R no-result <= C' no-result
2. strict improvement: R Top-3 > C' Top-3 or R no-result < C' no-result
3. R OOD rejected >= C' OOD rejected
Pass -> adopt R (index + T_r). Fail -> keep C'.
