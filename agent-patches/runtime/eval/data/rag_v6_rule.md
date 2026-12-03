# Corpus v6: pages for the elder-question gaps (pre-registered 2026-10-25, before any v6 document was added or
index built)

Why: the readiness check (`eval/results/rag_elder_readiness_20261025.md`) answered 22/60 elder questions from the
corpus. The person asked to fix everything ("那可以幫我改到最好嗎", 2026-10-25), taken as approval to run the one
confirmation if DEV passes. This round uses the v5 lessons: the elder set is part of DEV with gold fixed from the
documents; OOD labels are checked against the documents before the run; outdated text is deleted first.

## Candidate V6 = production v4.3 plus 14 pages (all read in full, no retrieval run with them)
臺中榮總: 919 糖尿病之併發症 (2026-03), 917 糖尿病的飲食治療 (2026-03), 693 失智症的問題行為照顧 (2024-02),
1162 失智長者日常照顧的撇步 (2024-10), 590 認識憂鬱症 (2024-03), 1702 在家裡照顧腦中風病患 (2024-11),
1027 姿勢性低血壓 (2024-03), 740 如何維護居家環境安全 (2026-09), 1038 失智症者之社會福利資源 (2026-03),
704 正確就醫與善用醫療資源 (2026-09), 1695 吃健康食品會不會恢復比較快 (2026-09), 3411 失智症營養照護 (2026-04);
衛福部: mohw-73952 長者跌倒與救援三步驟 (2023-03), mohw-75291 長照平安五守則 / 照顧者專線 (2023-07).
- 704: its 四大癌症篩檢 lines (screening ages changed in 2025: breast 40-74, colorectal 45-74) and the
  hospital-specific opening hours / phone lines are deleted by `OUTDATED_TEXT` (deletion only) before indexing.
- Not added, decided by content before the run: 958 吸入性肺炎 (its conclusion partly answers DEV OOD no16
  「長輩得了肺炎一定要住院嗎？」), 1212 失能長者之照護 (partly answers DEV OOD no03 「耳朵越來越聽不清楚該怎麼辦？」),
  423 感冒 (English text), 439 譫妄 and 503 預防跌倒 (inpatient care).
- Catalog `data/rag/sources_v6.json`, documents `data/rag/documents_v6/` (v4.3 files byte-identical), index
  `health_education_v6_c220.sqlite3`; 220 / 44; same pipeline; T_r not re-selected; every passage <= 204 reranker tokens.

## Labels fixed here (by document content, before the run)
- DEV OOD no15 「腎功能不好可以吃蛋白質嗎？」 becomes answerable with gold 428 (it states kidney-failure protein,
  0.8-1 g/kg/day; DEV answerable w06 already has gold 428). DEV OOD is therefore 78.
- Gold expansion for existing DEV answerables: w09 (常頭暈的長輩浴室和廁所要怎麼布置？) + 740, 1162;
  rag_01 / nv16 (預防跌倒) + 740, mohw-73952, 1162; h06 (失智預防走失) + 693, 1162, 1038; nv07 (失智照顧) + 693,
  1162, 1038, 3411; h07 (失智幻覺) + 693; rag_17 / h19 (情緒、憂鬱的陪伴) + 590; nv04 / w18 (低血糖) + 919;
  nv03 (糖尿病症狀) + 919; v12 (憂鬱症藥多久有效) + 590.
- Elder gold: `eval/data/rag_v6_elder_gold.json` (10 questions have no document: they count like OOD).

## DEV vs P = production v4.3 (same day)
- D1: the 105 DEV answerables (104 + no15): V6 Top-1 >= P, Top-3 >= P, no-result <= P.
- D2: the 78 DEV OOD: rejected V6 >= P.
- D3: added median latency vs cosine-only A <= 150 ms; P95 <= 300 ms.
- E1: elder questions with gold: V6 Top-3 >= P Top-3 + 8, and no elder question P has in Top-3 is lost.
- E2: elder questions without gold (10): answered V6 <= P.
Infeasible -> v4.3 stays; the held-out stays unused.

## Confirmation (once) — eval/data/rag_v6_holdout.json
1. new topics: V6 Top-3 >= 7/10 and > P
2. regression: V6 Top-3 >= P and no-result <= P
3. unanswerable: rejected V6 >= P
Pass -> production v6 (verify_production_rag updated, ALL PASSED, server restarted). Fail -> v4.3 stays.
