# 第十階段：真實瀏覽器驗收與長者無障礙

## 執行

先安裝既有 backend requirements 與 frontend lockfile 依賴；已安裝時不必重做。
使用 Docker、Python 3.11+、Node 22.13+，並安裝 Chromium：

```sh
cd frontend
npx playwright install chromium
cd ..
backend/.venv/bin/python scripts/run_e2e.py --repeat 2
```

沒有本機虛擬環境的 CI 使用 `python scripts/run_e2e.py --repeat 2`。
前端亦提供 `npm run test:e2e`。開發中只跑相關組：

```sh
backend/.venv/bin/python scripts/run_e2e.py --repeat 1 --grep 'permissions and water'
backend/.venv/bin/python scripts/run_e2e.py --repeat 1 --grep 'accessibility: core'
```

預設兩次僅供最終驗證；開發中使用一次及 `--grep`。不配置 retry，不接受跳過的失敗測試。

## 架構與資料安全

- 沿用現有 FastAPI、SQLAlchemy、Alembic、Vinext、Cookie Session、權限、聯絡人與通知架構；沒有新增測試用 HTTP endpoint、資料表或登入系統。
- 每次產生隨機名稱 PostgreSQL 17／Mailpit 容器，僅綁定 `127.0.0.1` 隨機 port。資料庫名固定符合 `vocare_e2e_<random>_test`。PostgreSQL 資料存於 tmpfs；沒有掛載現有資料 volume、Docker socket、host network 或 privileged。
- 執行既有 migration，後端 `/health/ready` 成功及前端可回應後才執行 Chromium。
- 依 Git 檔案清單將原始碼複製到暫存目錄，排除所有 `.env*`、秘密與備份；Vite 不會接觸原工作區環境檔。Backend 額外使用 `APP_ENV=test` 及 `VOCARE_SKIP_DOTENV=1`。
- 子程序僅繼承工具所需 OS 變數。JWT 與帳號密碼每次隨機產生，不讀 deployment Secret。
- 每測試經真實註冊、SMTP 郵件、驗證 API 建立自己的帳號。每個 BrowserContext 不共用 Cookie；不使用真實使用者或 Demo seed。
- 每測試只刪除自己隨機 email prefix 的資料與 Mailpit 郵件。清理程式同時檢查 loopback、精確資料庫名與 prefix。結束或失敗後停止本次容器並刪除暫存原始碼／服務日誌，Docker `--rm` 移除其儲存層。
- 瀏覽器拒絕非本次 origin 請求，後端 socket guard 拒絕非 loopback 連線；AI Key 留空，SMTP 僅導向 Mailpit。沒有真實電話或外部 AI 呼叫。

## 驗收範圍

1. 登入錯誤／成功、`/auth/me` 決定角色、重新整理 refresh、登出資料清除、logout-all 舊 Session 失效。
2. 使用本次簽章金鑰使單次真實請求的 Access Token 過期，驗證後端 401、refresh 成功；不偽造 API 回應。
3. 真實家屬邀請綁定、未授權提示、長者 UI 授權、200 + 300 ml 飲水與兩端摘要／七日趨勢、UI/API 非法值拒絕。
4. 撤權後在 5 秒 polling 加回應處理時間內清除資料；延遲一份真實後端摘要回應至撤權後才交給 UI，確認舊回應不能恢復敏感資料。MutationObserver 同時檢查短暫洩漏；沒有 mock VoCare 回應。
5. 求助、五分鐘同類去重、家屬 open → acknowledged → resolved、重新整理持久性。
6. 到期用藥服用／稍後／略過、到期行程完成／稍後、家屬狀態、通知唯一性。使用當下前一分鐘的本次資料，不等待十分鐘或半小時。
7. 後端聯絡人、Demo 確認／響鈴／模擬接通／掛斷、家屬紀錄及無 `tel:` 連結。
8. Mailpit 的 Email 驗證與密碼重設、一次性 Token、重設後舊 Session 拒絕。

## 無障礙

- 共用 AccessibleDialog 管理初始焦點、Tab／Shift+Tab 循環、背景 inert、關閉後焦點還原。儲存按鈕暫時 disabled 導致焦點落到 body 時仍可使用 Escape／Tab。
- 一般對話框可 Escape；求助確認、到期提醒及進行中 Demo 通話須使用明確操作，不因 Escape 默默完成、取消或掛斷。
- 保留眼睛／插畫與主要版面，沿用 reduced-motion 眨眼排程；CSS 停用非必要動畫與轉場。
- 可見高對比 focus、至少 44 px 按鈕與 summary、可捲動 dialog、放大字體後仍可操作主要按鈕。
- 授權／感測開關同時呈現「已開啟／已關閉」和 `aria-pressed`；導覽圖示在窄版仍有 accessible name；留言有真實 label；求助與狀態訊息具 live region。
- 修正藥品名稱輸入造成欄位重新掛載及失焦；逐字鍵盤測試防止回歸。
- axe 掃描登入、陪伴、通話、長者總覽、飲水、授權、求助、家屬總覽／留言與用藥輸入。保留所有規則，不隱藏問題元素；critical／serious 必須為零。

## 報告與 CI

`frontend/e2e-artifacts/<run>/report.json` 只含靜態測試名稱、狀態與時間；axe JSON 只含規則、嚴重度和 selector。失敗才截圖，遮罩輸入欄位、帳號選單及 live status／alert。

禁止原始 Playwright trace、影片、HTML report、網路 header、Cookie、Token、密碼、SQL dump 與 `.env` artifact。原始 trace 會包含驗證連結與 HTTP credentials，因此使用遮罩截圖及最小 JSON 證據。所有產物皆 gitignored。

`check_e2e_artifacts.py` 檢查檔案 allowlist、JSON schema、敏感內容及 PNG metadata；驗證通過才複製或上傳。CI E2E job 執行相同入口兩次，只在 job 失敗時上傳安全證據，保留七天。現有 backend/frontend jobs 與 PGDG PostgreSQL 17 client 安裝完整保留。沒有部署、推送 image 或正式資料操作。

參考：[Playwright fixtures](https://playwright.dev/docs/test-fixtures)、[Mailpit API](https://mailpit.axllent.org/docs/api-v1/)。

## 真人驗證仍需涵蓋

以實際長者及家屬測試 VoiceOver／NVDA 朗讀順序與繁體中文語音理解、實際觸控裝置和系統字體放大、低視力對比偏好、麥克風權限／語音喚醒與緊急情境文案理解。自動化測試不宣稱完成所有輔具、Safari／Firefox 或真實電信服務驗證。Demo 不會撥出電話。

## 最終實際驗證紀錄（2026-09-16 收尾）

分支 `feature/e2e-accessibility`，基準 HEAD `f35594141fc2d154d3703143697e39fe63e96cd0`。下列成功結果沿用中斷前的最終命令輸出，收尾時未重跑：

| 驗證 | 結果 |
| --- | --- |
| 完整後端 pytest | 118 passed、63 subtests passed；1 warning；51.96 秒 |
| 既有前端完整測試 | PASS；68 項（依現有宣告與參數化案例核對，原成功摘要未保留數量行） |
| 完整 Chromium E2E | 14/14 × 2 次；兩次分別約 62.2、73.7 秒；無 retry、skip 或 flaky failure |
| axe 核心畫面 | 兩次報告均零 findings，critical／serious 為零 |
| TypeScript | PASS |
| ESLint | PASS；0 errors，4 個既有 `next/no-img-element` warnings |
| Python compileall | PASS |
| Alembic heads | 唯一 `20260913_0011 (head)` |
| Production build | PASS |
| Sites artifact validation | PASS |
| Production Secret／loopback scan | PASS；由 `validate-artifact.sh` 呼叫既有 `check-production-artifact.mjs` |
| CI YAML／shell | PASS；22 個 shell 區塊；原 backend/frontend jobs 與 PGDG 安裝未變更 |
| E2E artifact allowlist／敏感內容掃描 | 兩次均 PASS |
| git diff --check | PASS；本次文件收尾後重新執行一次 |

前端 68 項的靜態核對：聯絡／通話 21、Auth／Session／Recovery 19、飲水邏輯 21、飲水 UI 1、rendered HTML 3、production 3。沒有為了取得數量而重新執行測試。

完整後端回歸包含已配置隔離資料庫的 migration 與備份／還原測試。正式 build 在排除 `.env*` 的原始碼副本執行；macOS 沒有 GNU timeout，因此使用同一 `vinext build` 並由父程序限制 240 秒，再執行既有 artifact 驗證。

最終 E2E 的本機證據位於已忽略的 `frontend/e2e-artifacts/fa90743d2a97-1/` 與 `fa90743d2a97-2/`。本次收尾僅核對既有輸出、精確檔案清單及測試案例數量；16 個實作／設定檔與成功驗證副本逐一相符，沒有改動程式。更新本文件後再執行一次 `git diff --check`。

開發恢復時先沿用已通過的登入、警報、用藥／行程與郵件測試紀錄，只針對撤權競態、通話、Session 邊界與無障礙補測；穩定後才做一次完整回歸與最後兩次完整 E2E。沒有刪除、跳過或弱化失敗測試。收尾未重建分支、安裝依賴或重跑任何已通過測試。

Git 交付內容為 8 個已追蹤檔修改、9 個新檔、0 刪除，全部尚未提交。沒有 commit、push、PR、部署、讀取／修改真實 `.env`、執行 reset-demo 或清除既有資料。遠端新 CI job 尚未觸發（依要求不推送）；其相同測試入口已在本機通過。真人輔具及跨瀏覽器驗證範圍見上節。
