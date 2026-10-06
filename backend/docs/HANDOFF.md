# VoCare Backend v1.0.0 組員交接

這份文件讓前端組員快速確認要拿什麼、如何啟動，以及串接時不能自行假設的規則。

## 交付基準

- API 版本：`v1`
- 後端版本：`1.0.0`
- 本機 API 基底：`http://127.0.0.1:8000/api/v1`
- 開發文件：`http://127.0.0.1:8000/docs`
- 資料庫：PostgreSQL；不支援 SQLite
- API 契約：66 條 OpenAPI 路徑、77 項操作
- 資料庫：24 張業務資料表，Alembic head `20261004_0016`

前端應以 `docs/API.md` 的方法、路徑、欄位與狀態為準，不要從畫面文字反推 API。

## 最短啟動流程

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
docker compose up -d postgres
alembic upgrade head
python scripts/seed_demo.py
uvicorn app.main:app --reload --port 8000
```

Windows 請改用 README 中的 PowerShell 指令。展示帳號與密碼也列在 README。

## 選用 shared-dev database

預設流程仍使用本機 Docker DB。需要共用 Neon development DB 時，向專案負責人取得 shared-dev 專用憑證，在被 Git 忽略的 `backend/.env` 設定 `APP_ENV=shared-dev` 與 pooled `DATABASE_URL`；不得共用 production role 或 URL。獲授權的 migration 維護者可另設 direct/unpooled `MIGRATION_DATABASE_URL`，其他成員不需要 owner credentials。

```bash
cd backend
python scripts/verify_shared_database.py
```

這個命令只有唯讀連線與 schema/health 檢查。shared-dev 不可執行 seed、reset、Demo setup 或 `verify_local_stack.py`。所有測試必須使用名稱以 `_test` 結尾的隔離資料庫；connection string、JWT、OpenAI key 等 Secret 不得提交或貼入問題回報。

## 前端必須處理

1. 登入後安全保存 `access_token` 與 `refresh_token`。
2. 受保護請求加入 `Authorization: Bearer <access_token>`。
3. Access Token 過期時呼叫 `/auth/refresh`，並同時替換兩個 Token；舊 Refresh Token 已失效。
4. 登出、改密碼或重設密碼後清除本機 Token。
5. 依 HTTP 狀態與 `error.code` 顯示錯誤；回報問題時附上 `X-Request-ID`。
6. 家屬功能必須依後端回傳的綁定與權限結果顯示，不能只靠前端隱藏按鈕。
7. 日期使用 `YYYY-MM-DD`，時間使用含時區的 ISO 8601。

## 串接順序建議

1. 註冊、登入、`/auth/me`、更新登入憑證與登出。
2. 長者／家屬個人資料與家屬邀請碼綁定。
3. 用藥計畫、每日服藥排程與服藥狀態。
4. 生活提醒、生活狀態、平安回報與警報。
5. 留言、每日摘要、七日趨勢、設定與存取紀錄。

## 正式版驗收

不需要資料庫的靜態驗收：

```bash
python scripts/verify_release.py
```

完整測試需要名稱以 `_test` 結尾的 PostgreSQL 測試資料庫：

```bash
python -m unittest discover -s tests -v
```

正式部署、TLS、環境變數、健康檢查、備份與還原演練請依 `docs/DEPLOYMENT.md`。

## 本版不包含

- 前端原始碼或前端部署
- AI 對話模型
- 語音辨識與語音合成
- 相機或影像辨識
- 手機推播與 WebSocket
- 回憶、RAG 或 Contextual Bandit

這些是後續擴充，不影響目前前端依 v1 API 串接核心照護功能。
