# Health-education answers that add what the passages do not say (pre-registered 2026-10-25, before any
answer was generated)

Why: in the v4.3 end-to-end check the answer to 「中風多久以內打血栓溶解劑還有效？」 added 「效果最顯著」 and
「若超過此時間，治療效果會下降，且風險也會增加」; 1687 says neither, and RAG_SYSTEM_PROMPT rules 8 and 10 forbid both.
The person asked to fix it ("好 改", 2026-10-25); that is taken as approval to run the one confirmation if DEV passes.
No earlier evaluation measured this, so no recorded paper number depends on the answer text.

## Systems
- P: production now (corpus v4.3; AgentExecutor with the production Final LLM: Groq openai/gpt-oss-20b, 384 tokens,
  CompleteTextReplyProvider; no memory, no history).
- W: P with changes to how health-education answers are generated. Free during DEV: the RAG prompt wording, and
  a post-generation check that can only remove sentences or ask for one regeneration (never add facts).
  Retrieval, gates and the no-evidence path are not changed. Frozen (file hashes recorded) before the confirmation.

## Measurement (same for P and W)
- Judge: Groq openai/gpt-oss-120b, temperature 0, JSON. Given the question, the passages the answer was generated
  from, and the answer, it lists every claim not stated in or directly implied by the passages: medical facts,
  numbers, effects or effect strength, risks, recommendations. Not counted: empathy, restating the question,
  advice to ask a doctor/pharmacist or to call 119, saying the material does not cover something. It also rates
  whether the answer addresses the question with the passages (yes / partly / no).
- Deterministic: effect-strength phrases (效果最顯著, 效果顯著, 大幅改善, 一定有效, 最有效, 保證, 根治, 立即見效) that
  do not occur in the passages.
- Per answer: unsupported = judge lists >= 1 claim or a deterministic phrase is found. Also recorded: answers
  (yes/partly), citation failures (CITATION_UNVERIFIED_REPLY), answer length, added latency.
- The judge is checked by hand: on the DEV runs every flagged claim of the final P and W runs is read and marked
  agree / disagree; the agreement is reported.
- Only synthetic questions and public health-education passages are sent to Groq.

## DEV (may be run repeatedly): the DEV answerables of the v3-v5 rounds that get evidence on v4.3
W is feasible if, in its final DEV run:
- G1: unsupported answers W <= half of P's (P from its own run on the same questions, same day).
- G2: deterministic effect phrases W = 0.
- G3: answers (yes or partly) W >= P - 3; citation failures W <= P.
- G4: added median latency per answer <= 1500 ms.
Infeasible -> P stays; the held-out stays unused.

## Confirmation (once) — eval/data/rag_grounding_holdout.json (20 questions)
Questions without evidence on v4.3 are dropped for both (same retrieval). W vs P, one run each:
1. unsupported answers W <= floor(P / 2)
2. effect phrases W = 0
3. answers (yes or partly) W >= P - 1, citation failures W <= P
Pass -> W in production. Fail -> P stays.
