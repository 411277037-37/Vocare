# VoCare 部署到 Google Cloud｜正式步驟說明

本文件對應分支 `deploy/gcp-cloud`（基於封版 `release/vocare-final-candidate`），使用嚴格 `APP_ENV=production` 設定（不放寬 `backend/app/production.py` 檢查）。

## 檔案清單

| 檔案 | 位置 | 用途 |
|---|---|---|
| `docker-compose.yml` | 專案根目錄 | 啟動 PostgreSQL 17（TLS）、migration、Agent、Backend、Frontend、Caddy |
| `Caddyfile` | 專案根目錄 | 網域反向代理＋自動 Let's Encrypt HTTPS |
| `.env.gcp.example` | 專案根目錄 | GCP 正式環境變數範本（於主機複製為 `.env`；保留原 `.env.example` 供本機開發測試使用） |
| `backend/Dockerfile` | 後端目錄（沿用原檔） | FastAPI 核心 API（Python 3.12 + PostgreSQL 17 client） |
| `agent-patches/runtime/Dockerfile` | Agent 目錄 | 獨立 AI Agent（FastAPI + CPU PyTorch + E5 + BGE float32 + Groq / Gemini / Anam，不含 MLX） |
| `frontend/Dockerfile` | 前端目錄 | Node 22 建置 Next.js 16 / `vinext` 正式產物並以 `vinext start` 啟動 |
| `docker/postgres/` | `docker/postgres/` | PostgreSQL 17 自簽 TLS（`sslmode=require`）與 `vocare_owner`／`vocare_runtime` 雙角色初始化 |

整體架構如下：

```
長者／家屬瀏覽器 ──► https://app.你們的網域   ──► frontend:3000（Node 22 + vinext start）
前端 API / iPhone 捷徑 ──► https://api.你們的網域 ──► backend:8000（FastAPI, APP_ENV=production）
                                                       ├─► agent:5187（獨立容器：E5 + BGE CPU float32 + Groq/Gemini/Anam）
                                                       ├─► db:5432（PostgreSQL 17 + 自簽 TLS + vocare_runtime RLS）
                                                       └─► GCS（S3 相容 HMAC，存回憶時光照片）、Gmail SMTP、OpenAI API
```

---

## 第 0 步｜部署前準備（金鑰與外部服務）

### 1. Google Cloud Storage（回憶時光照片，S3 相容 HMAC 模式）
1. 在 GCP 主控台進入「Cloud Storage」→「值區」→ 建立私人值區（例如 `vocare-memory-prod`），區域選 `asia-east1`（台灣），存取權保持「不公開」。
2. 左側選單「設定」→「互通性（Interoperability）」→ 啟用互通性存取權 → 建立**服務帳戶 HMAC 金鑰**（建議綁定僅有該 Bucket `Storage Object Admin` 權限的服務帳戶）。
3. 記下 **存取金鑰（Access Key）** 與 **私密金鑰（Secret）**，稍後填入 `.env` 的 `MEMORY_S3_ACCESS_KEY_ID` 與 `MEMORY_S3_SECRET_ACCESS_KEY`。

### 2. Gmail 應用程式密碼（帳號驗證與密碼重設信件）
1. 確認寄信用的 Google 帳號已開啟「兩步驟驗證」。
2. 前往 Google 帳號「安全性」→「應用程式密碼」→ 建立一組名稱為 `VoCare` 的應用程式密碼（16 碼）。
3. 將 16 碼密碼（去除空白）填入 `.env` 的 `SMTP_PASSWORD`，帳號填進 `SMTP_USERNAME` 與 `SMTP_FROM`。

### 3. 其他必填 API 金鑰
- `GROQ_API_KEY`：Agent 規劃、對話、記憶抽取與照片描述。
- `GEMINI_API_KEY`：雲端語音辨識（STT）與朗讀（TTS），搭配 `VOCARE_SPEECH_PROVIDER=gemini`。
- `OPENAI_API_KEY`：藥袋拍照辨識（`APP_ENV=production` 必填）。
- `ANAM_API_KEY`（選填）：真人陪伴 Avatar；留空則首頁僅顯示卡通陪伴。

---

## 第 1 步｜註冊 Google Cloud 與預算警示

1. 前往 https://cloud.google.com/free 開通試用額度，建立專案（例如 `vocare`）。
2. 左側選單「帳單」→「預算與快訊」→ 建立預算警示（例如 50 美元）。

---

## 第 2 步｜開一台 Compute Engine 主機

左側選單「Compute Engine」→「VM 執行個體」→「建立執行個體」：

| 項目 | 選擇 |
|---|---|
| 名稱 | `vocare-server` |
| 區域 | `asia-east1`（台灣） |
| 機型 | **`e2-standard-4`**（4 vCPU、16 GB 記憶體；同時跑 Postgres + Backend + Frontend + Agent E5/BGE CPU float32 + Caddy） |
| 開機磁碟 | Ubuntu 24.04 LTS，容量 **50 GB 以上**（含 Docker 映像與 Hugging Face 模型快取） |
| 防火牆 | ✅ 允許 HTTP 流量　✅ 允許 HTTPS 流量 |

建立後到「VPC 網路」→「IP 位址」，將外部 IP **保留為靜態 IP**。

---

## 第 3 步｜設定網域 DNS

到網域商新增兩筆 **A 紀錄**指向第 2 步的靜態 IP（不要開啟 Cloudflare 橘雲代理，或確認 SSL 模式相容）：

| 名稱 | 類型 | 值 |
|---|---|---|
| `app` | A | 你的靜態 IP |
| `api` | A | 你的靜態 IP |

> 瀏覽器麥克風權限與 Apple 健康正式配對都要求公開 HTTPS 網域。

---

## 第 4 步｜在主機安裝 Docker

於 VM 列表按「SSH」開啟終端機：

```bash
sudo apt update
curl -fsSL https://get.docker.com | sudo sh
sudo usermod -aG docker $USER
```

關掉 SSH 視窗並重新開啟一次，讓 `docker` 群組權限生效。（前端建置已整合進 `frontend/Dockerfile`，主機不需另外安裝 Node.js。）

---

## 第 5 步｜拉取程式與填寫 `.env`

```bash
git clone -b deploy/gcp-cloud https://github.com/你們的帳號/vocare.git
cd vocare
cp .env.gcp.example .env
chmod 600 .env
```

先產生 4 組強隨機密碼／密鑰（皆為 URL 安全字元，長度 43 字元，符合 `production.py` 檢查）：

```bash
for name in POSTGRES_OWNER_PASSWORD POSTGRES_RUNTIME_PASSWORD JWT_SECRET VOCARE_AGENT_TOKEN; do
  echo "$name=$(openssl rand -base64 32 | tr '+/' '-_' | tr -d '=')"
done
```

編輯 `.env`，填入網域、上述 4 組密碼／密鑰、Groq / Gemini / OpenAI / Anam 金鑰、Gmail 應用程式密碼與 GCS Bucket／HMAC 金鑰：

```bash
nano .env
```

---

## 第 6 步｜建置並啟動所有服務

```bash
docker compose up -d --build
```

啟動流程會自動依序完成：
1. `db`：啟動 PostgreSQL 17、產生自簽 TLS 憑證、建立 `vocare_owner`（超級使用者，僅供初始化與備份）與 `vocare_runtime`（`NOSUPERUSER NOBYPASSRLS`，供執行期連線並強制啟用 RLS），並設定 TCP 僅允許 `hostssl`。
2. `migrate`：執行 `python scripts/migrate_release.py`（取得 advisory lock 並執行 `alembic upgrade head`）。
3. `agent`：下載並載入 `intfloat/multilingual-e5-small` 與 `BAAI/bge-reranker-v2-m3`（CPU `float32`，快取於 `model_cache` volume，重啟免重載）。
4. `backend`：驗證 `production.py` 與資料庫 schema 版本後啟動 FastAPI（`vocare_runtime` + `sslmode=require`）。
5. `frontend`：已於映像建置期以 `VITE_API_BASE_URL=https://${API_DOMAIN}/api/v1` 完成 `vinext build` 與產物驗證，啟動 `vinext start` 監聽內部 port `3000`。
6. `caddy`：自動申請 HTTPS 憑證並反向代理 `APP_DOMAIN` 與 `API_DOMAIN`。

查看啟動狀態與紀錄：

```bash
docker compose ps
docker compose logs -f agent backend
```

---

## 第 7 步｜上線驗證清單

- [ ] 手機與電腦開啟 `https://app.你們的網域.tw`，網址列顯示鎖頭，可註冊／收到 Gmail 驗證信／登入
- [ ] `curl -fsS https://api.你們的網域.tw/health/ready` 回傳 `200 OK`
- [ ] 文字對話正常，且衛教問題（「高血壓平常要注意什麼？」）有附來源（代表 E5 + BGE CPU `float32` 與唯讀索引正常）
- [ ] 語音對話：瀏覽器跳出麥克風權限、Gemini STT/TTS 正常
- [ ] 回憶時光：上傳照片成功並能在 GCS 私人 Bucket 看到物件
- [ ] 真人 Avatar 正常（若有設定 `ANAM_API_KEY`）
- [ ] **RLS 隔離驗證**：以兩組長者帳號分別建立記憶，互相確認看不到對方記憶；亦可於資料庫確認執行角色非超級使用者：
  ```bash
  docker compose exec db psql -U vocare_owner -d vocare -c "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN ('vocare_owner', 'vocare_runtime');"
  ```
  預期 `vocare_runtime` 的 `rolsuper = f`、`rolbypassrls = f`。

---

## 第 8 步｜iPhone 捷徑（Apple 健康）

正式環境已由 `PUBLIC_API_URL=https://api.你們的網域.tw` 自動產生 HTTPS 配對與同步網址：
- 啟用端點：`https://api.你們的網域.tw/api/v1/health/apple/shortcut/activate`
- 同步端點：`https://api.你們的網域.tw/api/v1/health/apple/sync`

在長者端「設定」開啟 Apple 健康配對 QR Code，用 iPhone 掃描即可；若使用手動建立的捷徑，將網址改為上述 `https://api.你們的網域.tw` 對應路徑。

---

## 常用維運與備份指令

| 要做什麼 | 指令 |
|---|---|
| 更新程式並重新部署 | `git pull && docker compose up -d --build` |
| 查看各服務狀態 | `docker compose ps` |
| 查看即時紀錄 | `docker compose logs -f backend agent frontend caddy` |
| **完整備份資料庫**（必須用 `vocare_owner`，因 `vocare_runtime` 受 RLS 限制） | `docker compose exec -T db pg_dump -U vocare_owner -d vocare -Fc > "vocare-$(date +%Y%m%d_%H%M%S).dump"` |
| 重啟全部服務 | `docker compose restart` |
| 停止全部服務（資料保留） | `docker compose down` |

## 常見問題

- **`backend` 或 `migrate` 啟動失敗並顯示 `Invalid production configuration`**：對照錯誤列出的欄位名稱檢查 `.env`（常見：密碼少於 20 字元、`JWT_SECRET` 含禁用字眼、未填 `OPENAI_API_KEY` / Gmail `SMTP_*` / `MEMORY_S3_*`）。
- **Apple 健康同步回 400「健康資料必須透過 HTTPS 傳送」**：確認 `.env` 的 `FORWARDED_ALLOW_IPS=172.28.0.0/24` 與 `docker-compose.yml` 的 `vocare_net` 子網一致，且請求是透過 Caddy HTTPS 進入。
- **HTTPS 憑證申請失敗**：確認兩筆 A 紀錄已生效且防火牆開啟 80/443，再執行 `docker compose restart caddy`。
- **更新網域後前端仍連到舊 API**：因 `VITE_API_BASE_URL` 是在前端建置期嵌入，改網域後請執行 `docker compose build --no-cache frontend && docker compose up -d frontend`。

