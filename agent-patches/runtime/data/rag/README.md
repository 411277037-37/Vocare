# 衛教檢索語料（2026-12-02 起 demo 使用 v8-limited）

VoCare 回答健康問題時檢索的語料與索引。

## v8-limited（預設，隨 repo 提供）

- `index/health_education_v8_limited_c220.sqlite3`：v8 的 43 篇審查通過文章，原本的 362 段中排除 78 段含網頁 JavaScript 或 CSS 的段落，
  剩 284 段、42 篇（dep-54077 的 5 段都含程式碼而整篇排除；1925 安心專線仍在 dep-8715 與 mohw-19209）。
- `sources_v8.json`：43 篇的標題、分類、原文網址、授權與審查紀錄；`v8_limited/excluded_chunks.json`：被排除的段落與索引雜湊。
- 為什麼不是 v8-clean：切換前鎖定的檢查（分支 `feat/health-rag-v8.2` 的 `eval/data/rag_v8clean_check_rule.md`）中，v8-clean 的檢索與 v8 完全相同，
  但回答檢查的兩項未通過（段落外內容 21.1%，高於 v8 在 2026-12-01 的 10.5%＋5；一題醫療請求被自動檢查判為不合規）。逐題看，失敗的題目都沒有用到
  被清理的文章，且多為「段落有答案卻說沒有資訊」或評估器把引述使用者的話當成建議；但規則事先寫明不通過時改用「v8 並排除有問題的段落」，
  所以照規則使用 v8-limited。v8-clean 保留在下面，待用新的、同一天比較的規則重新檢查。

## v8-clean（保留，未使用）

- `sources_v8_clean.json`：43 篇文章的標題、分類、原文網址、授權與審查紀錄。
- `documents_v8_clean/`：處理後的內文，以及原始擷取內文、原始頁面雜湊與每一步處理。
- `index/health_education_v8_clean_c220.sqlite3`：292 段，`intfloat/multilingual-e5-small`；索引內記錄 `corpus_version=v8-clean`，
  Agent 的 `/health` 會從檔案讀出版本、SHA-256 與段落數。
- `v8_clean/cleaning_report.json`：與 v8 相比每篇清理前後的字數、段落數與被移除的內容。

來源：衛生福利部國民健康署、衛生福利部、食品藥物管理署、長照專區（1966）、心理健康司，每篇都依「政府資料開放授權條款－第 1 版」
逐篇審查（詳見 VoCare repo 分支 `feat/health-rag-v8` 的 `docs/HEALTH_CORPUS_LICENSE.md`）。v8-clean 是 v8 只移除網頁 JavaScript、CSS、
「回上一頁」與 QR code 圖片說明的版本，沒有改動醫療內容、沒有增減文章。回覆時標示來源；內容不構成醫療建議。

## v8 與 v8.1（實驗用，需用 `VOCARE_RAG_INDEX` 指定）

- `index/health_education_v8_c220.sqlite3`、`documents_v8/`：v8 原版 362 段（含 78 段網頁程式碼）；v8-limited 由它排除程式碼段落而來。
- `index/health_education_v8_1_c220.sqlite3`、`sources_v8_1.json`、`documents_v8_1/`、`v8_1/`：v8.1，104 篇、11 類。保留題上段落外內容
  29.0%，未達事先鎖定的條件（`docs/health-rag-v81/REPORT.md`），所以不是預設；v8.2 在這份語料上只改善回答生成（`docs/health-rag-v82/`）。

## v7.1（不再使用）

v7.1 的 62 篇中有 51 篇來自臺中榮民總醫院衛教資訊網，網站載明「未經允許請勿任意轉載、複製或做商業用途」，未取得同意，
因此 2026-12-02 起不再隨 repo 提供、也不再作為預設或自動備援；目錄中只留下 11 篇開放授權的頁面與 `sources_v7_1.json` 供紀錄。
Git 歷史中仍有舊檔案，是否清理需專題負責人決定（不會擅自改寫歷史）。
