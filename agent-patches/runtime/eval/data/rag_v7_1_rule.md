# Corpus v7.1: the v7 pages without 1010 (pre-registered 2026-11-11, after v7's DEV result, before any v7.1 run)

Why: v7 (`eval/data/rag_v7_rule.md`) failed DEV on one check. D1, N1, D3, E1, E2 passed (the 105 earlier answerables
unchanged at 101 / 102 / 3; the 9 relabelled questions 9/9; elder 37 = 37). D2 failed: out-of-scope questions rejected
66 → 62 of 69, one more than the declared −3. The four new answers and the page behind each: x12 腎結石發作要多喝水嗎 ← 767,
no08 慢性阻塞性肺病的保養 ← 957, no10 帶狀疱疹會傳染嗎 ← 1014, no14 心臟支架手術後要注意什麼 ← 1010. The tolerance is not
changed. 1010 is the one page with no DEV gain of its own (no relabelled question depends on it), so it is left out;
the other eight stay. The v7 held-out has not been run and is used here.

Disclosure: this rule is written after seeing v7's DEV result and the top passage of each newly answered out-of-scope
question; the held-out (written and locked before any v7 document existed) has not been seen. The person asked for
more health knowledge in general; this specific trade-off (8 pages, 3 more out-of-scope answers on DEV) is reported
with the result so it can be reversed.

## Candidate
- V7.1 = production v6.1 plus 433, 742, 1229, 736, 957, 767, 999, 1014 (62 documents). Catalog
  `data/rag/sources_v7_1.json`, documents `data/rag/documents_v7_1/` (files byte-identical to v7's), index
  `health_education_v7_1_c220.sqlite3`; everything else as in the v7 rule, including the 1014 deletion and T_r −2.6.
- Labels: exactly as in the v7 rule (9 relabelled questions, e56 + 433).

## DEV vs P = production v6.1 (same day) — the v7 checks, unchanged
D1 (105 earlier answerables: Top-3 >= P, no-result <= P, Top-1 >= P − 1), N1 (relabelled Top-3 >= 7 of 9),
D2 (69 OOD: rejected >= P − 3), D3 (latency), E1 (elder Top-3 >= P, none lost), E2 (elder no-gold answered <= P + 1).
Infeasible -> v6.1 stays; the held-out stays unused.

## Confirmation (once) — eval/data/rag_v7_holdout.json (locked with v7, never run)
n07 and n08 ask about heart failure, whose page is not in this candidate; they are scored with the unanswerable
questions, where a rejection is the correct result.
1. new topics (the other 10): V7.1 Top-3 >= 8 and > P
2. regression (6): V7.1 Top-3 >= P and no-result <= P
3. unanswerable (10 + n07 + n08 = 12): rejected V7.1 >= P − 2
Pass -> production v7.1 (loader defaults, index, topic list of the no-evidence reply, verify_production_rag updated,
ALL PASSED). Fail -> v6.1 stays.
Paper: every RAG number is reported again for v7.1; the v6.1 numbers describe v6.1.
