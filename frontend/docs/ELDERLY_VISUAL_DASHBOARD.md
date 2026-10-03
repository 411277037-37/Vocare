# 長者圖形摘要接線與合併界線

後續每日簡易回報分支已停止在今日總覽渲染活動量與睡眠時數摘要，改為獨立的三列本人回報；飲水與用藥摘要保留。以下其餘段落記錄圖形摘要階段的設計與驗證；目前每日回報契約見 `ELDERLY_DAILY_CHECKIN.md`。

本分支不修改左側導覽、dashboard shell、sidebar/content grid、外層欄寬或 globals.css。

## 接線位置（請與後續版面分支保留）

- `app/page.tsx`：import `ElderlyCareVisualSummary`；`renderOverview()` 的 `care-group` 標題下插入一個元件，傳入既有 `apiStatus`、`dailySummary`、`weeklyTrend`、`medicationPlans`、`medicines`，以及 `seniorSettings.weight_kg` 與既有 `openTool` 設定入口。摘要不增加 fetch 或 timer；健康資料使用既有 settings API。
- `app/layout.tsx`：載入 `elderly-visual-dashboard.css`。所有選擇器限定 `.elder-visual-summary`；container query 只切换內部兩欄／一欄，無外層 breakpoint、zoom 或 scale。
- 元件與純函式在 `elderly-care-visual-summary.tsx`、`elderly-visual-data.ts`；後續版面修正請保留以上接線，不複製資料同步機制。

## 資料邊界

- 飲水：daily summary 的真實 ml；目標依最新有效體重計算。沒有體重時不提供水位、百分比或 progressbar，顯示填寫體重提示及設定入口。超過目標仍顯示真實飲水量及超過量，液面固定全滿。
- 用藥：既有有效計畫的實際提醒時間，加上今日紀錄覆蓋狀態；`pending` 表示計畫尚無完成回應，不能解讀為已服用。最多顯示六個節點，完整操作沿用下方原入口。
- 活動：API/Android 未提供步數或活動分鐘，不從位置、電量或 latest_activity_at 推算。
- 睡眠：weekly trend 的本人回報時數；缺漏不補零、不跨缺漏連線，一筆只顯示數字。現有生活回報把「昨晚睡得還可以」轉成 7.5 小時，本分支未更改此既有輸入方式；本摘要不宣稱裝置量測或睡眠品質判斷。
- 載入／錯誤不呈現傳入的舊資料；切換帳號仍由既有 AuthGate key 與同步序號清除。家屬頁不使用這個元件。

## 之後合併版面修正的驗證

重跑 `elderly-visual-dashboard.test.mjs`、喝水／用藥／授權與登入相關 Node 測試、TypeScript、ESLint、build/artifact 掃描。
再跑 `elderly-visual-dashboard.spec.ts`（六種寬度、200% 字體、sidebar 有／無新元件寬度比較、元件縮排與真實資料更新），以及完整兩輪 E2E。
本次 E2E 的版面断言只檢查新增摘要及其對 sidebar 的影響，不藉此修改既有全頁問題。

## 身高／體重保存及公式

- 沿用 `senior_settings.height_cm`、`weight_kg` 與 `/api/v1/seniors/{senior_id}/settings` GET/PATCH。原有本人 guard 不變；即使已綁定且可看健康資料，家屬也不能讀寫這份本人設定。
- Migration `20260930_0013_health_settings.py` 接續 `20260916_0012`。兩欄可為 NULL，舊帳號不套入預設值、不改動其他設定。只在一次性資料庫驗證 upgrade／downgrade／upgrade，不自動升級使用者的本機資料庫。
- API 和資料庫限制：身高 50～250 cm、體重 10～400 kg，可含小數；這些是輸入防呆界線，不是健康判定。表單不截斷輸入，後端拒絕字串、布林、非有限值、越界值與明確 null；省略欄位則保留舊值，既有 NULL 代表尚未設定。
- 唯一目標公式：`health-settings-data.ts` 的 `dailyWaterTarget` 使用 `Math.round(weightKg * 25)`。身高不參與公式，不建立體重或目標歷史。
- 唯一進度計算：`elderly-visual-data.ts` 的 `waterProgress`，`fillRatio` 限制 0～1。`data-fill-ratio` 及 `--water-level` 供穩定測試；CSS 液面從底部升起，圓形 overflow hidden，reduced motion 關閉 transition。
- 有目標才提供 progressbar：min=0、max=目標 ml、now=min(實際 ml,目標)，`aria-valuetext` 與可見文字保留完整實際 ml；超過量另顯示，不讓 ARIA 數值超界。
- `HealthSettingsForm` 在個人與介面中掛載，欄位錯誤與 input 關聯。取消／關閉不儲存；API 失敗保留草稿；輪詢不覆蓋編輯內容。既有 AuthGate 身分 key 負責切換帳號時卸載。
- `page.tsx` 的 `persistSeniorSettings` 統一健康資料與感測設定寫入鎖，並使較舊 GET 失效。成功回應更新現有 settings state，水球立即使用新目標；不修改飲水歷史。
- 新樣式只在 `health-settings.css` 的 `.health-settings-form` 及原摘要 namespace；`layout.tsx` 僅加入樣式 import。沒有修改 globals.css、sidebar、外層 grid/flex 或 breakpoint。
- CI rollback dry-run 與測試中的 head 契約更新為 0013；保留 schema compatibility 驗證，telemetry migration 測試仍明確驗證 0012 的升降版行為。

## 合併與本機驗收

合併組員的響應式修正時，保留 `page.tsx` 的摘要資料接線、personal 分類內的 `HealthSettingsForm`、settings 同步與寫入鎖，以及 layout 的兩個 scoped stylesheet imports。重跑健康設定／摘要／family-permissions Node 測試、TypeScript、ESLint、build 掃描、摘要 viewport E2E 與完整兩輪 E2E。

本機舊 backend 尚未由本次工作升級。人工驗收前須依既有 release/setup migration 流程升至 0013，並使用更新後 backend。先用合成測試帳號檢查閱讀、觸控及螢幕閱讀器體驗；活動量仍無資料，不顯示假數字。

## 本次驗證結果

- 新增／相關 Node 39 項通過；完整 Node 134 項通過。
- 完整後端 191 項及 70 項子測試通過；新健康設定測試 18 項、migration 保留資料測試 1 項包含於其中。
- 新建 schema、舊帳號 NULL、既有設定保留、DB constraint、upgrade／downgrade／upgrade 都在一次性 PostgreSQL 驗證；唯一 head 為 `20260930_0013`。
- TypeScript、Python compileall、production build、Sites artifact 與 production Secret／loopback 掃描通過。ESLint 無 error，只有既有 4 個 img warnings。
- CI YAML 與 release/rollback shell 語法通過；使用完整 Git SHA 的 release／rollback dry-run 通過，沒有移除 schema compatibility 檢查。
- 最終摘要 E2E 單一案例通過，包含身高體重儲存、刷新／重新登入持久化、水位上升、達標／超標、六種寬度、200% 字體、鍵盤、axe、sidebar 寬度不變與切換帳號清除；artifact allowlist 與敏感內容掃描通過。
- 完整 E2E 最終兩輪各 19／19 通過，無 retry、skip、timeout 或 flaky failure；兩輪 artifact allowlist 與敏感內容掃描均通過。最終 `git diff --check` 通過。
- 開發驗證中修正的測試根因：auth migration 在舊 schema 執行最新版 seed（改為先到 head，保留明確 auth 降版與資料保留斷言）；telemetry 未來時間在 collection 階段固定（改為案例執行時產生）。未 skip、移除或弱化斷言；未修改正式 auth／telemetry 實作。
- 暫存驗證腳本曾遇到 PostgreSQL 初始化 readiness 與備份目錄缺漏，已修正暫存腳本；沒有將環境 workaround 放入正式產品。
- macOS build 在不含任何 .env 的暫存副本執行等價 `sites-env.sh -- vinext build`、artifact 驗證及完整 Node glob，Python 提供原 build timeout，未安裝 GNU timeout 或新增依賴。
