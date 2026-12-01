# 衛教檢索語料 v7.1（正式版）

VoCare 回答健康問題時檢索的語料與索引，與開發機正式使用的版本相同（2026-11-11 起）。

- `sources_v7_1.json`：62 篇文章的標題、分類與原始網址。
- `documents_v7_1/`：擷取的內文（含擷取時間、修訂日期與內容雜湊）。
- `index/health_education_v7_1_c220.sqlite3`：已切段（541 段）並以 `intfloat/multilingual-e5-small` 建好的索引。

來源都是政府機關網站：臺中榮民總醫院衛教網（ihealth.vghtc.gov.tw，51 篇）、衛生福利部國民健康署（www.hpa.gov.tw，6 篇）、
衛生福利部（www.mohw.gov.tw，5 篇）。著作權屬原機關；VoCare 回覆時會標示來源，只供本專題教學與展示使用，請勿另行散布或改作。
內容不構成醫療建議。
