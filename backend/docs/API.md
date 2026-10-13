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
