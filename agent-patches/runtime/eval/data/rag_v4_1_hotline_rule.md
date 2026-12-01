# Corpus v4.1: remove the discontinued 安心專線 number (fixed 2026-10-24, before the index was built)

Why: the content audit (`eval/results/rag_v4_content_audit_20261024.md`, item 1) found that 733「高齡長者情緒關懷」
lists 安心專線 0800-788-995. The ministry moved the line to 1925 in 2019 and the old number is no longer in
service (https://mohw.gov.tw/cp-16-19209-1.html). On v4, 「長輩心情不好可以打哪支專線？」 and 「心理諮詢的電話是多少？」
retrieve that passage. The person approved removing it ("好啊改", 2026-10-24).

## Change (fixed; nothing is selected or tuned)
- A per-article rule in `app/rag/loader.py` deletes exactly the text 「安心專線0800-788-995；」 from 733. No wording
  is added: the line becomes 「• 電話諮詢：生命線1995：張老師1980。」 (both numbers still in service). The system's own
  self-harm reply and the page sidebar already give 1925 and are not changed.
- v4.1 = the 37 v4 documents, with 733 passed through that rule (`content_sha256` recomputed); catalog
  `data/rag/sources_v4.json` unchanged; documents `data/rag/documents_v4_1/`; index
  `data/rag/index/health_education_v4_1_c220.sqlite3`; chunking 220 / 44; same pipeline (cosine 0.85, hybrid,
  pool 8, bge-reranker-v2-m3 float16 256, T_r -1.8). v4 files are kept untouched for reproduction.

## Acceptance (all must hold, otherwise v4 stays in production)
- A1: no v4.1 chunk contains 「0800-788-995」.
- A2: the 36 other documents give byte-identical chunks to v4; in 733 only chunks that contained the removed text
  change.
- A3: `eval.verify_production_rag` on v4.1 reproduces every recorded v4 number: all DEV ranks and OOD results
  (eval/results/rag_v4_headache_choice_20261023.json) and the v4 held-out confirmation ranks, latency P95 <= 300 ms,
  end-to-end checks — ALL PASSED.
- A4: the two questions above no longer return a passage with the old number.
No held-out set is used beyond what `verify_production_rag` already re-runs; no threshold is re-selected.
