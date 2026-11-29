# Apple 健康整合（Apple Health Integration）

第一階段：長者用 iPhone 的「捷徑」（Shortcuts）讀取自己授權的 Apple 健康資料，透過 HTTPS 傳到 VoCare FastAPI；
長者本人與另外取得「Apple 健康資料」授權的家屬，可以在 MacBook 網頁查看。VoCare 網頁本身**不會**讀取 iPhone，
不使用 iCloud API 或 Apple ID 登入，也不會產生或顯示任何模擬數值。

## 1. 修改與新增的檔案

| 位置 | 內容 |
| --- | --- |
| `backend/app/apple_health.py`（新） | 配對、同步、去重、單位與時間驗證、摘要計算、路由 |
| `backend/app/models.py` | `HealthConnection`、`HealthDeviceCredential`、`HealthPairingToken`、`HealthMeasurement`、`HealthSyncLog`；`SeniorFamilyLink.can_view_device_health` |
| `backend/alembic/versions/20261129_0024_apple_health.py`（新） | 上述資料表、索引、家屬授權欄位、存取紀錄類型 `device_health` |
| `backend/app/schemas.py`、`services.py` | 新授權欄位 `can_view_device_health`（預設關閉）與權限對應 `device_health` |
| `backend/app/main.py` | 掛上路由；長者同意時，把最小化摘要附在送給 Agent 的對話請求 |
| `backend/tests/test_apple_health.py`（新） | 後端測試；其他測試只更新 migration head 與 API 數量 |
| `frontend/app/apple-health.tsx`、`apple-health.css`（新） | 同步按鈕、QR 配對視窗、iPhone 配對頁、長者管理卡片、資料 hook |
| `frontend/app/qr-code.ts`（新） | QR Code 編碼器（不新增套件；以 Chrome BarcodeDetector 解碼驗證版本 1–10） |
| `frontend/app/family-health-center.tsx` | 「新增用藥」右側的「同步健康資料」；今日生活回報連動 |
| `frontend/app/page.tsx` | 家屬資料載入、總覽「活動／睡眠」卡、長者設定卡、授權開關、iPhone 配對頁路由 |
| `frontend/app/family-access-center.tsx`、`vocare-api.ts` | 第十項授權與 API 型別 |
| `frontend/tests/apple-health.test.mjs`、`frontend/e2e/apple-health.spec.ts`（新） | 前端單元測試與端對端測試 |
| `語音模型/app/health/device.py`（新）、`app/integration/server.py`、`app/agent/cli.py` | Agent 的 `HealthDataProvider` 與組合後的健康狀態 |

## 2. 架構

```
MacBook 網頁 ──POST /health/apple/pair──▶ FastAPI ──▶ health_pairing_tokens（只存 SHA-256、10 分鐘、單次）
   │  顯示 QR（網址片段 #apple-health-pair=… 不會進伺服器日誌）
   │  每 3 秒 GET /health/apple/pair/status
iPhone 相機掃描 → VoCare 配對頁（長者本人登入、勾選分享範圍）
   └─POST /health/apple/pair/confirm──▶ 建立 health_connections + health_device_credentials（只存雜湊）
                                        回傳同步憑證（只顯示一次）與同步網址
iPhone 捷徑「VoCare Health Sync」──POST /health/apple/sync（Bearer 同步憑證，HTTPS）──▶ 驗證、轉換、去重
                                        ──▶ health_measurements、health_sync_logs
網頁「同步健康資料」──GET /health/apple/status + /health/summary──▶ 只讀後端已收到的資料
Agent 對話 ◀── 長者同意「聊天參考摘要」時，後端附上最小化摘要（不含原始樣本）
```

狀態彼此獨立：裝置連結（`connection.state`）、最近一次同步（`last_sync.status`）、各項資料可用性
（`metrics.*.state`：`ok`、`no_data`、`stale`、`not_shared`、`unavailable`）。配對成功不代表每項資料都已授權。

## 3. API（前綴 `/api/v1`）

| 方法與路徑 | 身分 | 說明 |
| --- | --- | --- |
| `POST /health/apple/pair` `{senior_id, metrics?, companion_summary?}` | 長者本人，或有 `can_view_device_health` 的家屬 | 建立配對；回 `pairing_code`、`shortcut_run_url`（QR 內容）、`activation_url`、`shortcut_install_url`、`expires_at`（舊的未使用配對會失效） |
| `POST /health/apple/shortcut/activate` `{code}` 或 `?code=` | 不需登入（配對碼） | 預先製作的捷徑用配對碼換取同步憑證；404 不正確、409 已使用、410 過期、429 嘗試太多 |
| `POST /health/apple/pair/confirm` `{pairing_token, device_name, metrics[], companion_summary}` | 只有長者本人 | 確認配對；回 `sync_token`（`vch_…`，只出現一次）與 `sync_url`。404 無效、409 已使用、410 過期、403 不是這位長者 |
| `GET /health/apple/pair/status?pairing_id=` | 只有建立者 | `waiting`／`confirmed`／`expired` |
| `POST /health/apple/sync` | 同步憑證（Bearer） | 匯入樣本；回 `status`（`success`／`partial`／`failed`）、`imported`、`duplicates`、`rejected`、`errors`、`message` |
| `GET /health/apple/status?senior_id=` | 長者或有授權的家屬 | 連結、最近同步、`sync_url` |
| `GET /health/summary?senior_id=` | 同上 | 今日步數、最近心率、昨晚睡眠、最近血壓（沒資料就是 `null`，不是 0） |
| `GET /health/history?senior_id=&days=7` | 同上 | 每日步數與睡眠、心率與血壓紀錄 |
| `DELETE /health/apple/connection?senior_id=&delete_data=false` | 只有長者本人 | 解除連結並撤銷同步憑證；`delete_data=true` 會永久刪除資料、同步紀錄與配對紀錄 |

同步樣本格式（一次最多 5000 筆，請求本文上限 1 MB）：

```json
{
  "device_name": "我的 iPhone",
  "samples": [
    {"type": "steps", "value": 532, "unit": "count", "start": "2026-11-29T08:00:00+08:00", "end": "2026-11-29T08:30:00+08:00", "source": "iPhone"},
    {"type": "heart_rate", "value": 72, "unit": "count/min", "start": "2026-11-29T09:30:00+08:00", "source": "Apple Watch"},
    {"type": "sleep_analysis", "value": "Deep", "start": "2026-11-29T01:00:00+08:00", "end": "2026-11-29T02:10:00+08:00", "source": "Apple Watch"},
    {"type": "systolic_blood_pressure", "value": 128, "unit": "mmHg", "start": "2026-11-29T08:10:00+08:00", "source": "血壓計"},
    {"type": "diastolic_blood_pressure", "value": 82, "unit": "mmHg", "start": "2026-11-29T08:10:00+08:00", "source": "血壓計"}
  ],
  "unavailable": []
}
```

- 時間必須是含時區的 ISO 8601；超過 60 天或晚於現在 10 分鐘以上的樣本不匯入。
- 單位：步數 `count`；心率 `count/min`（`bpm` 亦可）；血壓 `mmHg`（`kPa` 會換算）。數值超出合理範圍不匯入。
- 睡眠的 `value` 是階段：`Asleep`、`Core`、`Deep`、`REM`、`Awake`、`In Bed`（中文標籤亦可）。
- `unavailable`：捷徑讀不到的類型（未授權或此 iPhone 不支援），會顯示為「iPhone 未提供」，不會當成 0。
- 去重：有 `sample_id` 時以它為準，否則以「類型＋起訖時間＋數值＋單位＋階段＋來源」雜湊；同一位長者唯一索引。
- 步數：同一小時內 iPhone 與 Apple Watch 取較大的來源，跨小時的樣本按時間比例分攤，避免重複加總。
- 睡眠：以睡眠最完整的來源為主（含它記到的清醒時段），其他來源只補它沒涵蓋的時段；臥床、清醒不算睡眠。
- 血壓：收縮壓與舒張壓需同一來源、開始時間相差 60 秒內才算同一次量測，否則不顯示配對值。

## 4. 預先製作的「VoCare Health Sync」捷徑

### 長者（或協助的家人）只要做三件事
1. **安裝捷徑（只要一次）**：在配對視窗用 iPhone 相機掃描「安裝捷徑」的 QR Code，按「加入捷徑」。
2. **掃描配對**：用 iPhone 相機掃描配對視窗左邊的 QR Code，會打開捷徑並自動帶入配對碼；
   掃描不了時，到「捷徑」App 執行它並輸入畫面上的 8 碼配對碼（例如 `4F7K-9Q2M`，不分大小寫）。
3. **允許讀取健康資料**：第一次執行時 iPhone 會詢問，請允許「步數」（之後版本再加心率、睡眠）。

不需要設定網址、Authorization 標頭或 JSON；之後每次執行捷徑（或用「自動化」每天固定時間執行）就會同步，網頁每分鐘自動更新。

### 安全設計
- 公開分享的捷徑裡**沒有任何個人憑證**，只有伺服器網址（非機密）。
- 配對碼 8 碼、10 分鐘、只能用一次，只存雜湊；每個來源 IP 每 15 分鐘最多試 20 次（超過回 429）。
- 捷徑用配對碼向 `POST /api/v1/health/apple/shortcut/activate` 換取這支 iPhone 專屬的同步憑證，存在 iPhone 的
  「捷徑」資料夾（`VoCare/連結.json`）；後端只存憑證雜湊。解除連結後憑證立刻失效，捷徑會收到 401。
- 只有長者本人可解除連結或刪除資料；家屬需另外取得「Apple 健康資料」授權才能產生配對碼。
  家屬產生的配對碼不會替長者同意「聊天參考摘要」。

### 捷徑的最簡結構（由維護者在自己的 iPhone 做一次，再分享 iCloud 連結）
動作名稱以繁體中文 iOS 17／18 為準。

```
 1. 文字：http://192.168.50.23:5173            ← 伺服器網址（正式環境填 HTTPS 網址；不是個人資料）
 2. 如果〔捷徑輸入〕「有任何值」                 ← 從電腦的 QR Code 開啟
 3.   取得 URL 的內容：URL＝〔捷徑輸入〕，方法 POST
 4.   如果〔URL 的內容〕包含「sync_token」
 5.     儲存檔案：〔URL 的內容〕→ VoCare/連結.json（關閉「詢問儲存位置」，開啟「覆寫」）
 6.   否則：顯示通知〔URL 的內容〕→ 停止此捷徑
 7.   結束如果
 8. 結束如果
 9. 取得檔案：VoCare/連結.json（關閉「找不到檔案時顯示錯誤」）
10. 如果〔檔案〕「沒有任何值」                   ← 沒掃到 QR 時改輸入配對碼
11.   要求輸入：「請輸入電腦上顯示的配對碼」
12.   取得 URL 的內容：〔文字〕/api/v1/health/apple/shortcut/activate?code=〔提供的輸入〕，方法 POST
13.   （同第 4～7 步：成功就儲存檔案，失敗就顯示通知並停止）
14.   取得檔案：VoCare/連結.json
15. 結束如果
16. 尋找健康樣本：類型「步數」，開始日期「在過去 1 天內」（睡眠另做一組：類型「睡眠分析」、過去 2 天、type＝sleep，其他欄位相同）
17. 取得 URL 的內容：URL＝〔檔案〕的 sync_url，方法 POST，
      標頭 Authorization＝「Bearer 」＋〔檔案〕的 sync_token，
      要求本文 JSON（全部是「文字」欄位）：
        type＝steps
        values＝〔健康樣本〕的「值」
        starts＝〔健康樣本〕的「開始日期」
        ends＝〔健康樣本〕的「結束日期」
        sources＝〔健康樣本〕的「來源」
18. 如果〔URL 的內容〕包含「unauthenticated」→ 刪除檔案 VoCare/連結.json（連結已解除，下次重新配對）
19. 顯示通知：〔URL 的內容〕的 message
```

做好後：捷徑 →「分享」→「拷貝 iCloud 連結」，把連結設成後端環境變數 `APPLE_HEALTH_SHORTCUT_URL`，
配對視窗就會顯示「安裝捷徑」的 QR Code。之後每位使用者都裝同一個捷徑，不用自己建立。

### 後端負責的處理
- **欄位整串上傳**：`{"type": "steps", "values": …, "starts": …, "ends": …, "sources": …}`，每個欄位可以是陣列，
  或一行一筆的文字（捷徑把清單放進文字欄位時就是這樣）；筆數對不上會整筆拒絕，不會猜測。
  仍接受舊的 `samples` JSON 陣列與 `type|value|unit|start|end|source` 一行一筆格式。
- **日期**：ISO 8601，或 iPhone 自己的日期文字（`2026年11月29日 下午7:55`、`2026/11/29 19:55`、`Nov 29, 2026 at 7:55 PM`）；
  沒有時區時視為 `APP_TIMEZONE`（台北）。無法辨識的日期仍會拒絕。
- **清洗**：全形「｜」、零寬字元、BOM、各種換行、千分位與單位文字都會先清掉。
- **單位**：步數 count／步；心率 count/min／bpm；血壓 mmHg（kPa 會換算）；超出合理範圍拒絕。
- **去重與過濾**：同一筆樣本重送不會重複；iPhone 與 Apple Watch 的步數同一小時取較大的來源；超過 60 天或晚於現在的樣本不匯入。
- **睡眠**：一行一筆 `sleep|睡眠階段|stage|開始日期|結束日期|來源`（或欄位整串 `type=sleep`）。階段接受 Apple 健康的文字
  （核心／深層／快速動眼期／清醒／在床上／睡眠、未分類；Core／Deep／REM／Awake／In Bed／Asleep (Core) 等）、
  HealthKit 常數名稱，或數值 0 在床上、1 未分類睡眠、2 清醒、3 核心、4 深層、5 快速動眼期。
  **睡眠時數＝從開始入睡到最後醒來的總時長**（中間短暫清醒也包含在內），畫面寫成「23:10–06:40」；
  相隔超過 2 小時的睡眠視為不同段（例如傍晚小睡），取最長的一段。「昨晚」是前一天 18:00 到當天 12:00（台灣時間），跨午夜照算。
  以睡得最完整的來源（通常是 Apple Watch）為準，其他裝置只補它沒涵蓋的時間，不會重複計算；單純躺床（沒有睡眠階段）
  不算睡眠，各階段與清醒、躺床的分鐘數另外回報（`stages`）。沒有睡眠資料的晚上是「尚無紀錄」，不是 0 小時。
  iPhone 的時段字（午夜、凌晨、清晨、早上、上午、中午、下午、傍晚、晚上、深夜…）都會換成 24 小時制；
  寫成「今天／昨天 下午10:14」的日期也能解析；只有時間沒有日期（例如結束時間「下午10:14」）時，用同一筆的開始日期補上，
  比開始還早就算隔天（跨午夜）；看不懂的日期會在原因裡附上格式樣子（數字換成 9），不記錄時間本身。
- **今日生活回報**：睡眠更新原本的「睡眠」一項（完成項數與進度環跟著變），近 7 日照護趨勢的睡眠圖、睡眠卡的小長條與
  「每日照護明細」在本人沒有回報的晚上改用 Apple 健康（標示來源）；步數不屬於四項回報，
  顯示在「Apple 健康量測」與總覽的「活動」卡。

## 5. MacBook 與 iPhone 配對測試流程

iPhone 必須能連到前端與 API，健康資料必須走 HTTPS（`APP_ENV=production`／`staging` 時，後端會拒絕非 HTTPS 的同步）。

1. 本機整合版（同一個 Wi-Fi，**僅供開發連線測試**）：`./start-integration.sh --frontend-port 5173 --backend-port 8000 --agent-port 5187 --database-port 55432`。
   啟動程式預設會讓前端監聽 `0.0.0.0`，找出這台電腦的區網 IP，把 `APP_PUBLIC_URL`／`PUBLIC_FRONTEND_URL` 設成
   `http://<區網 IP>:5173` 並加入 `ALLOWED_ORIGINS`；API 留在 127.0.0.1，經由前端的 `/api/v1` 轉送，所以 iPhone 只需要連得到 5173。
   啟動時會自動 `alembic upgrade head`。只想讓本機連線時加 `--local-only`（此時無法配對 iPhone）。
2. 正式配對與健康資料同步**必須用 HTTPS**：設定 `APP_PUBLIC_URL=https://<網址>`（或 `--public-url`；名稱會加入 vite 允許的主機），
   API 另有網址時再設 `PUBLIC_API_URL`，並加入 `TRUSTED_HOSTS`、`ALLOWED_ORIGINS`。`APP_ENV=production`／`staging` 時，
   後端拒絕產生非 HTTPS 的配對網址，也拒絕非 HTTPS 的同步。
3. 配對網址若是 localhost、127.0.0.1 或 0.0.0.0，後端會拒絕產生 QR Code（HTTP 503 並說明要設定 `APP_PUBLIC_URL`），
   不會做出 iPhone 打不開的 QR Code；自動化測試（`APP_ENV=test`）除外。
4. 長者在「設定與隱私 → 家人與分享」為家屬開啟「Apple 健康資料」。
5. 家屬在 MacBook 開「健康與用藥」→「同步健康資料」→ 出現 QR Code 與 10 分鐘倒數。
   QR Code 若指向 localhost，視窗會提示 iPhone 打不開，要改 `PUBLIC_APP_URL` 後重新產生。
6. iPhone 掃描 → 登入長者帳號 → 同意 → 複製憑證與網址 → 依第 4 節建立捷徑並執行。
7. MacBook 視窗會在約 3 秒內顯示「已連結」；按「完成」→ 再按「同步健康資料」，生活回報與 Apple 健康量測會更新。
8. 長者在「設定與隱私 → 感測與資料 → Apple 健康」可解除連結或刪除資料，並依指示到 iPhone
   「設定 → 健康 → 資料取用權限與裝置 → 捷徑」關閉讀取權限。

## 6. 啟動方式

疑難排解：配對視窗顯示「VoCare 後端還沒有 Apple 健康配對服務（HTTP 404）」表示後端是更新前啟動的，
或資料庫還沒升到 `20261129_0024`；重新啟動整合版（會自動套用資料庫版本）即可。
顯示「配對網址目前是本機位址」表示 `APP_PUBLIC_URL` 是 localhost，iPhone 打不開，請照第 5 節設定。

```bash
# 後端：先套用資料庫版本 20261129_0024，再重新啟動 API
cd VoCare-integration/backend
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8000

# 前端
cd VoCare-integration/frontend
npm run dev

# Agent（要讓聊天參考 Apple 健康摘要時，重新啟動才會載入新程式）
```

## 7. 測試

- 後端：`pytest tests`（全部通過；`test_apple_health.py` 涵蓋配對成功與失敗、過期、重複使用、他人確認、上傳、
  重複去重、單位與時間格式、部分資料缺失、部分成功與失敗、未授權家屬、跨帳號、解除連結、刪除資料、換手機）。
- Agent：`pytest app/health/test_device.py`；`tests/test_vocare_integration.py` 需用非超級使用者的資料庫角色才會檢查 RLS。
- 前端：`npm test`（含 `tests/apple-health.test.mjs`）；E2E `e2e/apple-health.spec.ts` 走完整流程：
  真實 QR 配對 → iPhone 頁確認 → 捷徑格式上傳（未同意的血壓被拒）→ 家屬同步與生活回報 → 長者解除連結。

## 8. 需要實體 iPhone 才能確認的項目

- 捷徑「尋找健康樣本」在目前 iOS 上能取得的欄位（尤其「來源」與裝置名稱、睡眠階段的文字、血壓的單位字串）。
- 「分組方式：小時」是否跨 iPhone 與 Apple Watch 去重。
- 捷徑以 JSON 送出時數值是否帶千分位或單位文字（後端已容許，但需確認）。
- 第一次執行時的健康資料權限畫面、拒絕權限後捷徑回報的內容（應填入 `unavailable`）。
- 經由 HTTPS 通道（Tunnel／ngrok）時，`TRUSTED_HOSTS`、`ALLOWED_ORIGINS` 與 `PUBLIC_*` 的實際設定。
- 每日自動化在螢幕鎖定時是否會執行（iOS 對健康資料讀取有鎖定限制）。

## 9. 升級為原生 HealthKit App 的規劃

1. iOS App 以 HealthKit 取得授權（`HKHealthStore.requestAuthorization`），用 `HKAnchoredObjectQuery`
   增量讀取，`HKObserverQuery` ＋ 背景傳送自動同步；直接取得樣本 UUID（填入 `sample_id`，去重更精確）與裝置資訊。
2. 血壓改用 `HKCorrelation`（同一次量測），睡眠用 `HKCategoryValueSleepAnalysis` 的正式階段值。
3. 沿用同一組 API：App 以同樣的 QR 配對取得同步憑證（存入 Keychain），`provider` 仍為 `apple_health`。
4. Android Health Connect：新增 `provider = 'health_connect'`（資料表已以 provider 區分），沿用樣本格式與去重規則。
5. 後端在 Agent 端只需要新的 `HealthDataProvider` 實作；摘要的最小化規則與「不診斷、不改藥」原則不變。
