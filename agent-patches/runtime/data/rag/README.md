# 衛教檢索語料（2026-12-01 起：v8）

讀者：使用或分享 VoCare Agent 的組員。授權審查與逐篇結果：VoCare repo 的 `docs/HEALTH_CORPUS_LICENSE.md`；
知識庫說明、評估與切換建議：`docs/HEALTH_RAG.md`；來源清單：`docs/HEALTH_CORPUS_SOURCES.md`。

## 這個資料夾有什麼

- `sources_v8.json`、`documents_v8/`、`index/health_education_v8_c220.sqlite3`：**v8**，43 篇、362 段，全部來自網站宣告採
  政府資料開放授權條款第 1 版的機關網站（國健署、衛福部、長照專區、心理健康司、食藥署），且逐篇審查。每篇有授權、日期、
  適用對象、審查狀態等欄位，並保存擷取原文與處理步驟。使用時註明出處（Agent 回答會列出機關與原文網址）。
- `v8/`：候選清單、逐篇審查紀錄、人工判斷與去重結果；`v8/raw/`（原始 HTML）只留在本機，不進 git。
- `sources_v7_1.json`：正式版 v7.1 的 62 篇目錄（標題、分類、網址），沒有內文。
- `documents_v7_1/`：只有 v7.1 中有開放授權的 11 篇（測試用；內容也在 v8）。
- **沒有** v7.1 的 51 篇臺中榮總全文與 v7.1 索引：該網站寫明「未經允許請勿任意轉載、複製或做商業用途」。

## Agent 用哪一份

`app/rag/corpus.py`：`VOCARE_RAG_INDEX` 指定 → 有完整 v7.1 就用 v7.1（開發機）→ 否則 v8。Agent 的 `/health` 回報 `rag_corpus`；
沒有證據時列出的主題只會是該語料實際有的。**v8 不是論文評估 v7.1 時用的語料**，兩者結果不可混用。

## 重建

```bash
python scripts/health_corpus_v8.py review && python scripts/health_corpus_v8.py build
HF_HUB_OFFLINE=1 python -m app.rag.cli build --offline --catalog data/rag/sources_v8.json \
    --documents-dir data/rag/documents_v8 --index data/rag/index/health_education_v8_c220.sqlite3
```
