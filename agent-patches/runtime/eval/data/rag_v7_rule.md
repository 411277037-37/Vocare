# Corpus v7: nine pages on caregiving and common conditions (pre-registered 2026-11-11, before any v7 document was
added or index built)

Why: the person asked for more health-education knowledge ("衛教知識可以幫我多加一點嗎", 2026-11-11), taken as approval
to run the one confirmation if DEV passes. The gaps come from what people ask and the corpus cannot answer: DEV
out-of-scope questions on gout, Parkinson's disease, shingles, asthma and urinary infection, and caregiving questions
(pressure injury, tube feeding, a bedridden relative's joints, heart failure) that had no page.

## Candidate V7 = production v6.1 plus 9 pages (all read in full, no retrieval run with them)
臺中榮總: 433 認識壓力性損傷 (2026-06), 742 協助臥床病人執行關節運動 (2026-09), 1229 鼻胃管居家照護 (2026-03),
1010 認識心臟衰竭 (2026-03), 736 認識泌尿道感染 (2026-09), 957 認識氣喘及自我照顧 (2026-06), 767 痛風 (2024-02),
999 認識巴金森氏症 (2026-03), 1014 認識帶狀皰疹（皮蛇） (2026-06).
- 1014: the sentence giving the vaccine's age range (「目前衛福部核准的仿單以50歲到79歲的成年人為主要施打對象，若是50歲以下的
  年輕人，由於發生帶狀皰疹的風險較低，不一定要施打疫苗。」) is deleted by `OUTDATED_TEXT` (deletion only) before indexing:
  it describes one product's label and was not checked against the current one (the 704 lesson). The page still says
  the vaccine prevents shingles, is self-paid and should be discussed with a physician.
- Not added, decided by content before the run: 360 白內障手術須知 (its post-operative section is a picture with no
  text, and it does not say when surgery is needed), 958 吸入性肺炎 (as in v6: it partly answers OOD no16), 1256 and
  1327 (video pages, under 300 characters), 875 (a male external catheter only), 991 (home oxygen only), the kidney
  pages 1055 / 1058 / 1077 / 162 / 164 / 170 (they do not answer the dialysis diet questions people ask).
- Catalog `data/rag/sources_v7.json`, documents `data/rag/documents_v7/` (v6 files byte-identical), index
  `health_education_v7_c220.sqlite3`; 220 / 44; same pipeline; T_r −2.6 and the cosine gate unchanged.

## Labels fixed here (by document content, before the run)
- DEV OOD that the new pages answer become answerable (9): no09 → 736; ho08 → 957; neg_03, no06, ho06 → 767;
  neg_10, ho07 → 999; neg_02, ho10 → 1014. DEV answerables are 114 (105 + 9), DEV OOD 69.
- Stay OOD although their topic now has a page, because the page does not say it: no07 (帕金森會遺傳嗎), no10
  (帶狀疱疹會傳染嗎), wo17 (痛風石要不要開刀), no08 (慢性阻塞性肺病的保養), and the other heart, prostate and eye questions.
- No gold expansion for the 105: where a new page touches an old question it does so for its own patients (999's
  bathroom advice is for Parkinson's disease), which is not the answer to the general question.
- Elder gold: e56 (長期躺床要怎麼避免褥瘡？) + 433. The 10 elder questions without a document stay without one.
- Older held-out sets contain out-of-scope questions on these topics (v2 fix ho07 / ho08, v4 ko02, v5 o10, ...).
  V7 is expected to answer them; `verify_production_rag` reports those sets and scores only this round's.

## DEV vs P = production v6.1 (same day, same labels)
- D1: the 105 earlier DEV answerables: V7 Top-3 >= P, no-result <= P, Top-1 >= P − 1 (one rank-1 swap is allowed:
  v6 failed on a single swap that turned out to be a gold omission).
- N1: the 9 relabelled questions: V7 Top-3 >= 7.
- D2: the 69 DEV OOD: rejected V7 >= P − 3 (four of them sit next to a new page).
- D3: added median latency vs cosine-only A <= 150 ms; P95 <= 300 ms.
- E1: elder questions with gold (50): V7 Top-3 >= P and no elder question P has in Top-3 is lost.
- E2: elder questions without gold (10): answered V7 <= P + 1.
Infeasible -> v6.1 stays; the held-out stays unused.

## Confirmation (once) — eval/data/rag_v7_holdout.json
1. new topics (12): V7 Top-3 >= 9 and > P
2. regression (6): V7 Top-3 >= P and no-result <= P
3. unanswerable (10): rejected V7 >= P − 2 (four are deliberately next to a new page)
Pass -> production v7 (loader defaults, index, topic list of the no-evidence reply, verify_production_rag updated,
ALL PASSED). Fail -> v6.1 stays.
Paper: every RAG number is reported again for v7; the v6.1 numbers describe v6.1.
