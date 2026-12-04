# VoCare API v1（Backend v1.0.0）

這份文件是第一版前後端串接的共同標準。基底網址：

```text
http://127.0.0.1:8000/api/v1
```

所有請求與回傳皆使用 JSON，日期使用 `YYYY-MM-DD`，時間使用 ISO 8601，例如 `2026-08-07T08:00:00+08:00`。

除了 `/health`、`/health/live`、`/health/ready`、註冊、登入、更新登入憑證、忘記密碼與重設密碼外，所有 API 都必須帶 JWT：

```http
Authorization: Bearer <access_token>
```

## API 一覽

系統健康檢查不使用 `/api/v1` 前綴：

| 功能 | 方法 | 路徑 |
|---|---|---|
| 基本狀態 | GET | `/health` |
| 存活檢查 | GET | `/health/live` |
| PostgreSQL 就緒檢查 | GET | `/health/ready` |

| 功能 | 方法 | 路徑 |
|---|---|---|
| 長者註冊 | POST | `/auth/register/senior` |
| 家屬註冊 | POST | `/auth/register/family` |
| 登入 | POST | `/auth/login` |
| 更新登入憑證 | POST | `/auth/refresh` |
| 登出 | POST | `/auth/logout` |
| 修改密碼 | POST | `/auth/change-password` |
| 忘記密碼 | POST | `/auth/forgot-password` |
| 使用 Token 重設密碼 | POST | `/auth/reset-password` |
| 目前登入者 | GET | `/auth/me` |
| 長者清單 | GET | `/seniors` |
| 長者資料 | GET | `/seniors/{senior_id}` |
| 修改長者本人資料 | PATCH | `/seniors/{senior_id}` |
| 查詢家屬 | GET | `/family-members?senior_id=1` |
| 修改家屬本人資料 | PATCH | `/family-members/{family_member_id}` |
| 綁定長者與家屬 | POST | `/family-links` |
| 修改家屬授權 | PATCH | `/family-links/{senior_id}/{family_member_id}` |
| 解除家屬綁定 | DELETE | `/family-links/{senior_id}/{family_member_id}` |
| 建立家屬邀請碼 | POST | `/seniors/{senior_id}/family-invitations` |
| 查詢家屬邀請 | GET | `/seniors/{senior_id}/family-invitations` |
| 撤銷家屬邀請 | DELETE | `/seniors/{senior_id}/family-invitations/{invitation_id}` |
| 家屬使用邀請碼 | POST | `/family-invitations/redeem` |
| 查看長者設定 | GET | `/seniors/{senior_id}/settings` |
| 修改長者設定 | PATCH | `/seniors/{senior_id}/settings` |
| 查看資料存取紀錄 | GET | `/seniors/{senior_id}/access-logs` |
| 建立用藥計畫 | POST | `/medications` |
| AI 辨識藥袋影像 | POST | `/medications/analyze-image` |
| 用藥文件草稿（實驗） | POST | `/medications/document-draft` |
| AI 陪伴對話 | POST | `/assistant/respond` |
| 查詢用藥計畫 | GET | `/seniors/{senior_id}/medications` |
| 修改／停用用藥計畫 | PATCH | `/medications/{medication_id}` |
| 產生／查詢每日服藥排程 | GET | `/seniors/{senior_id}/medication-schedule?date=2026-08-07` |
| 回報服藥 | POST | `/medication-records` |
| 稍後提醒／服藥／略過 | PATCH | `/medication-records/{record_id}` |
| 查詢服藥紀錄 | GET | `/seniors/{senior_id}/medication-records` |
| 建立行程／生活提醒 | POST | `/reminders` |
| 查詢行程／生活提醒 | GET | `/seniors/{senior_id}/reminders` |
| 更新提醒狀態 | PATCH | `/reminders/{reminder_id}` |
| 回報生活狀態 | POST | `/life-statuses` |
| 查詢生活狀態 | GET | `/seniors/{senior_id}/life-statuses` |
| 平安回報 | POST | `/check-ins` |
| 查詢平安回報 | GET | `/seniors/{senior_id}/check-ins` |
| 建立警報 | POST | `/alerts` |
| 查詢警報 | GET | `/seniors/{senior_id}/alerts?status=open` |
| 家屬處理警報 | PATCH | `/alerts/{alert_id}` |
| 傳送留言 | POST | `/messages` |
| 查看對話 | GET | `/messages?senior_id=1&family_member_id=1` |
| 留言標為已讀 | PATCH | `/messages/{message_id}/read` |
| 今日摘要 | GET | `/seniors/{senior_id}/daily-summary?date=2026-08-07` |
| 七日趨勢 | GET | `/seniors/{senior_id}/weekly-trend?end_date=2026-08-07` |

## 註冊與登入

長者註冊：`POST /auth/register/senior`

```json
{
  "name": "王志明",
  "birth_date": "1952-06-18",
  "phone": "0912-345-678",
  "preferred_language": "zh-TW",
  "email": "senior@example.com",
  "password": "至少八個字元"
}
```

家屬註冊：`POST /auth/register/family`

```json
{
  "name": "王小美",
  "relationship_label": "女兒",
  "phone": "0988-123-456",
  "email": "family@example.com",
  "password": "至少八個字元"
}
```

登入：`POST /auth/login`

```json
{
  "email": "family@example.com",
  "password": "至少八個字元"
}
```

註冊與登入成功都會回傳：

```json
{
  "access_token": "eyJ...",
  "refresh_token": "安全隨機字串",
  "token_type": "bearer",
  "expires_in": 3600,
  "refresh_expires_in": 2592000,
  "user": {
    "account_id": 2,
    "email": "family@example.com",
    "role": "family",
    "profile_id": 1,
    "is_active": true,
    "created_at": "2026-08-07T08:00:00Z"
  }
}
```

`profile_id` 是角色對應的長者 ID 或家屬 ID。前端不可把它當作授權依據；後端仍會以 Token 與資料庫綁定關係重新驗證。

Access Token 到期時，前端呼叫 `POST /auth/refresh`：

```json
{
  "refresh_token": "上次登入或刷新取得的 Refresh Token"
}
```

成功後會回傳全新的 Access Token 與 Refresh Token；舊 Refresh Token 立即失效。登出使用 `POST /auth/logout` 並帶目前 Access Token。修改密碼：

```json
{
  "current_password": "目前密碼",
  "new_password": "至少八個字元的新密碼"
}
```

修改成功會撤銷該帳號全部登入工作階段，前端必須重新登入。

### 忘記密碼與帳號復原

請求重設：`POST /auth/forgot-password`

```json
{
  "email": "senior@example.com"
}
```

無論 Email 是否存在都回傳 HTTP 202 與相同訊息，避免用此 API 探測已註冊帳號。重設 Token 有效 30 分鐘；同一帳號重新申請時，前一個尚未使用的 Token 立即失效。

開發展示環境若 `PASSWORD_RESET_EXPOSE_TOKEN=true`，回傳內容會暫時包含 `reset_token` 與 `expires_in`，方便在 Swagger 測試。正式環境必須關閉，改由受驗證的通知管道傳送 Token。

使用 Token：`POST /auth/reset-password`

```json
{
  "reset_token": "一次性安全 Token",
  "new_password": "至少八個字元的新密碼"
}
```

成功回傳 HTTP 204。Token 只能使用一次；過期、已使用或不存在都回傳 HTTP 401。重設成功後，該帳號所有 Access Token 與 Refresh Token 都會失效。

## 修改個人資料

長者本人可呼叫 `PATCH /seniors/{senior_id}` 修改 `name`、`birth_date`、`phone`、`preferred_language`。修改偏好語言時會同步更新介面語言設定。

家屬本人可呼叫 `PATCH /family-members/{family_member_id}` 修改 `name`、`relationship_label`、`phone`。兩個端點都會以 Token 核對本人身分，不能只靠更換網址中的 ID 代改其他帳號。

## 綁定長者與家屬

長者與家屬各自完成註冊後，由長者登入並傳入家屬 Token 回傳的 `profile_id`。

`POST /family-links`

```json
{
  "senior_id": 1,
  "family_member_id": 1,
  "can_view_health": true,
  "can_receive_alerts": true
}
```

修改授權：`PATCH /family-links/1/1`

```json
{
  "can_view_health": false,
  "can_receive_alerts": true
}
```

長者本人可以只傳其中一個欄位。修改會立即生效；若呼叫 `DELETE /family-links/1/1` 解除綁定，該家屬將無法再存取長者資料，既有照護紀錄仍會保留。

正式介面建議改用邀請碼，不要求使用者輸入數字 ID。長者建立邀請：

```http
POST /seniors/1/family-invitations
```

```json
{
  "can_view_health": true,
  "can_receive_alerts": true,
  "expires_in_hours": 24
}
```

回傳的 `invitation_code` 只顯示這一次；資料庫只保存雜湊。家屬登入後使用：

```http
POST /family-invitations/redeem
```

```json
{
  "invitation_code": "長者提供的邀請碼"
}
```

邀請碼只能使用一次，最長有效七天，長者也能在到期前撤銷。

## 長者設定與隱私紀錄

長者本人可讀寫 `/seniors/{senior_id}/settings`，支援 `interface_language`、`timezone`、`font_scale`、`voice_playback_enabled`、`microphone_enabled`、`camera_enabled`、`do_not_disturb_start` 與 `do_not_disturb_end`。勿擾開始與結束必須同時提供；設為 `null` 可關閉勿擾時段。

家屬每次查看用藥、服藥紀錄、生活狀態、平安回報或每日摘要，後端會留下存取紀錄。只有長者本人可以查詢：

```text
GET /seniors/1/access-logs?limit=100
```

家屬查看七日趨勢時也會留下 `weekly_trend` 存取紀錄。

## 用藥文件草稿（實驗）

`POST /api/v1/medications/document-draft` 使用與藥袋辨識相同的 `senior_id`、`image_data_url` 與健康資料權限。回傳統一草稿、文件用途建議和辨識來源，回應設為 `Cache-Control: no-store`。人工核對的暫存編輯保留在頁面，伺服器草稿、確認及預覽識別存於 PostgreSQL。API 不建立用藥、領藥資料或提醒。

從專案原始碼執行時，可設 `VOCARE_MEDICATION_DRAFT_ENABLED=1` 啟用。另以絕對路徑設定 `VOCARE_MEDICATION_DRAFT_PYTHON`（安裝既有 PaddleOCR 的 Python）、`VOCARE_MEDICATION_DRAFT_DET_MODEL` 與 `VOCARE_MEDICATION_DRAFT_REC_MODEL`（既有模型目錄）。需要保留 `backend/experiments/medication_ocr` 原始碼，且模型須預先安裝。無效圖像回傳 400，缺少權限回傳 401 或 403，停用、模型未配置或暫時無法辨識時回傳 503。辨識框座標以後端校正方向及縮放後的照片為基準。

### 用藥文件伺服器確認與 dry-run（實驗）

辨識回應新增 `review`，包含 `draft_id`、`revision`、`expires_at`，以及由 OCR 列索引對應至伺服器 UUID 的 `row_ids`。草稿綁定建立草稿的帳號與長者，有效期為 30 分鐘。兩個入口沿用既有用藥健康資料權限和文件辨識開關。

- `POST /api/v1/medications/document-draft/confirm` 接收 `senior_id`、`draft_id`、`schema_version`、`revision`、`idempotency_key` 及明確選定的 `purpose`。用藥用途提供 `medication_rows`，`pickup` 為 null。領藥用途提供 `pickup`，`medication_rows` 為空陣列。所有欄位均須明確提供，選填資訊可傳 null。用藥列含 `row_id`、`kind`（ocr、manual 或 split）、`origin_row_id` 與 `values`。拆分須引用原 OCR 列或本次快照中現存的父列。用藥值含七項用藥欄位及分開確認的 `course_start`、`course_end`、`reminder_times`。日期使用 YYYY-MM-DD，時間使用 HH:MM。確認成功回傳 `confirmation_id` 及新版 `revision`。
- `POST /api/v1/medications/document-draft/dry-run` 接收同一組識別欄位及 `confirmation_id`，版本使用確認回應中的新版號。預覽只讀取伺服器已確認的完整快照。任一列無效時整組無法發布。相同請求重試回傳同一結果。同一重試識別碼搭配不同內容，或舊版確認憑證，回傳 409。草稿已過期時回傳 410，清理後回傳 404。未過期草稿在服務重啟後仍可使用。

前端逐欄核對後先取得確認憑證，再顯示伺服器驗證的 dry-run 結果。無照片時可用 `POST /api/v1/medications/document-draft/manual` 傳入 `senior_id` 開啟空白草稿，使用與 OCR 草稿相同的授權、有效期與驗證流程。逾時重試沿用同一個請求內容及重試識別碼，dry-run 失敗時沿用已取得的確認憑證。PostgreSQL 鎖定草稿列並在同一交易重查登入狀態與用藥授權。重試紀錄以草稿、操作與重試識別碼為唯一鍵；確認版本與預覽識別也有唯一約束。回覆中的 `plan_id` 只識別預覽。確認動作記錄登入帳號提交的欄位值，無法證明實際由真人逐欄閱讀。

資料庫遷移 `20261130_0027` 建立三張表：

| 表 | 資料 |
| --- | --- |
| `medication_review_drafts` | 草稿、長者、建立帳號、結構化 OCR 候選、列對應、版本及到期時間 |
| `medication_review_confirmations` | 每個草稿版本的逐欄確認快照與穩定的預覽識別碼 |
| `medication_review_requests` | 操作與重試識別碼、內容指紋及結果版本。從確認記錄重建相同結果 |

確認重試及 dry-run 會重新驗證逐欄快照及拆分來源，並比對建立該確認時保存的請求指紋。已確認值若在儲存後出現不一致，API 回傳 409。草稿端點的成功與錯誤回應皆設 `Cache-Control: no-store`。

照片僅供 OCR 工作程序暫時處理，原始檔名、圖片位元組、OCR 原文和座標不落資料庫。辨識時回應的原文及證據僅供畫面當次核對。結構化候選和確認快照仍屬敏感資料，部署端須限制資料庫角色、啟用連線與磁碟加密，並避免將請求內容交給日誌或追蹤服務。草稿有效期為 30 分鐘。部署時每五分鐘從 `backend/` 執行 `python -m app.medication_submission`，每次最多清理 250 筆且跳過交易鎖定中的草稿。確認與重試紀錄由外鍵一併刪除。備份與備援資料的刪除週期須另依部署政策設定。

### 人工核對後正式提交

`POST /api/v1/medications/document-draft/submit` 接收 `senior_id`、`draft_id`、`schema_version`、`revision`、`confirmation_id`、`plan_id` 和 `idempotency_key`。欄位值只取自伺服器已確認快照。啟用 `VOCARE_MEDICATION_DRAFT_ENABLED` 與 `VOCARE_MEDICATION_SUBMIT_ENABLED` 後，符合條件的 dry-run 回傳 `can_submit: true`。提交開關預設停用。藥袋、藥單與空白手動草稿可提交為用藥管理。處方箋與領藥用途維持預覽。

Alembic `20261201_0029` 為 `medications` 新增規格、頻率、途徑、天數、總量、療程起訖日及來源列，新增 `medication_review_submissions` 保存每個草稿的一次正式提交與用藥 ID。資料庫限制草稿、預覽 ID、帳號與重試識別碼，以及提交與來源列的唯一性。正式提交鎖定草稿，重驗權限、有效期、版本、最新預覽與快照指紋，再在同一筆 PostgreSQL 交易寫入整批用藥及回執。寫入失敗回滾整批。同一帳號以相同請求和重試識別碼可查回已提交結果，草稿過期清除後也可重試查回。過期草稿拒絕首次寫入。

頻率與提醒時刻各自保存。空白提醒時刻可儲存用藥且無自動排程。若有提醒時刻，必須同時確認療程起日及迄日，排程只在兩端日期皆含的當地日曆範圍內運作。療程結束後會停止建立排程紀錄和通知。既有手動新增用藥入口延用原有每日排程契約。提交本身只寫用藥，服藥紀錄與提醒由既有工作程序於適用日期建立。

提交回執保存草稿識別、確認識別與來源類型，來源列不含 OCR 原文或圖片。關閉功能開關可暫停新的提交，已寫入的計畫仍受療程界線限制。若執行結構降版，會停用正式匯入的用藥計畫並移除其尚待處理排程；保留已完成服藥紀錄。

### OCR 個資遮蔽與資料最小化

`app/ocr_privacy.py` 在 OCR 結果離開辨識模組時（`analyze_document_draft`）即遮蔽個資，`document-draft` 端點與 `ReviewStore.issue` 會再各做一次（結果相同），所以草稿、歷史、處方資料與瀏覽器拿到的都是遮蔽後文字，不只是前端遮蔽。規則同時使用 PaddleOCR 的文字與座標：

- **有標籤：** 姓名、病患、身分證、出生／生日、電話／手機、地址／住址、病歷號、健保卡、醫師、藥師、領藥人、簽名等標籤（容許 OCR 常見錯字與簡體，如「姓召」「身分証」「電詁」「地扯」「病例號」「生曰」「手机」）所在整行改為「〔個資已遮蔽〕」；標籤自成一格時，同列右側最近一格或正下方一格的值也一併遮蔽。
- **無標籤：** 身分證號（含 O／0、l／1 誤讀）、手機、市話、電子郵件、六位以上數字、含縣市區路號的地址；頁首區域或單獨成列的姓名形狀文字（常見姓氏開頭的二到四字）；「林小姐」「黃先生」等稱謂。
- **傳播：** 從標籤旁取得的姓名、證號、電話、地址值，在其他行出現時改為「〔個資〕」。
- **保護藥物與領藥資料：** 藥名、規格、劑量、頻率、途徑、天數、總量及領藥欄位候選的來源行絕不整行遮蔽，且候選值讀自的文字不會被遮蔽；這些行只遮蔽證號、電話、電子郵件，以及非候選值的姓名形狀詞。健保藥品代碼（如 `AC58197100`）、劑量數字與日期不視為個資。

**長期保存內容（`20261204_0035`）：**

| 資料表 | 保存 | 不保存 |
|---|---|---|
| `medication_review_drafts`（30 分鐘） | 欄位候選值、狀態、信心度、來源行索引；`ocr_audit` | OCR 文字、座標、照片 |
| `medication_ocr_history` | 見下節；去識別化原文最多 30 天 | 座標、照片 |
| `prescription_source_rows` | 人工確認後的藥物欄位、劑量單位、來源列對應；OCR 候選值與信心度、來源行索引；`ocr-audit-v1` 稽核列（分類原因、行數、未對應行數、遮蔽計數） | OCR 文字、座標、照片 |
| `medication_review_confirmations` | 人工確認快照（隨草稿清除） | OCR 文字 |

處方詳情改回傳 `ocr_audit`，`ocr_evidence` 固定為 null。`0035` 升級時會改寫既有處方來源列與進行中的草稿，並清除舊規則去識別化的歷史原文；降版只移除稽核列，刪除的文字無法復原。從較舊備份還原的資料，讀取時同樣會先最小化，排程中的 `python -m app.medication_submission` 也會改寫仍含 OCR 文字或座標的列。備份檔本身依 `operations_backup` 的保存期限（預設 30 天、14 份）輪替，0035 之前的備份仍含原文，須依政策處理。

### OCR 辨識歷史

Alembic `20261204_0033` 新增 `medication_ocr_history`，`20261204_0034` 加上原文保存期限與取消、失敗狀態。歷史主鍵等於草稿識別，但不以外鍵連到草稿，因此草稿過期清除後仍保留。

**每種情況保存什麼：**

| 情況 | 狀態 | 保存內容 |
|---|---|---|
| 照片辨識成功（`POST /api/v1/medications/document-draft`） | `recognized` | 時間、文件類型、OCR 藥物筆數、各列藥物欄位候選（藥名、規格、劑量、頻率、途徑、天數、總量）、處方領藥欄位候選、警示代碼、OCR 行數；另存去識別化原文（見下） |
| 人工確認（`confirm`） | `confirmed` | 加上人工確認後的逐列值與領藥欄位，用來計算修正差異 |
| 正式儲存用藥或處方 | `saved` | 加上儲存結果種類與筆數 |
| 重新辨識 | `superseded` | 舊紀錄標為已取代並記錄新草稿 |
| 取消核對（`POST /api/v1/medications/document-draft/cancel`） | `cancelled` | 保留摘要、欄位候選與已確認的修正；去識別化原文立即刪除 |
| 辨識失敗（照片無法讀取、模型未配置、忙碌、辨識失敗） | `failed` | 只有時間、建立者與失敗原因代碼；沒有任何辨識內容 |
| 草稿逾期仍未儲存 | `expired`（讀取時推得） | 不變 |

手動草稿與實際領藥轉入草稿不是辨識，不寫入歷史。

**OCR 原文：** 長期歷史不保存原文。原文另存在 `raw_ocr`，寫入前先去識別化：除上節的遮蔽外，含姓名、病患、身分證、出生、電話、地址、病歷、健保卡、卡號、醫師、藥師等標籤的整行改為「〔個資已遮蔽〕」，其餘行的身分證號、電話、電子郵件與六位以上數字也會遮蔽。原文保存 `VOCARE_MEDICATION_OCR_RAW_RETENTION_DAYS` 天（預設 7，最多 30；設 0 則完全不保存原文）。到期後 API 不再回傳原文，排程中的 `python -m app.medication_submission` 也會把欄位清成 NULL；摘要、欄位候選與修正差異保留。照片、圖片位元組、檔名與文字座標一律不保存。0034 升級時會移除 0033 寫入的原文。

**取消：** `cancel` 接收 `senior_id`、`draft_id`，只限建立草稿的帳號。草稿立即視為逾期，之後的 `confirm`、`dry-run`、`submit` 回傳 410，也不能再用它重新辨識。已正式儲存或已被取代的草稿回傳 409；重複取消回傳相同結果。

**查詢：**

- `GET /api/v1/seniors/{senior_id}/medication-ocr-history`：依辨識時間新到舊列出摘要。可選 `date_from`、`date_to`（`YYYY-MM-DD`，依 `APP_TIMEZONE` 的當地日期，含兩端）、`document_type`、`status`（`recognized`、`confirmed`、`saved`、`superseded`、`cancelled`、`failed`、`expired`）、`limit`（1–100，預設 50）、`offset`。
- `GET /api/v1/seniors/{senior_id}/medication-ocr-history/{entry_id}`：回傳摘要、`original`（欄位候選）、`confirmed`、伺服器計算的 `differences`，以及保存期限內的 `raw_ocr` 與 `raw_ocr_expires_at`（逾期或未保存時為 null）。

兩個端點都要求長者健康與用藥權限，並在交易內重驗帳號、登入工作階段與家屬健康授權。只列出目前帳號建立的紀錄；其他帳號查詢單筆回傳 404。回應設 `Cache-Control: no-store`。歷史是唯讀的，不能從歷史重送草稿。歷史屬敏感健康資料，隨長者資料刪除而刪除；建立帳號刪除後不再對任何帳號列出。

### 處方箋主檔與逐批領藥

`VOCARE_PRESCRIPTION_PICKUP_ENABLED` 預設關閉，與既有正式用藥開關分開。Alembic `20261201_0030` 新增 `prescriptions`、`prescription_source_rows`、`prescription_pickup_batches`、`prescription_pickup_changes`、`prescription_pickup_transfers`。服務以登入帳號驗證長者用藥權限及建立者，並鎖定草稿或批次更新。處方與轉入只保存結構化欄位、來源識別及核對結果，不保存 OCR 文字、座標或照片（見「OCR 個資遮蔽與資料最小化」）。

1. 處方草稿使用既有 `confirm`、`dry-run` 取得 `pickup_management` 預覽。核准次數留空時無法正式建立。`can_submit_prescription` 表示可進入逐批核對。
2. `POST /api/v1/medications/document-draft/prescriptions` 接收用藥提交相同的草稿識別欄位及 `batches`。每批須明確提交 `sequence`、`window_start`、`window_end`、`planned_date`、`actual_date` 與 `status`，可選日期使用 null。主檔欄位取自伺服器快照，批次序號須涵蓋核准次數。前端確定日期前可留在草稿。
3. `GET /api/v1/seniors/{senior_id}/prescriptions` 查看清單，追加處方 ID 查看批次與 OCR 來源列。`PUT .../{prescription_id}/batches/{sequence}` 接收批次欄位、最新 `revision` 和 `idempotency_key`。批次支援 `not_collected`、`partially_collected`、`collected`、`cancelled`。已領次數只計已完成批次，部分領取保留剩餘額度，取消移除可用額度。已完成和取消批次為終態。
4. 已領批次使用 `POST .../{prescription_id}/batches/{sequence}/transfer` 提供批次版本、重試識別碼及逐列 `items`。每列提供 `source_row_id`、`disposition`、`received`（包括 `name`、`strength`、`quantity`）和 `difference_note`。替代、數量變更、缺領或新增須明確選擇原因。未領、部分領取及取消批次留在領藥流程。缺領列不出現在用藥草稿。
5. 轉入回傳原有統一用藥草稿。實領名稱、規格及總量已和領藥記錄綁定，劑量及其他用藥欄位仍須人工逐欄確認。透過既有 `confirm`、`dry-run` 和正式用藥提交完成。轉入草稿過期且尚未正式提交時，可用原請求取得同一轉入紀錄的新草稿。正式提交後同一批次不能再轉入。

領藥日期與時刻、通知、逾期提醒，以及領藥管理 UI 將沿上述主檔和批次接口另行整合。本階段的批次提交只保存人工核對結果。

## 建立用藥計畫

`POST /medications`

```json
{
  "senior_id": 1,
  "name": "血壓藥",
  "dosage": "1 顆",
  "instruction": "早餐後服用",
  "reminder_times": ["08:00", "20:00"]
}
```

## 回報服藥

後端排程會依用藥計畫的 `reminder_times` 建立當日服藥時段。前端也可以呼叫下列 API 取得指定日期的完整排程；同一日期重複呼叫不會建立重複資料。

```text
GET /seniors/1/medication-schedule?date=2026-08-07
```

剛建立的時段狀態是 `pending`。使用者選擇稍後提醒時：

`PATCH /medication-records/1`

```json
{
  "status": "snoozed",
  "snooze_minutes": 15,
  "note": "吃完早餐再提醒"
}
```

服藥或略過使用同一 API，`status` 改成 `taken` 或 `skipped`，且不可提供 `snooze_minutes`。

`POST /medication-records`

```json
{
  "medication_id": 1,
  "scheduled_at": "2026-08-07T08:00:00+08:00",
  "status": "taken",
  "taken_at": "2026-08-07T08:05:00+08:00",
  "note": "語音回報已服藥"
}
```

`status` 只能是：

- `taken`：已服用
- `missed`：未服用
- `skipped`：本次略過

同一項藥物、同一個預定時段只能回報一次，重複回報會得到 HTTP 409。

排程每隔 `REMINDER_SCAN_INTERVAL_SECONDS`（預設 60 秒）掃描一次。`pending` 或 `snoozed` 超過實際到期時間 `MEDICATION_MISSED_AFTER_MINUTES`（預設 30 分鐘）後，後端會自動改為 `missed` 並建立一則 medication warning 警報；重複掃描不會重複建警報。漏服後若補服，可改為 `taken`，對應警報會由系統自動結案。

修改或停用用藥計畫：`PATCH /medications/1`

```json
{
  "reminder_times": ["08:30", "20:30"],
  "active": false
}
```

查詢服藥紀錄：

```text
GET /seniors/1/medication-records?date=2026-08-07&limit=100
```

`date` 可省略；省略時依 `scheduled_at` 由新到舊回傳。`limit` 預設 100，最大 200。日期依 `APP_TIMEZONE`（預設 `Asia/Taipei`）換算。

## 行程與生活提醒

`POST /reminders`

```json
{
  "senior_id": 1,
  "reminder_type": "appointment",
  "title": "心臟內科回診",
  "description": "記得攜帶健保卡與藥袋",
  "scheduled_at": "2026-08-07T15:00:00+08:00",
  "missed_after_minutes": 60
}
```

`reminder_type` 可以是 `appointment`、`hydration`、`meal`、`rest`、`other`。狀態流程為：

- 新增後：`pending`
- 稍後提醒：`snoozed`
- 完成：`completed`
- 取消：`cancelled`
- 超過預定或稍後提醒時間加上 `missed_after_minutes`：後端自動改為 `missed`

更新狀態：`PATCH /reminders/1`

```json
{
  "status": "snoozed",
  "snooze_minutes": 20
}
```

查詢：

```text
GET /seniors/1/reminders?date=2026-08-07&status=pending&limit=100
```

`date`、`status` 可省略。已完成或取消的提醒不可再次變更；逾時提醒只允許補登為完成。

## 生活狀態回報

生活狀態只能由長者本人新增；家屬在具有健康資料權限時可以查詢。

`POST /life-statuses`

```json
{
  "senior_id": 1,
  "category": "hydration",
  "amount_ml": 250,
  "note": "上午飲水",
  "recorded_at": "2026-08-07T10:00:00+08:00"
}
```

每個 `category` 只能提供對應欄位：

| category | 對應欄位 | 範圍／值 |
|---|---|---|
| `hydration` | `amount_ml` | 1–5000 |
| `meal` | `meal_status` | `finished`、`partial`、`skipped` |
| `sleep` | `sleep_hours` | 0–24 |
| `discomfort` | `discomfort_level` | 0–10 |

查詢：

```text
GET /seniors/1/life-statuses?date=2026-08-07&category=hydration&limit=100
```

## 平安回報與自動警報

`POST /check-ins`

```json
{
  "senior_id": 1,
  "status": "need_help",
  "note": "我有點不舒服",
  "checked_at": "2026-08-07T14:30:00+08:00"
}
```

`status` 可以是 `safe`、`need_help` 或 `no_response`。`need_help` 會自動建立 critical 警報；`no_response` 會自動建立 warning 警報。

查詢平安回報：

```text
GET /seniors/1/check-ins?date=2026-08-07&limit=100
```

查詢權限與每日摘要相同：長者只能查看本人；家屬必須已綁定且具有健康資料權限。

## 家屬處理警報

`PATCH /alerts/1`

```json
{
  "status": "resolved",
  "family_member_id": 1
}
```

家屬必須已與該警報所屬長者綁定，否則後端會拒絕操作。

警報一旦成為 `resolved`，不可改回 `acknowledged`，避免已結案事件被錯誤倒退。

## 家屬留言

`POST /messages`

```json
{
  "senior_id": 1,
  "family_member_id": 1,
  "sender_role": "family",
  "content": "爸爸，晚一點我會打電話給你。"
}
```

留言只有收件者能呼叫 `PATCH /messages/{message_id}/read` 標為已讀；寄件者不能自行把自己送出的留言標成對方已讀。重複呼叫會維持原本的 `read_at`，不會改寫首次閱讀時間。

## 今日摘要

`GET /seniors/1/daily-summary?date=2026-08-07`

```json
{
  "senior": {
    "id": 1,
    "name": "王志明",
    "birth_date": "1952-06-18",
    "phone": "0912-345-678",
    "preferred_language": "zh-TW",
    "created_at": "2026-08-07T02:00:00+00:00"
  },
  "date": "2026-08-07",
  "medication_total": 1,
  "medication_taken": 1,
  "medication_missed": 0,
  "medication_pending": 0,
  "medication_snoozed": 0,
  "medication_skipped": 0,
  "reminder_total": 2,
  "reminder_completed": 1,
  "reminder_missed": 0,
  "reminder_pending": 1,
  "reminder_snoozed": 0,
  "hydration_total_ml": 600,
  "meals_finished": 2,
  "meals_partial": 1,
  "meals_skipped": 0,
  "sleep_hours": 7.5,
  "discomfort_max_level": 2,
  "latest_check_in": null,
  "open_alerts": 1,
  "critical_alerts": 0,
  "unread_family_messages": 1
}
```

## 七日趨勢

`GET /seniors/1/weekly-trend?end_date=2026-08-07`

回傳 `2026-08-01` 至 `2026-08-07` 共七個連續日期，即使某天沒有回報也會保留該日並以 0 或 `null` 表示。每一天包含：

- 服藥總數、已服、漏服、略過與完成率
- 生活提醒總數、完成、逾時與完成率
- 飲水量、飲食狀況、睡眠時數與最高不適程度
- 最新平安回報狀態
- 當天建立的警報與 critical 警報數

最外層另提供七日整體服藥完成率、提醒完成率、每日平均飲水量、有回報日期的平均睡眠、平安回報天數及警報總數。完成率只計入已形成結果的紀錄：服藥為 `taken／missed／skipped`，提醒為 `completed／missed`；尚未到期的 `pending／snoozed` 不會拉低完成率。

## 錯誤格式

```json
{
  "detail": "找不到指定的長者資料",
  "error": {
    "code": "not_found",
    "message": "找不到指定的長者資料"
  },
  "request_id": "45b44e94-fb66-44ca-b64e-4665626b5787"
}
```

欄位驗證失敗時，`error.details` 會提供欄位位置、訊息與類型，但不回傳密碼、Token 或資料庫例外。每個回應也會帶 `X-Request-ID` header；前端可自行傳入 8～64 字元的英數、`.`、`_`、`-` 追蹤 ID，否則後端會產生 UUID。

- `404`：資料不存在
- `401`：未登入、Token 無效或已過期
- `403`：已登入但沒有本人、綁定或資料授權
- `409`：資料重複、未綁定或狀態衝突
- `413`：請求內容超過 `MAX_REQUEST_BODY_BYTES`
- `422`：欄位缺少或格式錯誤
- `500`：未預期錯誤；回應不暴露內部例外內容
- `503`：PostgreSQL 尚未就緒

## 尚未加入 v1 的項目

- AI 模型與語音服務
- 手機推播、簡訊與電話通知
- WebSocket 即時更新
- 影音等其他檔案上傳

以上功能需在核心流程穩定後逐步加入，避免前端在 API 尚未固定前反覆修改。

## 回憶時光（Memory Moments）

相簿 metadata 儲存在 PostgreSQL；圖片本體位於私有 local 或 S3-compatible object storage，不會存成 BYTEA、Base64，也不會回傳 bucket 或檔案系統路徑。

- `GET /seniors/{senior_id}/memory-moments?limit=50`：本人或已連結家人列出已完成圖片的回憶，依回憶日期由新到舊排序。
- `POST /seniors/{senior_id}/memory-moments`：建立 `pending` metadata。Storage disabled 時回 `503`。
- `PUT /memory-moments/{id}/image`：以 raw request body 上傳 JPEG、PNG 或 WEBP；必須設定相符的 `Content-Type`，輸入上限預設 15 MiB。伺服器會驗證內容、修正 EXIF orientation、縮至最長邊 2560、移除 EXIF/GPS 後才存放。
- `GET /memory-moments/{id}/image`：需 Bearer 認證，回應含 `Cache-Control: private`。
- `PATCH /memory-moments/{id}`：修改標題、描述或日期。
- `DELETE /memory-moments/{id}`：刪除 metadata，並 best-effort 清理 object。

長者只能存取自己的相簿，並可管理其中所有回憶。已連結家人可瀏覽與建立，但只能修改、刪除或上傳自己建立的回憶；這是獨立相簿政策，不借用 health、schedule 或 messages 權限。

### 個人化家屬回覆預覽（測試）

`POST /api/v1/messages/reply-preview` 接收 `senior_id`、`family_member_id`、`message_id`。指定訊息必須是該對話中一則已驗證提交的長者訊息，或系統的固定求助範本。只有該對話的家屬可以發起預覽。雙方先各自透過 `PATCH /api/v1/messages/data-consent?senior_id=…&family_member_id=…` 設定 `history_retrieval`、`personalization_analysis` 和 `reply_preview`。預覽同意涵蓋將該對話的精簡上下文送往設定的模型服務。可隨時撤回。模型處理期間撤回會阻止預覽回傳，已送出的上游請求仍可能處理完成。

回傳 `intent`、`suggested_messages`、`confidence`、`requires_human_confirmation`、`should_end_conversation`、`risk_level` 、`profile_version` 與 `source`。信心分數用於原型檢視，尚未校準。回應使用 `Cache-Control: no-store`，預覽不寫入留言或自動送出。需要本人確認、高風險和緊急情境可直接回傳固定安全指引。其他情境使用近期對話、合格 Profile 與相關歷史人工範例生成自然草稿，先經本機檢查再交由獨立模型呼叫驗證。每次上游呼叫前與回傳前皆重新檢查授權。通過的草稿標為 `ai_generated`。攔截、模型錯誤或缺少金鑰時回傳固定片語，標為 `template`。

開關 `VOCARE_REPLY_PREVIEW_ENABLED` 預設關閉。開啟後沿用 `OPENAI_BASE_URL` 及 `OPENAI_API_KEY` 的 Responses 服務，`VOCARE_REPLY_PREVIEW_MODEL` 可覆寫 `OPENAI_CHAT_MODEL`。請求設定 `store: false`。上下文參數如下。

| 環境變數 | 預設 | 可用範圍 |
| --- | --- | --- |
| `VOCARE_REPLY_PREVIEW_RECENT` | 20 | 0–50 筆最近人工提交 |
| `VOCARE_REPLY_PREVIEW_EXAMPLES` | 5 | 0–5 組相關人工對話 |
| `VOCARE_REPLY_PREVIEW_SEARCH` | 250 | 0–500 筆較早紀錄的候選搜尋範圍 |

歷史搜尋只使用所選訊息之前的同對話紀錄。低信心及未知來源的風格 Profile 不用於模仿。需要本人回答的問題保留待確認。

從 `backend/` 執行 `python -m experiments.persona_adaptation.phase41_benchmark --output /tmp/vocare-phase41-run` 可用 32 個虛構情境重跑固定片語、一般 LLM、個人化 LLM 對照。輸出包括各組回覆、生成與安全檢查的原始模型回應、提示詞、Token、耗時與盲評表。LLM 組需要現有 Responses API 金鑰。盲評以 1 至 5 分分別評估語氣相似度、自然度、上下文相關性與話題延續，另標記虛構事實和不安全內容。完成後用 `--score-review <評分檔> --review-key <對照表>` 彙總。

### 第十輪 D3 代理持久化驗證

`PersonaAgentStore` 預設停用。第十輪使用隔離的合成資料驗證持久化服務，正式入口見第十一輪。語言與行為資料沿用 `conversation_profiles`。第十輪的 Alembic 修訂 `20261201_0028` 新增以下儲存結構。

| 資料表 | 用途 |
| --- | --- |
| `persona_agent_states` | 配對狀態、Interaction Profile、Profile 版本與計算時間 |
| `persona_agent_decisions` | 來源長者留言與四小時到期時間、D3 模型與策略紀錄、草稿版本與核准摘要 |
| `persona_agent_segments` | 有序分段任務、穩定冪等鍵、領取租約、供應商憑證及時間 |
| `persona_agent_feedback` | 每個已完整送達決策最多一筆明確回饋及提交者 |

所有請求先驗證家屬帳號，再鎖定既有長者與家屬配對列，並重查雙方授權。四小時任務以來源留言去重。核准在一筆交易寫入全部分段。領取時重驗授權、Profile 版本、真人後續留言和核准內容。外部送達應在交易外，使用分段 ID 作為固定冪等鍵。領取租約逾期可重取同一鍵。確認憑證是另一筆交易，重複憑證有唯一約束。撤回授權會清除衍生代理資料，既有留言保留。D3 的明確回饋只記錄，沒有線上學習狀態。

已領取的分段可能在真人接管或撤回前已進入外部服務。接管阻止新的領取，已在途的憑證可在仍有授權時歸因，撤回後則需在供應商端另行對帳。正式接入需在外部呼叫前再次檢查授權、租約與接管狀態，並驗證供應商冪等與對帳能力，避免將資料庫交易視為外部恰好一次送達保證。

### 個人化聊天代理（第十一輪）

`GET /api/v1/messages/persona-agent/{senior_id}/{family_member_id}` 查詢狀態，家屬可查看待核准草稿。相同路徑的 POST 支援 `enable`、`disable`、`approve`、`reject`、`takeover`、`stop`、`allow` 及 `feedback`。長者可查詢、停止並透過原留言資料使用設定撤回授權。長者主動停止後，僅長者能用 `allow` 開放家屬重新啟用。核准需帶決策 ID、修訂版本及摘要，可另外提交人工修改的分段。

功能預設關閉。完成測試庫遷移後，以 `VOCARE_PERSONA_AGENT_ENABLED=1` 明確啟用。正式生成需要現有 Responses 設定，正式首次觸發門檻固定四小時。代理只處理尚待回覆的對話，且留言須由家屬核准才送達。VoCare 留言與分段回執在同一筆 PostgreSQL 交易內寫入，既有輪詢會收到 `source=ai_generated`。

Demo 只允許在 `APP_ENV=development`、`DEMO_MODE=1`、`VOCARE_PERSONA_AGENT_DEMO_SECONDS` 大於零，且配對兩端皆為既有 Demo 帳號時運行。請使用隔離開發資料庫。兩端各自在留言資料使用設定授權，家屬啟用代理後由 Demo 長者傳送虛構留言，等待工作程序產生標示「Demo 模擬」的回覆，家屬核准後長者端可見「AI 代理」訊息。任何正式環境皆維持四小時門檻及真實模型要求。

在隔離開發庫執行 `alembic upgrade head` 後，從 `backend/` 以 `uvicorn app.main:app` 啟動。工作程序隨 API 啟動，每五秒檢查一次。展開多輪時，首次核准後的送達會開啟可續聊區間，後續回覆繼續受原聊天截止時間、十五分鐘閒置上限、核准及傳送間隔限制。若有緊急狀況，可直接使用既有求助按鈕，該流程即時建立求助紀錄並嘗試傳送通知。一般留言的安全分流會暫停代理並保留給家屬處理。

### 第十二輪 D3 查核

| 元件 | 正式工作程序 |
| --- | --- |
| Language Profile | 使用既有全歷史語言統計，依樣本信心提供模型上下文。M4 的動態權重仍屬離線實驗。 |
| Behavior Profile | 使用既有回覆時間、活躍時段、聊天持續時間與鍵盤輸入統計。可信樣本達門檻才採用鍵盤速度中位數，否則採每分鐘 120 字。M2 時間衰減仍屬離線實驗。 |
| Interaction Profile | 以規則標註對話情境及回覆策略，S2 採最近 24 個合格回合，情境至少 2 筆。 |
| 歷史檢索 | 提供 20 則近期對話及最多 5 組合格情境範例。已核准的代理留言可出現在近期上下文，僅真人回合進入策略樣本。 |
| 等待與續聊 | 首次固定四小時。行為資料影響單次聊天上限和生成後的等待時間。續聊維持原聊天截止時間。 |
| 自動更新 | 已啟用或正在由真人接管的代理配對，由工作程序依真人留言 ID 推進 Profile。停止代理或撤回授權會停止相關工作。 |

登入者送留言後，後端驗證配對並標記來源。工作程序在配對列鎖內重驗雙方授權，發現新增真人留言時，更新三種 Profile 和同一配對的進度。語言與行為統計沿用完整歷史重算的方式，排除模板、AI 輔助、自動生成及來源不明的樣本。等待中的決策會同步新版 Profile 的時間與版本並保留原到期點。生成中、待核准或已核准的草稿會等租約結束或決策完成再刷新。若真人先回覆，取消代理草稿後即重新分析。撤回代理授權時，沿用原配對資料清除機制。

工作程序只處理尚待回覆的留言，先做安全分流，再以 S2、語言與行為資料及合格歷史範例生成草稿。通過生成後檢查，才開放家屬核准。送達時再次確認來源留言、授權、真人接管、租約及核准摘要。VoCare 留言與回執同時提交，之後才開放記錄明確回饋。

部署開啟 `VOCARE_PERSONA_AGENT_ENABLED` 時，若已登入長者的自由文字符合明確即時求助規則，留言交易會立即暫停該配對的待送任務，並使用既有 `check_ins`、`alerts` 建立緊急警報。五分鐘內同一長者的相同求助類別共用一次警報，警報不複製留言原文。依既有警報權限顯示紀錄。這項規則不依賴個人化授權、LLM 或四小時排程，也不包含簡訊、推播或自動撥號。

**個人化週期候選。** 第五輪 `SessionScheduler.due` 可按獨立聊天頻率、回覆間隔與偏好時段挑選 5 分鐘至 4 小時範圍內的起始時間。建議用同一批待回覆情境影子重播，觀察觸發時間、真人先回覆比例、誤觸發及低資料量回退。任何後續選用需將設定明確綁定配對，維持四小時預設，且新進留言不重設起算時間。

**低風險自動代理的啟用條件。** 須先用真實模型完成 D0–D3 比較與獨立安全驗收，涵蓋虛構個人事實、未經確認的承諾、緊急求助及真人接管。正式開放前須增加雙方對「自動發送」的獨立可撤回授權、配對級停用開關、低風險情境與頻率限制，以及可稽核的發送憑證。遇到安全檢查不確定、資格改變、模型錯誤或逾時即轉真人核准。所有安全決策維持獨立於策略評分。

### 第十三輪自適應 Profile

正式代理啟用時，`VOCARE_PERSONA_AGENT_ADAPTIVE_PROFILES` 預設為 `true`，選用 Profile v2。設為 `false` 並重啟服務後，下一次可更新時依同一批真人訊息重建 v1 全歷史統計。切換不需要資料庫遷移，生成中、待核准及已核准的決策保留原 Profile 快照。

| 作用 | 採用方式 |
| --- | --- |
| 家屬語言 | 沿用封存版 `m4-round4-dynamic-v2`。語言近期權重上限 0.60，至少 8 筆有效訊息及 5 個獨立時段，持續性門檻 4。每個時段在權重計算中有上限，低頻聊天依時段與有效訊息數處理。部署端依現有三類對話情境提供適用詞彙，候選詞至少跨兩個時段。口頭禪是可選偏好。 |
| 明確回覆間隔 | `m2-half-life-7d` 僅納入明確引用同一對話的真人留言。至少 5 筆明確回覆和 3 個有效加權樣本才採用衰減後分位數。 |
| 其他行為特徵 | 家屬訊息長度、合格鍵盤速度及獨立聊天時段間隔採 M4，第四輪封存比較各為 6/6 適應命中。未達標的活躍時段、估計回覆間隔，以及未獨立通過驗收的聊天持續時間採既有統計。長者 Profile 維持既有統計。 |

後端在同一筆配對交易內重新驗證雙方授權、去重新真人留言、保存 v1 統計與 v2 權重、樣本數和可信度，以及更新 S2 摘要。同一訊息 ID、模式及 Profile 快照可在重啟後辨認。樣本不足或估計器異常時使用全歷史資料。M4 可保留長時間未互動前已有足夠證據的詞彙，並降低近期更新可信度。

工作程序把 v2 語言偏好和適用詞彙投影到同一個 D3 生成介面，S2 和情境歷史檢索維持原策略。排程使用支援的鍵盤速度及聊天時段間隔。具備可信 M2 中位數時，回覆計畫等待取既有閱讀、思考與打字估計，和最高 120 秒的個人節奏下限兩者中較長者。生成耗時自計畫扣除。首次四小時門檻、人工核准、撤權及接管仍沿用既有流程。

隔離 PostgreSQL 虛構測試中，舊口頭禪權重從 1.00 經單一短暫異常時段後為 0.99，異常詞未進入生成候選。再新增 8 個使用新口頭禪的時段後，新舊權重為 0.60 和 0.384。另一組直接比較舊新版的資料中，明確回覆間隔中位數從全歷史 20 秒變為 M2 的 180 秒，D3 計畫等待從 30 秒變為 120 秒，S2 策略一致。這些數字用於驗證接線和行為，真實生成品質另行驗證。

### 第十五輪代理意圖分流

一次一般的家屬私人近況關心可走安全轉題。模型只收到中性的意圖摘要，不需要原始私事問題或可能被誤當近況的歷史範例。草稿只能承接關心並接續安全或中性話題，須通過生成後審查與家屬核准。

返家、邀約、購買、金錢、就醫安排、重要決定及承諾優先交由家屬。待回覆留言內重複詢問，或代理轉題後 30 分鐘內再追問，也會停止待辦。無法產生或驗證安全轉題時，工作程序同樣交由家屬處理。既有代理狀態 API 會回傳 `human_required`，聊天頁面沿用輪詢顯示待本人處理。家屬送出真人回覆後清除提示，代理維持真人接管。緊急警報、長者停止與授權撤回維持原流程。

首次四小時等待及回覆延遲公式沿用現行設定。此分流套用於 D3 代理，既有獨立回覆預覽和歷史評估保留原基準。
