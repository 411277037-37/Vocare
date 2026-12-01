# 衛教檢索語料（2026-12-02 起 demo 使用 v8-clean）

VoCare 回答健康問題時檢索的語料與索引。

## v8-clean（預設，隨 repo 提供）

- `sources_v8_clean.json`：43 篇文章的標題、分類、原文網址、授權與審查紀錄。
- `documents_v8_clean/`：處理後的內文，以及原始擷取內文、原始頁面雜湊與每一步處理。
- `index/health_education_v8_clean_c220.sqlite3`：292 段，`intfloat/multilingual-e5-small`；索引內記錄 `corpus_version=v8-clean`，
  Agent 的 `/health` 會從檔案讀出版本、SHA-256 與段落數。
- `v8_clean/cleaning_report.json`：與 v8 相比每篇清理前後的字數、段落數與被移除的內容。

來源：衛生福利部國民健康署、衛生福利部、食品藥物管理署、長照專區（1966）、心理健康司，每篇都依「政府資料開放授權條款－第 1 版」
逐篇審查（詳見 VoCare repo 分支 `feat/health-rag-v8` 的 `docs/HEALTH_CORPUS_LICENSE.md`）。v8-clean 是 v8 只移除網頁 JavaScript、CSS、
「回上一頁」與 QR code 圖片說明的版本，沒有改動醫療內容、沒有增減文章。回覆時標示來源；內容不構成醫療建議。

## v7.1（不再使用）

v7.1 的 62 篇中有 51 篇來自臺中榮民總醫院衛教資訊網，網站載明「未經允許請勿任意轉載、複製或做商業用途」，未取得同意，
因此 2026-12-02 起不再隨 repo 提供、也不再作為預設或自動備援；目錄中只留下 11 篇開放授權的頁面與 `sources_v7_1.json` 供紀錄。
Git 歷史中仍有舊檔案，是否清理需專題負責人決定（不會擅自改寫歷史）。
