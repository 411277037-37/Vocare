# 第十一階段 A：位置與裝置資料基礎

只提供後端資料保存與查詢，沒有定位、地址反查、地圖、Android、SSE、WebSocket 或外部服務呼叫，也不產生展示資料。

## 資料表

`location_records`：`id`、`senior_id`、`latitude`、`longitude`、`accuracy_m`、`captured_at`、`received_at`、`source`、`client_event_id`。

`device_status_records`：`id`、`senior_id`、`battery_percent`、`is_charging`、`network_type`、`app_version`、`captured_at`、`received_at`、`client_event_id`。

兩表皆以 `senior_id` 外鍵連到既有長者；`received_at` 由 PostgreSQL 產生。兩個時間欄位均為帶時區時間。每表各有 `(senior_id, client_event_id)` 唯一限制及 `(senior_id, captured_at, id)` 查詢索引。刪除長者時依既有資料模型慣例 cascade；本階段未新增任何刪除 API。

## 輸入規則

- 經緯度必須是有限數字，範圍分別為 `[-90, 90]`、`[-180, 180]`；拒絕字串、布林、NaN、Infinity。
- `accuracy_m` 必須為有限正數且不超過 10,000 公尺。這是儲存驗證，不代表伺服器已證實定位準確性。
- `source` 限 `gps`、`network`、`manual`、`unknown`，僅是客戶端回報來源標記。
- `battery_percent` 為 0–100 的嚴格整數，布林、小數、`50.0` 與字串均拒絕；`is_charging` 必須是布林。
- `network_type` 限 `wifi`、`cellular`、`offline`、`unknown`。
- `app_version` 長度 1–64，首字元為英數，之後可含英數及 `.`、`+`、`_`、`-`。
- `captured_at` 要求明確時區，拒絕 naive 時間及數字 epoch；容許最多五分鐘未來時鐘誤差，超過即拒絕。可接受較舊的離線補送資料。
- `client_event_id` 是 UUID，解析後使用資料庫 UUID 型別，避免文字大小寫造成不同事件。
- 請求 body 不含 `senior_id`、操作者或 `received_at`；任何額外欄位回傳 422。

## API 與授權

所有路徑皆使用現有 Bearer Token／Session 驗證：

| 方法與路徑 | 授權／結果 |
| --- | --- |
| `POST /api/v1/seniors/{senior_id}/locations` | 僅長者本人；201 回傳位置紀錄 |
| `POST /api/v1/seniors/{senior_id}/device-status` | 僅長者本人；201 回傳裝置紀錄 |
| `GET /api/v1/seniors/{senior_id}/locations?limit=20` | 本人或已綁定且 `can_view_location` 的家屬；200 陣列 |
| `GET /api/v1/seniors/{senior_id}/device-status/latest` | 本人或已綁定且 `can_view_device` 的家屬；200 紀錄，無資料時為 `null` |

沿用 `get_current_user`、既有 owner-only guard、`authorize_senior_access` 與 `SeniorFamilyLink`，沒有第二套授權。家屬即使有查詢授權也不能提交。未登入回傳 401；假冒其他長者、未綁定或缺少該類別授權回傳 403。每次查詢重讀授權，撤權後下一次查詢立即拒絕。

歷史位置 `limit` 預設 20、最少 1、最多 100，超出回傳 422。依 `captured_at DESC, id DESC` 排序；最新裝置狀態使用相同順序，因此較晚收到的舊回報不會蓋過新狀態。

## 冪等與稽核

使用 PostgreSQL `INSERT ... ON CONFLICT DO NOTHING` 與資料庫唯一限制處理併發重送。同長者、同類型、同事件 UUID 及相同內容回傳原紀錄，包含原 `id`／`received_at`；重送仍回傳 201。同事件 UUID 若內容不同回傳 409，不更新或覆寫原紀錄。不同長者或不同資料表的 UUID 空間獨立。

家屬的 allowed／denied 查詢沿用既有 `DataAccessLog`、`location`／`device` 資源類型及五分鐘去重與 advisory lock。稽核不記錄完整經緯度、事件 payload、Token、密碼或 Secret；`before_value`、`after_value`、`resource_identifier` 保持空值。本人查閱沿用既有不新增 allowed 家屬查閱紀錄的慣例。

## Migration 與本次驗證

新 revision `20260916_0012`，直接接續 `20260913_0011`，無舊 migration 修改或分支。資料表數由 21 增為 23。只在新建隔離 PostgreSQL 17 測試資料庫執行 upgrade、downgrade 一版、再 upgrade；驗證舊資料表／長者資料保留、唯一限制與範圍限制確實生效，以及兩個查詢索引。

既有 head／資料表數量測試與備份 manifest revision 斷言同步更新。既有帳號 migration 測試固定驗證 `20260913_0011`，讓原本針對帳號欄位的 downgrade 仍回退帳號那一版；新 migration 的往返由獨立測試覆蓋。

實際結果：

- 55 項針對性測試通過：51 項新 schema／API 測試、1 項新 migration 往返、3 項受 head 變動影響的既有測試（runtime、帳號 migration、隔離備份還原）。
- 既有權限／稽核回歸 11 項及 11 子測試通過；使用 `-k 'permission or audit or access_log or unlinked or invitation'`，刻意排除 45 項不相關測試。
- 最後另補驗家屬可取得實際紀錄、撤權及稽核的單一案例，1 passed；未修改已通過的應用程式碼。初次補測在 PostgreSQL 初始化暫時重啟時停止、尚未執行測試；改以 TCP readiness 等待後成功，沒有修改應用程式或放寬測試。
- Python compileall 通過；Alembic 唯一 head 為 `20260916_0012`。
- 只有既有 Starlette／AnyIO deprecation warning；未調降安全檢查。
- `git diff --check` 通過。Git 分支 `feature/location-device-telemetry`，HEAD `2394af576e59e2dcfa91ed225af386bb7a16ea35`；7 個修改、4 個新增、0 個刪除，全部位於 backend，尚未提交。

測試沿用既有 API／帳號 fixture；SMTP 在測試中攔截，不連外。原始碼複製到不含 `.env` 的暫存目錄，設定只使用測試假值；PostgreSQL 容器用隨機名稱、loopback 隨機 port、tmpfs，測試結束只移除本次容器及其資料。既有 VoCare 資料庫未被連接或遷移。

依本階段範圍，未執行完整後端／完整專案回歸，也未執行前端測試、TypeScript、ESLint、E2E、Production build 或 Sites 掃描。這些保留至第十一階段完整交付時驗證。

## 第十一階段 B2：本機遙測模擬器

`scripts/simulate_telemetry.py` 是一次性開發 CLI，使用 Python 標準函式庫，不讀取 `.env`、不啟動背景定位、不保存本機位置歷史。只允許 `localhost`、`127.0.0.1`、IPv6 `::1`（含等價完整表示），不可用於 production；沒有繞過參數。URL 必須是 http/https origin，不可包含帳密、路徑、query 或 fragment。`localhost` 固定連到 127.0.0.1，不經 DNS、環境代理或 HTTP redirect。HTTPS 保留憑證驗證。

前提：依既有 local stack 流程啟動本機 PostgreSQL／backend，完成既有 migration，確認 backend 在 loopback 可用。使用專用本機測試長者帳號；需要 Email 驗證時使用既有本機 Mailpit 流程。本工具不啟動 stack、不執行 migration、不重設或清除任何資料。請勿將本機 port 轉送到 production；loopback 限制無法識別本機服務後方的遠端隧道。

以下 `(0, 0)` 僅是公開的合成測試座標，沒有預設或硬編碼帳號。所有遙測欄位都必須由操作者提供，來源標記為 `manual`，擷取時間為執行當下 UTC。CLI 將文字參數解析為數值後，依後端範圍及嚴格型別驗證；電量文字 `50` 轉為整數，但 `50.0`、布林或其他字串拒絕。

只檢查內容，不登入、不呼叫 HTTP：

```sh
python3 scripts/simulate_telemetry.py --dry-run \
  --latitude 0 --longitude 0 --accuracy-m 10 \
  --battery-percent 50 --is-charging false --network-type wifi --app-version 0.1-test
```

實際送出兩類紀錄（會互動詢問 Email，密碼只能由 getpass 輸入）：

```sh
python3 scripts/simulate_telemetry.py \
  --latitude 0 --longitude 0 --accuracy-m 10 \
  --battery-percent 50 --is-charging false --network-type wifi --app-version 0.1-test
```

可選 `--email` 指定測試 Email；不能指定密碼、Token 或 senior_id。預設 API 是 `http://127.0.0.1:8000`，可使用 `--api http://localhost:8000` 選擇本機 origin。登入後必須通過 `/auth/me` 的 senior 身分檢查，提交路徑的 ID 僅來自該身分。

同次執行內以完全相同的 UUID、時間與內容重送，檢查回傳相同 record id：

```sh
python3 scripts/simulate_telemetry.py --repeat-idempotency-check \
  --latitude 0 --longitude 0 --accuracy-m 10 \
  --battery-percent 50 --is-charging false --network-type wifi --app-version 0.1-test
```

每次新執行都產生新的兩個事件 UUID；不要以重新執行當作冪等重送。正常輸出只包含兩個 record id 與冪等檢查結果。dry-run 標示「未送出」，只顯示準備送出的 payload，不顯示 Email 或憑證。密碼／Access Token 僅留在記憶體；Refresh Cookie 不保存、不使用。錯誤不回印 HTTP body、headers 或例外內容，連線 timeout 為 10 秒。401、403、409、422、redirect、非 JSON、逾時及冪等不一致都以非零狀態結束；沒有自動重試。兩次 POST 並非交易：若第二筆失敗或回應遺失，先前寫入可能已成功，應先查核，不要盲目重新執行。

針對性測試（mock transport，不使用真實服務或資料庫）：

```sh
python3 -m unittest discover -s scripts/tests -p test_simulate_telemetry.py -v
```

B2 實際驗證：模擬器測試集合 13 項全部通過（含 URL、型別／範圍及錯誤狀態子案例），無跳過；`git diff --check` 通過。未連接真實服務，未執行 A／B1、完整後端／前端、E2E 或 production build；實際本機 stack 手動送出留待整合驗收。
