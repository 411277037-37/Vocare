# Follow-up-only query rewrite (pre-registered 2026-11-12, before the held-out set was read or run)

Why: the rewrite was switched on for every question without evidence on 2026-11-09 (for 「那浴室呢？」, verified on 6
live turns, no DEV or held-out run). An audit on corpus v7.1 (`eval/rag_rewrite_audit.py`,
`results/rag_rewrite_audit_20261112/current.json`) shows where its answers come from:
- single questions without history: DEV out-of-scope +6 answered, 0 from a correct page (流感用藥, 登革熱 → the
  heat-illness page hpa-10744); elder questions +11 answered, 6 with a gold page, 5 not (發燒到幾度 → hpa-10744);
- follow-ups with history (`rag_rewrite_dev.json`): +5 answered, the 4 follow-ups without content stay rejected.
The person asked to keep improving ("好 繼續改 改到最好", 2026-11-12), taken as approval to run the one confirmation.

## Systems (corpus v7.1, production retriever and gates unchanged)
- OFF: no rewrite.
- W-all (production since 2026-11-09): rewrite every question the raw search answers with no evidence.
- **W2 (candidate)**: rewrite only when the conversation has at least one earlier exchange AND the question reads as a
  follow-up: it starts with 那 / 那麼 / 還有 / 另外 / 然後 / 如果是, or it is at most 8 characters before a final
  「呢」 (`app/rag/rewrite.py` `is_followup_question`). Rewrite prompt, model and the second search are unchanged.
Designed on the DEV follow-ups only (all 16 start with 那); frozen with this rule.

## DEV (`eval/rag_rewrite_audit.py`)
- D1: DEV out-of-scope 69 and the 60 elder questions (no history): W2 answers exactly what OFF answers.
- D2: DEV follow-ups with content (12): W2 gold Top-3 >= W-all.
- D3: DEV follow-ups without content (4): W2 answered <= W-all.
Infeasible -> W-all stays; the held-out stays unused.

## Confirmation (once) — eval/data/rag_rewrite_holdout.json (locked 2026-10-24, never run)
Its labels were written on corpus v4. Before the run, after this rule is locked and before any retrieval on these
questions, each unanswerable item is checked by keyword against the pages added since v4 (v4.3, v6, v7.1); an item a
page now answers becomes answerable with that gold, and the change is written into the result file.
1. follow-ups (6, with history): W2 gold Top-3 >= OFF + 2 and >= W-all − 1.
2. unanswerable: rejected W2 >= W-all and >= OFF − 1.
3. colloquial single questions (10): reported, not gated; W2 equals OFF on them by design (W-all's gains there are
   given up on purpose).
Pass -> production W2, `verify_production_rag` re-run (ALL PASSED required). Fail -> W-all stays and this is reported.
