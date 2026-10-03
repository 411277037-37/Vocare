# 長者每日簡易回報

## 資料與權限

既有 `life_statuses` 是逐筆生活事件，睡眠欄位代表時數、身體欄位代表數值，不能把「很好／普通／不好」轉成假時數或分數。因此新增最小 `daily_self_reports` 表；不改寫舊生活紀錄、飲水、睡眠歷史、健康設定或家屬摘要。

Migration `20261001_0014_daily_self_reports.py` 接續 `20260930_0013`。複合主鍵 `(senior_id, report_date)` 保證每天每人最多一筆；外鍵沿用 senior，三個值皆可為 NULL，讀取未填寫日期不建立預設紀錄。

- `sleep_status`: `good | normal | poor | null`
- `physical_status`: `good | normal | poor | null`
- `has_eaten`: `true | false | null`，拒絕字串與數字冒充 boolean。

沿用既有 Bearer 與 `authorize_family_link` 本人 guard；未登入為 401，其他長者、家屬（即使有健康授權）為 403。沒有新增家屬讀寫權限。

## API 與日期

`GET /api/v1/seniors/{senior_id}/daily-self-report` 回傳 `senior_id`、`report_date`、`day_ends_at` 及三個 nullable 欄位。

`PATCH` 同一路徑，使用部分更新，例如 `{"sleep_status":"good"}`、`{"physical_status":"normal"}`、`{"has_eaten":false}`。空物件、非法狀態及 body 中偽造 senior_id／日期皆拒絕。明確 null 可清除指定欄位；省略欄位不受影響。原子 upsert 只更新提供的欄位，避免三列並行回應互相覆蓋。

日期由後端沿用 `settings.app_timezone`（預設 Asia/Taipei）從 UTC 現在時間轉換。使用者不能指定日期；回應包含該時區下一個午夜 `day_ends_at`。前端以此期限清除昨日答案並重新讀取，回到視窗與送出前也檢查期限，不直接用 UTC 日期切日。

## 介面與同步

`DailyCheckin` 直接插入長者今日總覽的今日照護區，只有本人 session 才顯示，沒有彈窗或額外送出。三列直接展示 8 個選項；月亮、愛心、餐具圖示為裝飾、文字負責名稱。選中同時有勾選、外框、顏色與 aria-pressed。

每列獨立寫入鎖；成功才更新選中項，失敗保留最後成功值並顯示可重試訊息。PATCH 回應只合併對應欄位；寫入使舊 GET 失效；跨日、卸載與帳號切換使舊請求失效。Token refresh 只更新目前 session 參照，不重建進行中的寫入週期，避免按鈕停留在儲存中。草稿與 Token 不新增本機儲存，狀態不輸出到 console 或 URL。

摘要元件只停止渲染 `ActivityEmptyState`、`SleepTrend`；飲水、水球 `#78BCE8`、體重公式、用藥時序及原有操作均保留。原生活紀錄與睡眠工具函式未刪除或改寫。

樣式限定 `.daily-checkin`；按鈕至少 48px、自然換行、清楚 focus-visible 與 aria-live。`page.tsx` 只有 import 與元件插入，`layout.tsx` 只加入 scoped CSS；不改 sidebar、外層 grid/flex、globals.css 或 breakpoint。

## 驗證

- 相關 Node：42 項通過（每日回報 6 項、圖形摘要 21 項、授權／設定 15 項）。
- 相關後端：20 項及 7 項子測試通過；補強已授權家屬仍拒絕後，該本人權限與跨日案例再次通過。
- 隔離 migration：舊資料保留、複合鍵與狀態約束、upgrade／downgrade／upgrade 通過。health／telemetry 歷史 migration 測試固定原版本，head 契約更新至 0014。
- TypeScript、ESLint（0 errors、既有 4 個 img warnings）、production build、Sites artifact 與敏感內容掃描通過。
- 單一每日回報 E2E：1／1 通過；刷新／重新登入、部分更新、桌面／390px／200% 字體、鍵盤、axe 與 sidebar 寬度檢查通過。無 retry、skip、timeout；artifact allowlist 與敏感內容掃描通過。
- `git diff --check` 通過。
- 未執行完整 Node、完整後端、完整 E2E 兩輪；依本輪驗證範圍只跑相關測試。

本機常駐資料庫未由本輪升級，人工驗收前需依既有 setup/release 流程套用 0014 並使用新版 backend。使用合成帳號確認手機觸控、文字閱讀及螢幕閱讀器體驗。不可用舊 schema 啟動新版模型。

## 今日照護與快速飲水（0015）

- 今日提醒沿用既有提醒狀態與完成操作，依時間顯示最近三筆待完成事項；「查看全部」仍使用既有行程頁。
- 提醒放在內部雙欄上方；白色飲水／用藥摘要在左，每日回報在右。下方為「用藥設定」「提醒設定」，只移除今日總覽重複的生活狀態入口，不刪除歷史功能。
- `senior_settings.water_cup_ml` 保存常用杯容量，只允許 150、200、240、250、300，預設 200。可在未填身高／體重前單獨儲存杯容量，沿用本人設定 PATCH。
- `water-cups.ts` 統一換算杯數（最多一位小數）；實際 ml 不變。每日目標仍僅由 `health-settings-data.ts` 的體重 × 25 計算。
- 快速飲水沿用 `POST /api/v1/life-statuses`，加上 `quick_event_id`。UUID 在未確認成功時保留於記憶體，重試使用相同內容；後端同一長者事件唯一，避免不確定網路結果造成重複紀錄。
- `GET /api/v1/seniors/{senior_id}/water-intake` 回傳當日真實總量、可撤銷 ID 與下一個當地午夜。`DELETE /api/v1/seniors/{senior_id}/water-intake/{record_id}` 僅允許本人撤銷今天最新、帶快速事件 ID 的飲水紀錄；一般歷史紀錄不可撤銷，其他使用者與家屬皆不可操作。新增與撤銷共用長者資料列鎖。
- Migration `20261002_0015_water_cup_size.py` 接續 0014，增加杯容量與原生活紀錄上的可空事件 ID／唯一限制；舊紀錄維持原 ml，舊設定預設 200，不新增第二套飲水資料表。
- 無體重仍可記錄杯數與 ml，但不提供假目標或進度；有目標時保持 ml 進度語意及達標／超標文字。水球顏色仍是 `#78BCE8`。
- 接線限於 `page.tsx` 今日照護區與健康設定；樣式限定 `daily-checkin-*`、`quick-water-*`、`health-settings-form`。沒有修改 sidebar、外層 grid、既有 breakpoint 或 globals.css。

## 長者導覽整理

長者主選單保留今日總覽、行程與提醒、家屬協作、陪伴與活動、安全與求助、設定與隱私。
「用藥與健康」僅移除 sidebar 入口，舊 health view 安全顯示今日總覽；自訂飲水仍可由行程與提醒的日常生活提醒進入。
「機器人與裝置」移至設定與隱私的設定卡，重用原完整 device view（裝置狀態、移動與視野、離線與同步）。詳細頁提供返回設定與隱私，sidebar 持續標示設定；沒有新增配對能力或改變原裝置內容／權限，感測權限仍由感測與資料管理。
