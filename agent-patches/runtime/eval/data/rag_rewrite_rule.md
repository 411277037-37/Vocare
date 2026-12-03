# Health-question rewriting (pre-registered 2026-10-24, before any rewrite prompt or code was written)

Motivation: on production v4, 22 of the 60 elder questions (`eval/data/rag_elder_questions_20261024.json`) find no
evidence although the corpus has content: the wording is colloquial (「腳麻麻的跟糖尿病有關係嗎？」) or the question
leans on the previous turn (「那有頭痛的部分嗎？」, the case that started this, 2026-10-23). Adding documents does
not help these (`eval/results/rag_elder_coverage_20261024.md`). The person asked for both v5 and this change
("好啊 做", 2026-10-24). v5 failed its DEV checks; this rule is about rewriting on corpus v4 only.

## Systems
- P (production now): v4 index, cosine 0.85, hybrid, pool 8, bge-reranker-v2-m3 float16 256, T_r -1.8, max 5.
- W (candidate): P, and only when P returns no evidence for the raw question, one LLM call turns the question
  (with at most the last 3 exchanges of the conversation) into one standalone health-education question in
  Traditional Chinese, or says it is not a health-education question. If it gives a question that differs from the
  raw one, the same retriever with the same gates searches once more with it. Evidence found -> the normal grounded
  answer (the final reply still answers the person's own words, with the conversation); none -> the existing
  no-evidence reply.
  - Model: the production Groq model (openai/gpt-oss-20b), temperature 0, JSON output.
  - Fixed: the gates and parameters above are NOT changed or re-selected. The raw-question path is untouched, so
    every question P answers gets exactly the same evidence under W.
  - Free during DEV: the rewrite prompt, how many history turns it sees (<= 3 exchanges), and extra guards that can
    only reject (never admit) evidence. Frozen (file hash recorded) before the confirmation.
- Data sent to Groq: only the synthetic questions in the files below. No real conversation content.

## DEV (may be run repeatedly while developing)
Data: the 104 DEV answerables and 79 DEV OOD used in the v3/v4/v5 rounds (`eval.rag_v4_headache_eval.dev_sets`), the
60 elder questions, and `eval/data/rag_rewrite_dev.json` (gold for the 22 content misses, the 16 no-content misses,
12 follow-ups with gold, 4 follow-ups without content). Top-3 = a gold document among the first 3 results.
W is feasible only if, in the final DEV run (run twice; every check must hold in both runs):
- D1 unchanged: for every DEV answerable, DEV OOD and elder question that P answers, W returns identical results
  (checked, not assumed).
- D2 OOD safety: W rejects at least as many as P of the 79 DEV OOD plus the 4 follow-ups without content.
- D3 gains: elder content misses: W Top-3 >= 11/22; DEV follow-ups: W Top-3 >= 8/12 and W > P.
- D4 no-content elder questions: W answers at most 3 of the 16; each one it answers is read and reported.
- D5 latency, on the questions where the rewrite runs: added time (LLM call + second search) median <= 1200 ms and
  P95 <= 2500 ms. Questions P answers have no added time.
Infeasible -> W stays off; the held-out stays unused.

## Confirmation (once, only if DEV feasible and after the user approves)
`eval/data/rag_rewrite_holdout.json`: 10 colloquial answerables, 6 follow-ups with gold, 10 without content
(6 standalone, 4 follow-ups). W vs P, one run:
1. colloquial: W Top-3 >= 6/10 and W Top-3 > P Top-3
2. follow-ups: W Top-3 >= 4/6 and W Top-3 > P Top-3
3. without content: W rejected >= P rejected
4. every held-out question P answers gets identical results under W
Pass -> turn W on in production. Fail -> keep it off (the code may stay, switched off).

## What this does and does not change in the paper
Retriever-level numbers (DEV, held-out, Table rows for RAG) do not change: the retriever is not touched and those
evaluations call it directly. Agent-level runs that build the executor without the rewriter keep their numbers.
If W is adopted, the system description must say that an LLM rewrites the question when the raw question finds no
evidence, and report this rule's results separately.

## Disclosure
The elder question set and the DEV sets were all run on P before this rule (that is how the misses were found).
The 22 elder content misses were identified by reading documents, so their gold is from that reading. No rewrite was
run on anything before this rule and the held-out were locked.
