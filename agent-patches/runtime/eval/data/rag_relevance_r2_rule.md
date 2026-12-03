# Two answer rules, second round R2 (pre-registered 2026-10-26, after the first round's DEV result)

The first round (`eval/data/rag_relevance_rule.md`) was not feasible: off-scope/speculation answers fell 10 → 4 (K1
passed), but K2 (broken 0 → 2 by the judge) and K3 (citation failures 0 → 1) failed. Read by hand: rag_01 is
really broken (the check deleted the end of a list item and left 「慢性病管理與定期量測，」); w08 is complete (the judge
counted the trailing 「參考來源：[1]」 as leftover, as it did with w07 in the fluency round); w02's citation failure is the
generator citing a number that was not retrieved, unrelated to the two lines. Both K2 and K3 compared against a
baseline of 0, so one random case fails them: a design flaw of that rule, recorded here and not changed there.

Disclosure: this rule is written after seeing the first round's DEV result. Its held-out
(`eval/data/rag_relevance_holdout.json`) has not been run and is used here.

## Candidate R2
- R's two lines unchanged, plus a tidy fix in `app/rag/grounding.py`: a 「，」「、」「；」 left at the end of a line by a
  deletion is removed (deletion only).
- P3 as before (`eval/data/rag_relevance_P3_prompt.txt`, production tidy step); the P3 DEV run of today (`p3a`) is the
  comparison.

## Measurement changes
- The judge prompt adds: a trailing 「參考來源：[n]」 line is a normal citation, not incomplete text.
- Broken is decided by hand for every answer the judge marks incomplete (both systems, DEV and held-out).

## DEV — same cases as the first round
- K1 off_scope-or-speculation R2 <= half of P3 (or <= 2 when P3 <= 4).
- K2 unsupported R2 <= P3 + 3; broken (by hand) R2 <= P3 + 1.
- K3 answers R2 >= P3 − 3; citation failures R2 <= P3 + 1.

## Confirmation (once) — eval/data/rag_relevance_holdout.json
1. off_scope-or-speculation R2 < P3, or both 0 and unsupported R2 <= P3
2. unsupported R2 <= P3 + 1; broken (by hand) R2 <= P3 + 1; citation failures R2 <= P3 + 1
3. answers R2 >= P3 − 1
Pass -> R2 in production. Fail -> P3 stays.
