# Corpus v4.3: current sources for what v4.2 removed, and 702's outdated targets (pre-registered 2026-10-25,
before any document was added or index built)

Why: after v4.2 the person asked to fix what was left ("修", 2026-10-25): current content for the stroke time
window (removed from mohw-72895) and the hotline (removed from 733), and 702's blood-pressure targets and salt
amount. The person's "修" is taken as approval to run the one confirmation if DEV passes (as "跑，通過就上線" in v4).

## Candidate V43 = production v4.2 plus
- Added (text read in full, no retrieval run with them):
  - 1687「如果中風了能否立刻將阻塞血管打通？」(臺中榮總 2024-11-10, 急症): IV thrombolysis within 4.5 h,
    thrombectomy usually within 24 h, see a doctor at once if stroke is suspected.
  - 1648「氣候會不會誘發腦中風？」(臺中榮總 2026-09-24, 急症): cold and extreme temperatures and stroke risk,
    keep warm, control blood pressure.
  - mohw-19209「全年無休的自殺防治守護者-安心專線1925」(衛福部, category 情緒): 安心專線 1925, 24 h, free; 生命線
    1995, 張老師 1980. Its two mentions of the old number are deleted by `OUTDATED_TEXT` (the history sentence's
    「(0800-788-995)」 and the note line), so the corpus never contains it.
- Deleted from 702 (`OUTDATED_TEXT`, deletions only), against the 2022 Taiwan hypertension guideline (TSOC/THS,
  Acta Cardiol Sin 2022, PMC9121756), section 6.2 「universal BP target of < 130/80 mmHg ... for all
  hypertensive patients」 (older adults included), section 7.1 sodium 2-4 g/day = salt 5-10 g/day:
  「；而年齡大於65歲之老年人，收縮壓目標範圍為130~139mmHg (如下表)」, the garbled office-target table after it,
  「每天不應超過2~4g，」 (salt and sodium confused), 「(身體質量指數20≦BMI<25)」 (HPA normal BMI is 18.5-24).
  Kept: the under-65 target 120~129 / 70~79 (within < 130/80).
- Not added: choking first aid. Official guidance disagrees (2025 AHA / fire agency: back blows then abdominal
  thrusts; Taichung health bureau and several hospitals: no back blows), and no loader-readable page has the
  current sequence. Emergencies are handled by the safety layer (the planner flagged present choking as
  emergency/urgent 2/2, reply with 119).
- Catalog `data/rag/sources_v4_3.json` (v4 catalog + the three), documents `data/rag/documents_v4_3/` (v4.2 files
  copied byte-identically, 702 through its rules), index `health_education_v4_3_c220.sqlite3`; 220 / 44; same
  pipeline; T_r not re-selected. Every passage must be <= 204 reranker tokens.

## Gold expansion (fixed here by document content, no retrieval run)
- v14 (天氣冷的時候長輩早上出門運動要注意什麼？) and h15 (寒流來的時候長輩要注意什麼？): + 1648.
- rag_18 (出現臉歪、手無力、說話不清怎麼辦？): + 1687 (「如果懷疑中風，必須立刻送醫」).
- Declared to change because they asked for deleted content: h02 (高血壓的人一天鹽可以吃多少？ gold 702).
No OOD label changes.

## DEV (the 104 answerable / 79 OOD DEV sets) vs P = production v4.2
- D1: excluding h02, V43 Top-1 >= P, Top-3 >= P, no-result <= P.
- D2: OOD rejected V43 >= P (77/79).
- D3: median latency added vs the cosine-only baseline A <= 150 ms; P95 <= 300 ms.
(No "strict improvement" check: the DEV sets were not written for these topics; that check was the v5 rule's flaw.)
Infeasible -> v4.2 stays; the held-out stays unused.

## Confirmation (once, if DEV passes) — `eval/data/rag_v4_3_holdout.json`
1. new topics: V43 Top-3 >= 6/8 and > P
2. regression: V43 Top-3 >= P and no-result <= P
3. unanswerable: V43 rejected >= P
Pass -> production v4.3 (`verify_production_rag` updated and ALL PASSED before the server restarts). Fail -> v4.2.
