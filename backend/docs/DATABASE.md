# VoCare PostgreSQL 資料庫

## 技術決定

- 資料庫：PostgreSQL
- Python ORM：SQLAlchemy 2
- 驅動：Psycopg 3
- 遷移：Alembic
- 時間：資料庫存含時區時間；每日摘要依 `APP_TIMEZONE=Asia/Taipei` 換算日期
- 用藥提醒時間：使用 PostgreSQL `JSONB` 儲存 `HH:MM` 陣列

應用程式不再支援 SQLite，也不會產生 `.db` 檔案。

## 開發、共享與正式環境

| 模式 | `APP_ENV` | Runtime database | Migration database | 資料工具 |
|---|---|---|---|---|
| 本機 Docker | `development` | `compose.local.yaml` 的本機 PostgreSQL | 預設同 runtime | 可明確執行本機 Demo 工具 |
| 團隊共用 | `shared-dev` | 每位組員在未追蹤的 `backend/.env` 提供 `DATABASE_URL` | 維護者可另設 `MIGRATION_DATABASE_URL` | 禁止 seed、reset 與寫入式驗證 |
| 測試 | `test` | 只接受名稱以 `_test` 結尾的隔離 DB | 只使用隔離 migration DB | 可由測試建立及清除自己的資料 |
| 正式 | `production` | 由 production secret manager 注入 | 未另設時沿用 runtime URL | 禁止 Demo 工具 |

FastAPI runtime 永遠使用 `DATABASE_URL`。Alembic 與 release migration runner 優先使用 `MIGRATION_DATABASE_URL`，未設定時回退 `DATABASE_URL`。在 Neon 上，runtime 使用 pooled endpoint 與 `vocare_app` 低權限 role；`vocare_app` 是 PostgreSQL 帳號，不是 VoCare 登入帳號。migration URL 使用 direct/unpooled endpoint 與受控 owner role，且一般組員不可取得 `neondb_owner`。兩種 URL 都必須使用 TLS，且不得提交到 repository。

## Shared-dev onboarding

從 repository 根目錄執行：

```bash
git switch main
git fetch origin
git pull --ff-only origin main
git status
git switch -c feature/功能名稱
./setup-shared-dev.sh
./start-shared-dev.sh
```

設定時只輸入專案負責人提供的 `vocare_app` Neon pooled runtime `DATABASE_URL`。程式會拒絕本機、`_test`、非 TLS、direct endpoint、保留資料庫與 owner role，將 `APP_ENV=shared-dev`、`DEMO_MODE=false`、`PASSWORD_RESET_EXPOSE_TOKEN=false` 寫入未追蹤的 `backend/.env`，並在需要時產生不顯示於終端機的本機 JWT secret。既有 OpenAI、SMTP 與手動設定的 `MIGRATION_DATABASE_URL` 會保留；一般組員不會被自動加入 migration URL。

必須向負責人取得的 Secret 只有 runtime `DATABASE_URL`。JWT 每台電腦自行產生；OpenAI API Key 與 SMTP 憑證只有測試對應功能時才索取開發環境專用值。任何情況都不可使用或分享 production Secret。

啟動流程使用 `compose.shared-dev.yaml`，不建立本機 PostgreSQL，也不執行 Alembic、seed 或 reset。啟動前會自動執行 `verify_shared_database.py`；成功代表連線、`SELECT 1`、唯一 Alembic head 與必要資料表均正常。工具不顯示 connection string 或 driver 原始錯誤，也不修改資料。migration 必須由指定維護者另行審核與執行。

所有組員連到相同 Neon，所以一台電腦建立的 VoCare 合成帳號可由另一台登入。各電腦可使用不同 `JWT_SECRET`，但換電腦後需重新登入。shared-dev 僅放測試與合成資料；不可放真人個資或醫療資料。不得將 `DATABASE_URL`、JWT、API Key 或 `.env` 上傳 GitHub。停止本機 frontend/backend 使用 `./stop-shared-dev.sh`，不會刪除 Neon 資料。

### Shared-dev 的 Memory Moments 圖片儲存

Memory Moments 的 metadata 仍儲存在 PostgreSQL/Neon；Supabase Storage 僅作為私有的 S3-compatible image bytes storage。shared-dev 不可使用只存在單機檔案系統的 `local` backend。設定放在被 Git 忽略的 `backend/.env`，使用 `MEMORY_STORAGE_BACKEND=s3`、私有 bucket、HTTPS S3 endpoint，並在 provider 需要 path-style addressing 時設 `MEMORY_S3_FORCE_PATH_STYLE=true`。Supabase 的 endpoint、region、bucket 與 credential 都由環境提供，程式不綁定特定 vendor。

真實 `MEMORY_S3_ACCESS_KEY_ID` 與 `MEMORY_S3_SECRET_ACCESS_KEY` 只能存於 `backend/.env` 或核准的 Secret 管理機制，禁止提交 Git、貼入文件或輸出到 log。一般 shared-dev 啟動不會自動建立 bucket，也不會執行 migration、seed 或 reset；bucket 必須由維護者預先建立並保持 private。placeholder 範例見 `backend/.env.example`。

## 資料表

| 資料表 | 用途 |
|---|---|
| `seniors` | 長者基本資料 |
| `family_members` | 家屬基本資料 |
| `user_accounts` | 登入 Email、Argon2 密碼雜湊、角色及對應個人資料 |
| `auth_sessions` | Refresh Token 雜湊、到期與撤銷狀態 |
| `password_reset_tokens` | 一次性密碼重設 Token 雜湊、期限與使用狀態 |
| `senior_family_links` | 長者與家屬綁定、查看與警報權限 |
| `family_invitations` | 一次性家屬邀請碼雜湊、期限與預設授權 |
| `senior_settings` | 字體、語言、時區、裝置權限與勿擾設定 |
| `data_access_logs` | 家屬查看健康資料與摘要的稽核紀錄 |
| `medications` | 用藥計畫與提醒時間 |
| `medication_records` | 每個預定時段的服藥結果 |
| `reminders` | 回診、喝水、吃飯、休息及其他一次性提醒與狀態 |
| `life_statuses` | 飲水、飲食、睡眠與身體不適的結構化回報 |
| `check_ins` | 每日平安回報 |
| `alerts` | 藥物、平安、健康、跌倒與裝置警報 |
| `messages` | 長者與家屬留言 |

## 重要約束

- 同一位家屬與長者只能綁定一次。
- 登入 Email 不分大小寫儲存為小寫，且不可重複。
- 每個長者或家屬個人資料最多對應一個登入帳號。
- Refresh Token 只保存 SHA-256 雜湊；登出或改密碼會撤銷對應工作階段。
- 密碼重設 Token 只保存 SHA-256 雜湊；同一帳號重新申請時舊 Token 失效，成功重設後撤銷所有登入工作階段。
- 家屬邀請碼只保存 SHA-256 雜湊，單一邀請最多使用一次，且可到期或撤銷。
- `senior` 帳號只能連到 `senior_id`；`family` 帳號只能連到 `family_member_id`。
- 同一藥物的同一個 `scheduled_at` 只能回報一次。
- 服藥時段支援 `pending`、`snoozed`、`taken`、`missed`、`skipped`；漏服警報 ID 會保存在原紀錄，防止重複建立。
- 一般提醒支援 `pending`、`snoozed`、`completed`、`missed`、`cancelled`。
- `life_statuses` 依類別限制只接受對應數值，例如飲水只能填 `amount_ml`，不會同時混入睡眠時數。
- 刪除長者時，相關用藥、紀錄、回報、警報及訊息會連帶刪除。
- 刪除家屬時，已處理警報仍保留，但處理者會設為空值。
- API 狀態值同時受 Pydantic 與 PostgreSQL `CHECK` 約束保護。

## 修改資料模型的流程

先修改 `app/models.py`，再執行：

```bash
alembic revision --autogenerate -m "說明這次修改"
alembic upgrade head
alembic check
python -m unittest discover -s tests -v
```

產生的遷移檔要先檢查內容，不能未閱讀就直接套用到正式資料庫。

目前 migration 必須形成單一路徑，唯一 head 為 `20261013_0017`。以 `alembic heads` 核對，不要手動修改 `alembic_version`，也不要修改已發布的舊 migration。

## SQLite 舊資料

v0.1.0 的 `data/vocare.db` 只含本機展示資料，因此 v0.2.0 不搬移該資料，改由 `python scripts/seed_demo.py` 在 PostgreSQL 重建展示資料。未來若已有真實使用者資料，必須另外撰寫一次性遷移腳本並驗證筆數，不能直接複製 `.db` 檔。
