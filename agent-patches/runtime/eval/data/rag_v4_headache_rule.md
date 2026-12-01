# Corpus v4: headache-related sources (pre-registered 2026-10-23, before any document was added or index built)

Motivation: in the chat (2026-10-23) the person asked「那有頭痛的部分」and「那有天氣的部分嗎」and got the
no-evidence reply. No document in production R (corpus v2) is about headache: 頭痛 appears only as a
symptom in 702 (認識高血壓) and hpa-10744 (天熱了). The person asked to add health-education data.
Corpus v3 (v2 + mohw-72895 cold weather) failed its held-out confirmation the same day
(rag_v3_cold_choice_20260930.json, cold Top-3 5/10 < 8), so production stays R.

Search for sources (the three sites the loader already supports): ihealth.vghtc.gov.tw site search
「頭痛」(71 results),「偏頭痛」(2),「緊縮型頭痛」(0); web searches of hpa.gov.tw and mohw.gov.tw. None of
the three sites has a page about headache itself; headache appears inside other topics. Other hospitals'
headache leaflets are PDFs, which the pipeline does not read; adding them would be a different source type.

## Candidate V4
- Documents: the 34 v3 documents unchanged (the 33 v2 documents + mohw-72895) plus three 臺中榮總護理衛教
  pages chosen by content only (their text was read; no retrieval was run with them):
  - 1646「常覺得脖子緊，我快中風了嗎？腦中風前有什麼預兆」(revision 2024-10-20): sudden severe headache
    (突然頭痛欲裂) and other stroke warning signs need prompt medical care; neck stiffness is usually not a
    stroke sign; avoid forceful neck massage or 刮痧.
  - 757「認識腦中風」(2024-03-19): stroke types, risk factors, symptoms including 劇烈頭痛, rehabilitation,
    prevention.
  - 3627「太熱不是小事！認識中暑與熱衰竭」(2026-09-11): heat stroke vs heat exhaustion, who is at risk
    (older people, some medicines), symptoms including 頭痛 and 頭暈, first aid, prevention.
  Not added: 727「認識感冒」(headache only as a cold symptom; DEV labels flu questions neg_12 and no01 as
  out-of-corpus, so it needs its own round), 1084 (kidney patients), 773 (pain reporting), and the other
  search results (headache only as a symptom of an unrelated condition).
- Category for the three: 急症 for 1646 and 757 (as hpa-15126), 熱傷害 for 3627 (as hpa-10744/10751).
- Catalog data/rag/sources_v4.json, documents data/rag/documents_v4/ (v3 documents copied unchanged,
  identical content hashes checked), index data/rag/index/health_education_v4_c220.sqlite3.
  Production files untouched until adoption.
- Chunking 220 / 44 (production). Every passage must be <= 204 reranker tokens; otherwise stop.
- Pipeline identical to production R: cosine 0.85, hybrid, pool 8, bge-reranker-v2-m3 float16 256,
  T_r -1.8 (NOT re-selected), max 5, window fallback off.

## Gold expansion (fixed here, by document content; no retrieval was run)
- rag_18 (出現臉歪、手無力、說話不清怎麼辦？): + 1646 (section 五 lists these signs and says to seek care).
- nv17 (老人家為什麼比較容易中暑？): + 3627 (section 二, older people).
- nv18 (中暑的人要怎麼急救？): + 3627 (section 四).
- nv20 (天氣熱長輩要怎麼補充水分？): + 3627 (section 五, 補充水分).
- h14 (中暑可以吃退燒藥嗎？): + 3627 (section 四, avoid 退燒藥).
- w22 (有人中暑了可以給他喝什麼？): + 3627 (section 四, diluted salty drinks).
- w23 (吃哪些藥會讓老人家比較容易中暑？): + 3627 (section 二, 利尿劑, 三環抗憂鬱劑, 抗精神病藥劑).
- v14 and h15 keep the v3 expansion (mohw-72895).
- Not expanded: nv19 (熱傷害有哪幾種？: 3627 covers two of the four kinds), h13 (中暑 at home: not stated).
No other DEV label changes. OOD labels are not changed; an OOD question answered by V4 counts as a failure.

## DEV (all sets used before; 104 answerable, 79 OOD), same sets and protocol as the v3 round
V4 is feasible only if, versus production R on the same DEV sets (same gold):
- D1: total Top-1 >= R, total Top-3 >= R, total no-result <= R
- D2: total OOD rejected >= R
- D3: added median latency vs A <= 150 ms and total P95 <= 300 ms
- D4: strict improvement: total Top-3 > R or total no-result < R
Infeasible -> keep R; the held-out stays unused.

## Confirmation (once, only if DEV feasible and after the user approves)
eval/data/rag_v4_headache_holdout.json (new; the v3 held-out is used up): 10 headache/stroke/heat
answerable, 6 regression answerable, 10 OOD. V4 vs R:
1. headache: V4 Top-3 >= 8/10 and V4 Top-3 > R Top-3   (same bar as the v3 round)
2. regression: V4 Top-3 >= R Top-3 and V4 no-result <= R no-result
3. OOD rejected: V4 >= R
Pass -> adopt V4 in production. Fail -> keep R.

## Disclosure
Before this rule, exploratory searches were run on production R only (v2 index, `app.rag.cli search`):
「那有天氣的部分嗎」「那有頭痛的部分」「天氣變冷要注意什麼」「天氣很熱長輩要注意什麼」「頭痛怎麼辦」「頭暈怎麼辦」.
None of them is in the held-out set. No search was run with any new document.
