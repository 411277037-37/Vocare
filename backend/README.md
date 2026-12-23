# VoCare Backend v1.0.0

VoCare 長者智慧陪伴照護系統後端。使用 FastAPI、PostgreSQL、SQLAlchemy 2，並已加入長者／家屬帳號、Argon2 密碼雜湊、JWT 登入與角色權限。

## 已完成功能

- 長者與家屬註冊、登入、查詢目前帳號
- 密碼只儲存 Argon2 雜湊，不儲存明文
- 60 分鐘 JWT Access Token 與 30 天 Refresh Token，可由環境變數調整
- Refresh Token 輪替、登出立即失效、改密碼後撤銷所有工作階段
- 忘記密碼使用一次性限時 Token；重設成功後撤銷全部舊工作階段
- 長者與家屬可修改自己的基本個人資料，不能代改其他帳號
- 長者只能操作自己的資料
- 家屬只能存取已綁定且獲授權的長者資料
- 阻擋冒用其他長者／家屬 ID 的越權操作
- 用藥計畫、服藥回報與每日平安回報
- 藥袋影像透過 OpenAI Responses API 與結構化輸出擷取用藥資料，必須經人工確認後才建立計畫
- 修改／停用用藥計畫，依日期查詢服藥與平安回報紀錄
- `need_help`／`no_response` 自動建立警報
- 長者可修改家屬授權或解除綁定，權限變更立即生效
- 長者可產生一次性家屬邀請碼，家屬不再需要手動輸入數字 ID
- 長者介面語言、時區、字體、語音、相機、麥克風與勿擾時間設定
- 保存家屬查看健康資料與每日摘要的存取紀錄
- 家屬處理警報、留言已讀與每日摘要
- 已結案警報不可退回未結案狀態
- 依用藥計畫自動建立每日服藥時段，支援稍後提醒、略過與完成
- 背景排程自動判定漏服，只建立一次警報；補服後自動結案
- 回診、喝水、吃飯、休息及其他生活提醒與狀態流程
- 飲水、飲食、睡眠與身體不適的結構化生活回報
- 每日摘要納入服藥狀態、生活提醒、飲水、飲食、睡眠與不適程度
- 七日趨勢摘要提供每日服藥完成率、提醒、生活狀態、平安與警報統計
- 統一錯誤格式、錯誤代碼與每次請求的 `X-Request-ID`
- JSON 結構化請求日誌、可信任主機限制、請求大小限制與安全標頭
- 請求大小同時依實際接收位元組判定，無法用省略或偽造 `Content-Length` 繞過
- `/health/live` 存活檢查與 `/health/ready` PostgreSQL 就緒檢查
- 正式環境啟動前檢查 JWT、CORS、Host、資料庫與密碼重設設定
- 非 root Docker 映像、正式 Compose 設定與啟動時自動執行 Alembic
- PostgreSQL custom-format 備份、`pg_restore --list` 驗證及保留份數輪替
- PostgreSQL 16 張業務資料表、Alembic 五版遷移
- 51 項 API 操作與開發環境 Swagger 文件
- 正式版靜態驗收工具與組員交接文件

完整 AI 自由對話、手機推播與 WebSocket 尚未加入；本版的語音功能使用瀏覽器語音辨識與語音合成。

## 需要先安裝

- Python 3.11 以上
- Docker Desktop（本機啟動 PostgreSQL 最方便）

## 1. 建立 Python 環境

macOS / Linux：

```bash
cd vocare-backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Windows PowerShell：

```powershell
cd vocare-backend
py -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

## 2. 啟動 PostgreSQL 並升級資料表

```bash
docker compose up -d postgres
alembic upgrade head
```

本機預設仍使用 Docker PostgreSQL。團隊 shared-dev 請從 repository 根目錄執行 `./setup-shared-dev.sh`，只輸入負責人提供的 `vocare_app` Neon pooled runtime URL，再執行 `./start-shared-dev.sh`。前者安全更新未追蹤的 `backend/.env`，後者先跑唯讀 database/schema 驗證，且不啟動 PostgreSQL、不跑 migration、seed 或 reset。停止時執行 `./stop-shared-dev.sh`。

`vocare_app` 是 backend 的 PostgreSQL runtime role，不是 VoCare 登入帳號。所有組員共用同一個 Neon 資料庫，所以一台電腦註冊的合成 VoCare 帳號可由另一台登入；每台電腦則可保有自己的 `JWT_SECRET`。一般組員不可取得 `neondb_owner`。只有指定 migration 維護者才可在 `backend/.env` 手動保留 direct/unpooled `MIGRATION_DATABASE_URL`。shared-dev 只允許測試或合成資料，且 `DATABASE_URL`、JWT、API Key 與 `.env` 絕不可提交至 GitHub。完整流程見 [資料庫文件](docs/DATABASE.md)。目前唯一 head 為 `20261004_0016`。

一般組員必須向負責人取得的 Secret 只有 shared-dev runtime `DATABASE_URL`；JWT 由設定工具在本機產生。只有需要驗證 AI 或郵件功能時，才另外索取開發用 OpenAI／SMTP 憑證，且不得使用 production 憑證。

## 3. 建立比賽展示資料

```bash
python scripts/seed_demo.py
```

展示帳號：

| 身分 | Email | 密碼 |
|---|---|---|
| 長者 | `senior@vocare.demo` | `SeniorDemo123!` |
| 家屬 | `family@vocare.demo` | `FamilyDemo123!` |

此腳本只允許連到本機主機的 `APP_ENV=development` PostgreSQL；shared-dev、production 或遠端 database 會在接觸資料前被拒絕。清空展示資料只能透過明確的本機 reset 流程執行。

## 4. 啟動 FastAPI

```bash
uvicorn app.main:app --reload --port 8000
```

開啟：

- Swagger：http://127.0.0.1:8000/docs
- API 狀態：http://127.0.0.1:8000/health
- 存活檢查：http://127.0.0.1:8000/health/live
- 就緒檢查：http://127.0.0.1:8000/health/ready
- ReDoc：http://127.0.0.1:8000/redoc

在 Swagger 先執行 `POST /api/v1/auth/login`，複製回傳的 `access_token`，點右上角 **Authorize**，填入 Token 後即可測試受保護 API。

前端請在每個受保護請求加入：

```http
Authorization: Bearer <access_token>
```

## 5. 執行測試

```bash
python -m unittest discover -s tests -v
```

測試只接受資料庫名稱以 `_test` 結尾的網址，防止誤清正式資料。預設測試資料庫是 `vocare_test`。

目前共有 39 項服務層、HTTP、部署設定、備份與正式版契約測試。

另可先執行不需要資料庫的正式版靜態驗收：

```bash
python scripts/verify_release.py
```

## 6. 驗證本機前後端資料持久化

在 PostgreSQL 已啟動、Alembic 已升級且展示資料已建立的狀態下執行：

```bash
python scripts/verify_local_stack.py
```

驗證工具會啟動 FastAPI、使用長者與家屬展示帳號登入，實際寫入提醒、服藥、生活狀態與平安回報，再重新啟動 FastAPI，確認同一筆資料仍可從 PostgreSQL 讀回。此工具只可用於本機開發展示資料庫。

## 正式部署與備份

正式部署使用 `Dockerfile` 與 `compose.production.yaml`。完整的 TLS、環境變數、健康檢查、日誌、備份、還原演練與部署檢查表請見 `docs/DEPLOYMENT.md`。

## 環境變數

| 變數 | 用途 | 開發預設值 |
|---|---|---|
| `APP_ENV` | 執行環境 | `development` |
| `DATABASE_URL` | PostgreSQL 連線網址 | 見 `.env.example` |
| `MIGRATION_DATABASE_URL` | Alembic／release migration 專用 URL；未設定時沿用 `DATABASE_URL` | 空白 |
| `APP_TIMEZONE` | 每日摘要時區 | `Asia/Taipei` |
| `ALLOWED_ORIGINS` | 允許連線的前端網址 | `http://localhost:5173` |
| `ALLOWED_HOSTS` | 可接受的 HTTP Host | `localhost,127.0.0.1,testserver` |
| `API_DOCS_ENABLED` | 是否開啟 Swagger、ReDoc 與 OpenAPI URL | 開發 `true`、正式預設 `false` |
| `HSTS_ENABLED` | HTTPS 回應是否加入 HSTS | 開發 `false`、正式預設 `true` |
| `LOG_LEVEL`／`LOG_FORMAT` | 日誌層級與 `json`／`text` 格式 | `INFO`／`json` |
| `MAX_REQUEST_BODY_BYTES` | 接受的最大 HTTP request body | `8388608` |
| `MAX_INFLIGHT_REQUESTS` | 每個 worker 同時處理的請求上限，超過立即回 503 與 `Retry-After: 1`（健康檢查與 metrics 不受限）；`0` 表示不限制 | `100` |
| `OPENAI_API_KEY` | 藥袋影像 AI 辨識所需的後端 API Key | 無，必須自行設定 |
| `OPENAI_VISION_MODEL` | 藥袋辨識使用的視覺模型 | `gpt-6-astra` |
| `OPENAI_CHAT_MODEL` | 長者 AI 陪伴對話使用的模型 | `gpt-6-astra` |
| `MEDICATION_SCAN_MAX_IMAGE_BYTES` | 解碼後影像大小上限 | `5242880` |
| `DATABASE_POOL_SIZE` | PostgreSQL 基本連線池大小 | `5` |
| `DATABASE_MAX_OVERFLOW` | 連線池額外連線上限 | `10` |
| `DATABASE_POOL_TIMEOUT_SECONDS` | 取得資料庫連線的等待秒數 | `10` |
| `DATABASE_POOL_RECYCLE_SECONDS` | 連線回收秒數 | `1800` |
| `JWT_SECRET` | JWT 簽章密鑰，正式環境必須更換 | 開發範例值 |
| `JWT_ALGORITHM` | JWT 演算法 | `HS256` |
| `JWT_ISSUER` | Token 簽發者 | `vocare-backend` |
| `JWT_AUDIENCE` | Token 使用對象 | `vocare-frontend` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | 登入有效分鐘數 | `60` |
| `REFRESH_TOKEN_EXPIRE_DAYS` | Refresh Token 有效天數 | `30` |
| `REFRESH_REUSE_GRACE_SECONDS` | 剛被換掉的 Refresh Token 幾秒內重用視為分頁競態、不撤銷登入 | `10` |
| `PASSWORD_RESET_TOKEN_EXPIRE_MINUTES` | 密碼重設 Token 有效分鐘數 | `30` |
| `PASSWORD_RESET_EXPOSE_TOKEN` | 開發展示時是否由 API 回傳重設 Token | `true` |
| `MEDICATION_MISSED_AFTER_MINUTES` | 服藥時間超過幾分鐘判定漏服 | `30` |
| `REMINDER_SCAN_INTERVAL_SECONDS` | 後端掃描逾時提醒的秒數 | `60` |
| `BACKUP_DIRECTORY` | 備份輸出目錄 | `backups` |
| `BACKUP_RETENTION_COUNT` | 保留最近幾份成功備份 | `14` |

正式環境若沿用範例 `JWT_SECRET`、密鑰少於 32 字元或改成未支援的演算法，伺服器會拒絕啟動。
正式環境也必須將 `PASSWORD_RESET_EXPOSE_TOKEN=false`，並由郵件或其他受驗證的通知管道傳送 Token；若誤設為 `true`，伺服器會拒絕啟動。正式環境的 CORS 必須是明確的 HTTPS 網址，`ALLOWED_HOSTS` 不可使用 `*`。

## 專案結構

```text
vocare-backend/
├── alembic/versions/          # PostgreSQL 遷移版本
├── app/
│   ├── main.py                # FastAPI 路由與權限套用
│   ├── config.py              # 環境設定
│   ├── database.py            # SQLAlchemy 引擎與交易
│   ├── dependencies.py        # Bearer Token 身分解析
│   ├── http_controls.py       # 錯誤、Request ID、安全標頭與日誌
│   ├── security.py            # Argon2、JWT 與 Refresh Token
│   ├── models.py              # PostgreSQL 資料模型
│   ├── schemas.py             # API 請求與回傳格式
│   └── services.py            # 核心規則與授權判斷
├── docs/
│   ├── API.md                 # 前後端共同 API 標準
│   ├── AUTHORIZATION.md       # 身分與權限矩陣
│   ├── DATABASE.md            # 資料庫設計
│   ├── DEPLOYMENT.md          # 正式部署、備份與還原演練
│   └── HANDOFF.md             # 前端組員串接交接
├── scripts/
│   ├── seed_demo.py           # 展示資料與展示帳號
│   ├── backup_database.py     # PostgreSQL 備份、驗證與輪替
│   └── verify_release.py      # v1.0.0 靜態發布驗收
├── tests/                     # PostgreSQL 核心與安全測試
├── Dockerfile
├── compose.production.yaml
├── compose.yaml
├── CHANGELOG.md
└── requirements.txt
```

React/Vite 的 API 基底網址：

```env
VITE_API_BASE_URL=http://127.0.0.1:8000/api/v1
```

完整請求欄位以 `docs/API.md` 為準。

## 維運、備份與可觀測性（第八階段）

參閱 [完整維運文件](docs/OPERATIONS_OBSERVABILITY.md)：手動 PostgreSQL custom-format 備份、manifest/checksum、隔離還原演練、opt-in 自動備份、保留政策 dry-run、Request ID、live/ready、受保護 metrics 與安全暫存清理。

沒有新增業務稽核或 Session 系統；DataAccessLog 與照護資料不會自動清除。目前唯一 migration head 為 `20261004_0016`。

## 第九階段：正式環境準備

[Production Readiness、Secrets 與 Release／Rollback 文件](docs/PRODUCTION_READINESS.md)。本階段僅驗證與產生計畫，不部署；正式設定模板為專案根目錄的 `.env.production.example`，不可填入真實 Secret 後提交。
