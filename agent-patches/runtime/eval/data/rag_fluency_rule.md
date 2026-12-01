# Answers broken by the deletion check (pre-registered 2026-10-25, before any candidate was generated)

Why: the elder readiness check (`eval/results/rag_elder_readiness_20261025.md`) found that when the generator adds
content the passages do not support, the deletion-only check removes it and can leave broken text
(「可能導致，危及生命」, 「這種情況。」) or a thin answer. The person asked to fix everything found ("那可以幫我改到最好嗎",
2026-10-25); that is taken as approval to run the one confirmation if DEV passes.

## Systems
- P2: production now (corpus v4.3, grounded RAG prompt, deletion-only check; `eval/data/rag_grounding_rule.md`).
- F: P2, and when the check finds unsupported fragments, the generator is asked once to rewrite the answer without
  them using only the passages; the rewrite is checked again by the same check and anything it still flags is
  deleted (deletion-only, as P2). Free during DEV: the rewrite instruction, the RAG prompt wording, the tidy step.
  Retrieval, gates, the no-evidence path and the check model are not changed. Frozen (hashes) before confirmation.

## Measurement (same for P2 and F)
- Judge: gpt-oss-120b, temperature 0, JSON, as in the grounding round, plus one field: `complete` = every sentence
  is complete and readable (no cut-off clause, no stub sentence, no leftover punctuation or bracket).
- Per answer: unsupported (judge lists >= 1 claim, or an effect phrase not in the passages), broken (complete = no),
  answers (yes/partly), citation failure, added latency.
- Hand check: every answer the judge marks broken in the final P2 and F DEV runs is read; agreement reported.

## DEV (repeatable): the 104 DEV answerables (those with evidence)
F is feasible if, in its final DEV run against a P2 run of the same day:
- H1 broken F <= half of P2's broken (and F <= 3 if P2 <= 6).
- H2 unsupported F <= P2 + 3.
- H3 answers F >= P2 - 2; citation failures F <= P2.
- H4 added median latency per answer vs P2 <= 1000 ms (production client).

## Confirmation (once) — eval/data/rag_fluency_holdout.json (20 questions; those without evidence dropped for both)
1. broken F <= P2 broken - 1, or both 0 and unsupported F < P2
2. unsupported F <= P2 + 1
3. answers F >= P2 - 1, citation failures F <= P2
Pass -> F in production. Fail -> P2 stays.
