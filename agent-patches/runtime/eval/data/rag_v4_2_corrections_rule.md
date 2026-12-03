# Corpus v4.2: delete the other outdated or unsupported statements (fixed 2026-10-25, before the index was built)

Why: the content audit (`eval/results/rag_v4_content_audit_20261024.md`) lists statements in production v4.1 that
are outdated, contradict another document, or claim an effect without support. v4.1 removed item 1 (the old
安心專線 number). The person asked that the health-education knowledge be made safe to use ("還有衛教知識要確定是可以用的",
2026-10-25).

## Principle
Only deletions. The system must never put its own words into a cited source, so nothing is rewritten or added;
a statement is removed when what is left is still true, and kept (listed below) when removing it would not make
the passage correct or when the evidence for a change is not firm. New, current sources are a separate round (v6).
Each rule is (found text, kept text) where kept is found with characters deleted; this is checked in code.

## Deletions (in `app/rag/loader.py` `OUTDATED_TEXT`)
| doc | deleted | reason (audit item) |
|---|---|---|
| 481 | 「，或輕叩胸背部將食物顆粒咳出」 | 2 — while the person can cough, encourage coughing only |
| 481 | the 哈姆立克 bullet (「推擠6~10次，使食物推到口腔後再取出」) and its figure caption | 2 — 2025 guidance: 5 back blows then 5 abdominal thrusts, repeated until expelled; CPR if unconscious |
| mohw-72895 | 「，3小時內迅速就醫，把握黃金治療期」 (keeps 「應立刻撥打119，並記下發作時間。」) | 3 — thrombolysis 4.5 h, thrombectomy 24 h since 2023 |
| 488 | 「• 攝取量為每日5-10微克，不超過50微克。」 | 4 — 8th DRIs: 15 µg from age 50/51; 428 keeps the current 15 µg |
| 733 | 「• 性別：女性>男性。」 | 5 — older men's suicide death rate is about 2.2× women's |
| 489 | the 保健食品 lines (葡萄糖胺, 軟骨素) and 「含膠質、軟骨素等食物……利於關節軟骨修復」 | 6 — efficacy not established (NHI dropped glucosamine 2018) |
| 914 | 「mg/dl」 after 糖化血色素5.7-6.4 | 8 — wrong unit (the line above gives ≧6.5%) |
| 483 | 「glutamine肤胺酸塩」 | 12 — wrong substance name (glutamate) |
| 734 | 「性病」 in 「性病長期用藥」 | 18 — typo for 慢性病 |

Kept on purpose (audit items 7, 9-11, 13-17): 702's targets and salt amount (a 2026-09 hospital revision; the
2022 guideline change was found only in news reports; needs a clinician), dated statistics that are labelled with
their year, the 24-hour TIA wording, AWGS screening wording, 叫叫CABD (an official HPA page), water temperatures,
1006's exercise amount, 489's NHI wording, inpatient fall instructions. They are listed for clinician review.

## Build
v4.2 documents = v4.1 documents with the rules applied (`content_sha256` recomputed), `data/rag/documents_v4_2/`;
index `data/rag/index/health_education_v4_2_c220.sqlite3`; 220 / 44; same pipeline; no threshold re-selected.

## Acceptance (all must hold, otherwise v4.1 stays in production)
- B1: no v4.2 chunk contains any deleted text; documents without a rule are byte-identical to v4.1; changed chunks
  are only in the 9 documents above.
- B2: on the DEV sets (104 answerable, 79 OOD) every case except v07 (長輩吃飯噎到可以用哈姆立克法嗎？ gold 481) and
  h10 (膝關節炎可以吃葡萄糖胺嗎？ gold 489) keeps its v4 rank; OOD results identical. v07 and h10 asked for the deleted
  content, so their new results are reported, not judged.
- B3: the v4 held-out (headache, regression, unanswerable) ranks identical.
- B4: `eval.verify_production_rag` ALL PASSED on v4.2 with only v07/h10 allowed to differ (their new ranks recorded
  in `eval/results/rag_v4_2_corrections_choice_20261025.json`), latency P95 <= 300 ms.
Paper: the evaluated corpus remains v4 (its numbers stay valid for v4); production is v4.2, whose DEV numbers are
reported next to them.
