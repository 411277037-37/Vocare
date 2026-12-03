# VoCare GCP 雲端部署最終驗收報告（GCP_DEPLOYMENT_ACCEPTANCE）

日期：2026-12-03  
部署分支：`deploy/gcp-cloud`（不合併至封版展示分支，不開啟 PR）  
正式發表備援：**保留 Mac 本機展示版**（`release/vocare-final-candidate` `fb8d68c` 與回復點 `demo/vocare-final` `20115bf` 皆未動）。

---

## 1. 雲端測試環境 Go／No-Go 判定

> **目前判定：`No-Go（待已授權 GCP VM 實機驗收完成）`**

### 判定理由
- **已就緒（全部通過）**：
  - Git 基準、分支隔離與敏感資訊掃描全部通過（零真實金鑰、零本機路徑、零修改 `backend/app/production.py`）。
  - 既有全部自動化測試（後端遷移 2/2、備份還原 1/1、回歸 388 通過、正式設定 17 通過；Agent 全量 4,101 通過／0 新增失敗；前端 TypeScript 0 錯誤、ESLint 0 錯誤、413/413 單元測試、正式建置與產物安全檢查通過；Manifest 560 檔 0 不符）全數維持零退化。
  - Linux CPU 執行期修正（`VOCARE_RAG_DEVICE`／無 MPS 切 `cpu`、BGE CPU `float32`、無 MLX 不鎖雲端 600 秒、長者友善 503 提示）與 PostgreSQL 17 TLS／雙角色 RLS 初始化檔皆已完成並驗證語法。
- **尚未完成（阻擋 Go 的條件）**：
  - 本機環境未安裝 `gcloud` 與 `docker`，目前亦沒有已授權且已建立的 GCP VM。依原則**不自行建立付費資源**，因此第 2～6 節中需要真實容器、外部 HTTPS 網域、GCS Bucket、Gmail SMTP、手機與外部電腦的**實機驗收項目尚未執行**。
  - 待取得已授權 GCP VM 並完成本文第 3～6 節實測表（全數通過且無資安或阻塞異常）後，方可更新為「**雲端測試環境 Go（受控測試／展示條件）**」。

---

## 2. 實際部署分支、Commit 與版本關聯

| 項目 | 實際值 | 確認狀態 |
|---|---|---|
| 部署分支 | `deploy/gcp-cloud`（獨立 worktree `VoCare-gcp-deploy`） | ✅ 已推送至 `origin/deploy/gcp-cloud` |
| 部署程式碼 Commit | **`161c548`**（`feat(deploy): prepare GCP single-VM production stack on deploy/gcp-cloud`） | ✅ 已提交 |
| 分支起點（Base） | **`fb8d68c`**（`release/vocare-final-candidate`） | ✅ 已驗證 |
| `fb8d68c` 與測試基準 `8432e9f` 的關係 | `fb8d68c` 是 `8432e9f` 的**直接子 commit**，只新增 14 份 `docs/release/` 驗收文件與截圖，**程式碼與測試 0 行異動**，因此與 `8432e9f` 程式完全等價 | ✅ 已用 `git log --stat 8432e9f..fb8d68c` 確認 |
| 封版展示分支 `release/vocare-final-candidate` | 維持在 `fb8d68c`，工作目錄完全乾淨 | ✅ 未受影響 |
| 回復展示版 `VoCare-demo`（`demo/vocare-final`） | 維持在 `20115bf`（保留原本 4 個未提交用藥草稿檔） | ✅ 未受影響 |
| 敏感資訊掃描（全部 22 個變更／新增檔） | 掃描 Groq (`gsk_`)、Gemini (`AIza`)、OpenAI (`sk-`)、JWT、GCS HMAC、PEM 私鑰、本機 `/Users/...` 路徑：**0 筆真實憑證**；`.env.gcp.example` 僅含佔位範例 | ✅ 已通過 |

---

## 3. 容器建置與啟動結果

### 3.1 本機前置驗證結果（已完成）

| 檢查項目 | 結果 | 證據 |
|---|---|---|
| `docker-compose.yml` YAML 語法與結構 | ✅ 通過 | `yaml.safe_load` 與 `test_gcp_deploy_config.py` 通過 |
| PostgreSQL 17 TLS／角色初始化腳本語法 | ✅ 通過 | `sh -n` 驗證 `entrypoint-tls.sh`、`01-roles.sh`、`02-require-tls.sh` |
| 嚴格 `APP_ENV=production` 設定相容性 | ✅ 通過 | 模擬 Compose 注入參數（`vocare_runtime` + `sslmode=require` + `172.28.0.0/24` + Gmail SMTP + GCS S3 HMAC）直接通過未修改的 `validate_production_settings()` |
| 前端正式建置與產物安全檢查 | ✅ 通過 | `VITE_API_BASE_URL=https://api.example.com/api/v1 npm run build` 與 `check-production-artifact.mjs` 通過（無 loopback URL 或密鑰洩漏） |
| 既有全量自動化測試 | ✅ 通過（零退化） | Backend 遷移 2/2、備份還原 1/1、回歸 388 通過、正式設定 17 通過；Agent 4,101 通過／19 略過／49 既有乾淨 clone 失敗（0 新增）；Frontend 413/413、TS 0 錯、ESLint 0 錯；Manifest 560/0 |

### 3.2 GCP VM 實機容器驗收清單（待已授權 VM 執行）

上機後依 `docs/GCP_DEPLOYMENT.md` 完成 `.env`，逐項執行並填入結果：

| 驗收項目 | 驗證指令／方式 | 狀態 | 實測備註 |
|---|---|---|---|
| Docker 與 Docker Compose 版本 | `docker --version && docker compose version` | ⬜ 待實機執行 | |
| Compose 設定解析 | `docker compose config --quiet` | ⬜ 待實機執行 | |
| 全部 Docker image build | `docker compose build`（`db`, `backend`, `agent`, `frontend`） | ⬜ 待實機執行 | |
| PostgreSQL 初始化與 TLS | `docker compose logs db` 確認自簽憑證與 `ssl=on`、`01-roles.sh`、`02-require-tls.sh` 完成 | ⬜ 待實機執行 | |
| Migration 容器先於依賴服務完成 | `docker compose ps -a migrate`（Exit 0，`alembic_version = 20261202_0028`） | ⬜ 待實機執行 | `backend` 與 `agent` 皆設 `depends_on: migrate (service_completed_successfully)` |
| Backend 與 Agent health check | `docker compose ps`（`db`, `agent`, `backend`, `frontend` 皆 `healthy`） | ⬜ 待實機執行 | |
| Frontend 正式服務啟動 | `docker compose logs frontend` 確認 `vinext start` 監聽 `:3000` | ⬜ 待實機執行 | |
| Caddy HTTPS 與反向代理 | `curl -I https://app.<網域>` 與 `curl -fsS https://api.<網域>/health/ready` | ⬜ 待實機執行 | |
| DNS、CORS、登入與 Session | 瀏覽器登入、重新整理、確認 Refresh Cookie（`Secure; HttpOnly; SameSite=strict`） | ⬜ 待實機執行 | |
| 容器重啟後資料持久化 | `docker compose restart` 後確認帳號、記憶、提醒與 GCS 照片仍在 | ⬜ 待實機執行 | |
| CPU RAG 模型下載、載入與實際檢索 | `docker compose logs agent` 確認 `intfloat/multilingual-e5-small` 與 `BAAI/bge-reranker-v2-m3`（CPU `float32`）載入成功並回答衛教題附來源 | ⬜ 待實機執行 | |

---

## 4. 雲端安全驗收與 `sslmode=verify-full`／私有 CA 評估

> **資料隱私邊界**：本次雲端測試環境**僅使用虛構展示帳號與合成測試資料**，嚴禁上傳真實長者個資或真實健康紀錄。

### 4.1 安全檢核表

| 項目 | 設計與靜態驗證 | VM 實機驗證方式 | 狀態 |
|---|---|---|---|
| 僅公開必要 HTTP/HTTPS 入口 | `docker-compose.yml` 僅 `caddy` 綁定 `80:80`、`443:443`；`db` (`5432`)、`agent` (`5187`)、`backend` (`8000`)、`frontend` (`3000`) 均無 `ports:` 暴露於主機 | `ss -tulpn` 確認僅 80/443（與 SSH）對外監聽 | ✅ 設定確認 / ⬜ 待實機 |
| 限制 SSH 存取來源 | GCP 防火牆預設 `default-allow-ssh` 開放 `0.0.0.0/0` | 於 GCP VPC 防火牆將 TCP 22 來源改為組員固定 IP 或改用 IAP (`gcloud compute ssh --tunnel-through-iap`) | ⬜ 待於 GCP 主控台設定 |
| `vocare_runtime` 無超級權限與 `BYPASSRLS` | `01-roles.sh` 明確建立 `NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS` | `docker compose exec db psql -U vocare_owner -d vocare -c "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN ('vocare_owner','vocare_runtime');"` | ✅ 腳本確認 / ⬜ 待實機 |
| 跨帳號隔離與 `FORCE RLS` | `vocare_agent` 共 17 張表啟用 `ENABLE` + `FORCE ROW LEVEL SECURITY`；本機 PG17 非超級使用者測試全過 | 於雲端以兩組虛構長者帳號互相驗證看不到對方記憶，並檢查 `pg_class.relforcerowsecurity` | ✅ 測試確認 / ⬜ 待實機 |
| 資料庫實際 TLS 連線 | `02-require-tls.sh` 強制 `hostssl`；Backend 與 Agent DSN 均帶 `?sslmode=require` | `docker compose exec db psql -U vocare_owner -d vocare -c "SELECT usename, ssl, version FROM pg_stat_ssl JOIN pg_stat_activity USING (pid) WHERE usename = 'vocare_runtime';"`（預期 `ssl = t`） | ✅ 設定確認 / ⬜ 待實機 |
| GCS Bucket 不公開 | 須建立非公開私人值區並啟用 Uniform Bucket-Level Access | `gcloud storage buckets describe gs://<bucket>` 確認 `publicAccessPrevention: enforced` | ⬜ 待於 GCP 主控台確認 |
| SMTP / HMAC 不進日誌與前端產物 | 前端 `check-production-artifact.mjs` 掃描 0 洩漏；後端 `JsonFormatter` 採欄位白名單不輸出密鑰 | 上機後執行 `docker compose logs` 關鍵字抽查（確認不含密碼、HMAC、JWT） | ✅ 程式與產物確認 / ⬜ 待實機 |
| 備份與還原演練 | 詳見第 8 節（`vocare_owner` 經 socket 執行 `pg_dump` 與隔離還原檢查） | 上機後實際執行一次備份→隔離庫還原→比對筆數與 FORCE RLS | ⬜ 待實機執行 |

### 4.2 `sslmode=verify-full` 與私有 CA 憑證驗證評估

| 方案 | 保護層級 | 優點 | 成本／維運負擔 | 建議採用時機 |
|---|---|---|---|---|
| **現行：`sslmode=require` + 自簽憑證** | 加密傳輸，防止單機 Docker 橋接網路內被動竊聽 | 零外部 CA 依賴、容器啟動自動建憑證、`production.py` 直接支援 | 無法驗證伺服器主機名（`db`），理論上無法防範同主機 root 層級主動 MITM | **單機 VM 內部 `172.28.0.0/24` 橋接網路的受控展示／測試環境可接受** |
| **升級：`sslmode=verify-full` + 私有 CA** | 加密傳輸＋CA 簽章驗證＋主機名 SAN (`DNS:db`) 驗證，可防範主動 MITM | 完整 TLS 憑證鏈驗證；`backend/app/production.py` 已允許 `sslmode=verify-full` 與 `sslrootcert` 參數（無需改程式碼） | 需於 `docker/postgres/entrypoint-tls.sh` 建立私有 CA 簽發伺服器憑證，將 `ca.crt` 唯讀掛載至 `migrate`/`backend`/`agent` 容器並設定 `sslrootcert=/certs/ca.crt`，並管理憑證展期 | **跨主機連線、多人共用環境或任何非展示用途時強烈建議升級**（或改用 GCP Cloud SQL 託管 TLS CA） |

---

## 5. 雲端主要功能與語音異常處理驗收

### 5.1 14 項主要功能實測表（外部電腦＋手機）

| # | 功能項目 | 自動化測試狀態（`161c548`） | 外部電腦實測 | 手機實測 | 備註 |
|---|---|---|---|---|---|
| 1 | 長者登入 | ✅ 通過（Backend + Frontend） | ⬜ 待實機 | ⬜ 待實機 | |
| 2 | 家屬登入 | ✅ 通過（Backend + Frontend） | ⬜ 待實機 | ⬜ 待實機 | 確認家屬無法讀取長者個人記憶（403） |
| 3 | AI 文字對話 | ✅ 通過（Agent + Integration） | ⬜ 待實機 | ⬜ 待實機 | |
| 4 | 長期記憶建立與回想 | ✅ 通過（含 PG17 RLS） | ⬜ 待實機 | ⬜ 待實機 | 測試跨 session 與容器重啟後仍可回想 |
| 5 | CareScore 主動關懷 | ✅ 通過（Agent 測試組） | ⬜ 待實機 | ⬜ 待實機 | |
| 6 | LinUCB 策略記錄 | ✅ 通過（Agent 測試組） | ⬜ 待實機 | ⬜ 待實機 | 已知限制：短時間展示看不到個人化收斂（見 `FINAL_RELEASE.md` 第 5 節） |
| 7 | Safety Gate 安全閘門與安全狀態 | ✅ 通過（421 項測試） | ⬜ 待實機 | ⬜ 待實機 | 測試完務必說「救護人員已經到了」解除狀態 |
| 8 | 衛教 RAG（E5 + BGE CPU `float32`） | ✅ 通過（含 CPU `float32` 測試） | ⬜ 待實機 | ⬜ 待實機 | 確認回傳衛教來源連結與文章去重 |
| 9 | 用藥與提醒 | ✅ 通過（499 項測試） | ⬜ 待實機 | ⬜ 待實機 | |
| 10 | 回憶時光（照片聊天） | ✅ 通過（Agent + Integration） | ⬜ 待實機 | ⬜ 待實機 | |
| 11 | 圖片上傳與 GCS 儲存 | ✅ S3 介面單元測試通過 | ⬜ 待實機 | ⬜ 待實機 | 上傳後確認 GCS 私人值區出現物件且瀏覽器可載入 |
| 12 | Apple 健康捷徑同步 | ✅ 通過（Backend 測試） | — | ⬜ 待實機（iPhone） | 確認 `X-Forwarded-Proto: https` 生效、無 400 錯誤 |
| 13 | Gmail 驗證信／密碼重設信 | ✅ SMTP 邏輯測試通過 | ⬜ 待實機 | ⬜ 待實機 | 註冊虛構測試信箱確認收到驗證信 |
| 14 | 真人 Avatar（Anam） | ✅ 端點與容錯測試通過 | ⬜ 待實機 | ⬜ 待實機 | 依 `ANAM_API_KEY` 是否設定而定 |

### 5.2 雲端語音異常處理（無 MLX 本機備援）

| 驗收項目 | 程式碼／自動化驗證結果 | VM 實機驗證 |
|---|---|---|
| Gemini 正常時 STT 與 TTS 可正常使用 | ✅ `VOCARE_SPEECH_PROVIDER=gemini`，`agent/Dockerfile` 內含 `ffmpeg` 轉檔 | ⬜ 待實機驗證 |
| Gemini 429 / 503／額度耗盡時前端不卡死 | ✅ 已驗證：`agent-voice-dialog.tsx` 的 `finally` 必清 `busy`/`playback`/`calling` 並重設 `onActivity("idle")` | ⬜ 待以無效金鑰或模擬 429 實測 |
| 顯示清楚且適合長者理解的提示 | ✅ 已驗證：STT 503 顯示「`語音辨識暫時無法使用，請稍後再試或改用文字輸入`」；TTS 503 顯示「`暫時無法播放，仍可閱讀回覆或按「朗讀回覆」再試。`」 | ⬜ 待實機目視確認 |
| 文字聊天仍然可以使用 | ✅ 已驗證：`/respond` 走 Groq，與 Gemini 語音完全解耦 | ⬜ 待實機驗證 |
| 真人 Avatar 不阻塞主要對話功能 | ✅ 已驗證：`agent-voice-dialog.tsx` 連線受 `FACE_WAIT_MS` 上限保護，Anam 失敗時自動退回一般播放或文字回覆 | ⬜ 待實機驗證 |
| 雲端語音恢復後可立即重新使用 | ✅ 已驗證：`test_cloud_error_does_not_pause_cloud_when_mlx_is_unavailable` 確認無 MLX 時 `cloud_paused_until` 保持 `0.0`（不鎖 600 秒） | ⬜ 待實機驗證 |

---

## 6. 雲端效能與成本記錄表

### 6.1 實機效能指標記錄（待已授權 GCP VM 量測填入）

> 不執行高成本壓力測試，僅做單人與少量（2 帳號）跨帳號操作量測。

| 指標 | 量測方式 | 實測值（`e2-standard-4`） |
|---|---|---|
| VM CPU 使用率（待機／對話中） | `docker stats --no-stream` / `uptime` | ⬜ 待實測 |
| VM RAM 使用率（載入 E5 + BGE 後） | `free -h` 與 `docker stats --no-stream` | ⬜ 待實測 |
| Docker 磁碟空間使用量 | `df -h` 與 `docker system df` | ⬜ 待實測 |
| Agent 冷啟動時間（含首次模型下載） | `docker compose logs agent` 時間戳 | ⬜ 待實測 |
| RAG 冷啟動／熱啟動檢索延遲 | 首次與第二次衛教問答耗時 | ⬜ 待實測 |
| 文字回覆延遲（一般對話／RAG） | 瀏覽器 Network 面板 `/api/v1/assistant/respond` | ⬜ 待實測 |
| 語音回覆延遲（Gemini STT + 回覆 + Gemini TTS） | 瀏覽器 Network 面板 `/transcribe` + `/respond` + `/speech` | ⬜ 待實測 |
| 少量跨帳號同時操作（2 帳號併發） | 兩支裝置同時發問並檢查隔離與回應穩定度 | ⬜ 待實測 |

### 6.2 GCP 資源與預估每月費用清單（`asia-east1` 參考估算）

> 以下為 GCP 公開牌價粗估（美元，實際金額以 GCP 帳單與試用額度為準），**不自行升級付費方案**。

| 資源 | 規格 | 24×7 全月估算 | 僅展示／測試期間開機（例：每天 4 小時） | 停機期間是否計費 |
|---|---|---|---|---|
| Compute Engine VM | `e2-standard-4`（4 vCPU、16 GB RAM、`asia-east1`） | 約 \$105–\$115／月 | 約 \$18–\$20／月 | 停機後**不收**運算費 |
| 開機磁碟 | 50 GB Balanced PD（或 Standard PD） | 約 \$5（Balanced）／\$2（Standard）／月 | 同左 | **持續收費**（刪除 VM 才停） |
| 靜態外部 IP | 1 組區域靜態 IPv4 | 掛載於開機 VM 時約 \$3.6／月；閒置約 \$7.2／月 | 約 \$6–\$7／月 | **持續收費**（釋放 IP 才停） |
| Cloud Storage | `asia-east1` Standard，1–5 GB 測試照片 | < \$0.2／月 | < \$0.2／月 | 依儲存量微額計費 |
| 網路出口流量 | 少量測試（< 10 GB） | < \$1.5／月 | < \$0.5／月 | 依流量計費 |
| **合計預估** | — | **約 \$115–\$125／月**（在 90 天 \$300 試用額度內） | **約 \$26–\$30／月** | — |

### 6.3 VM 停機與資源清理方式
- **平時省錢（保留資料與設定）**：在 GCP 主控台 Compute Engine → 選取 `vocare-server` → 按「**停止（Stop）**」（或 `gcloud compute instances stop vocare-server --zone=asia-east1-b`）。再次啟動後，Docker `restart: unless-stopped` 會自動拉起所有服務。
- **專題結束完整清理（徹底停止計費）**：
  1. 若需留存資料，先下載最新資料庫備份（第 8 節）與 GCS Bucket 檔案。
  2. 刪除 Compute Engine VM `vocare-server`（勾選同時刪除開機磁碟）。
  3. 前往「VPC 網路 → IP 位址」**釋放靜態外部 IP**（避免閒置 IP 持續扣費）。
  4. 刪除 GCS 測試值區並停用／刪除對應的服務帳戶 HMAC 金鑰。
  5. 至網域商刪除 `app`、`api` 兩筆 A 紀錄。

---

## 7. 雲端版與 Mac 本機版功能差異及限制

| 面向 | Mac 本機展示版（`release/vocare-final-candidate`） | GCP 雲端版（`deploy/gcp-cloud`） |
|---|---|---|
| **語音辨識（STT）與朗讀（TTS）** | 雲端 Gemini 優先，429／離線自動切換本機 Apple Silicon MLX（Whisper + Kokoro） | **純雲端 Gemini**（Linux 無 MLX）；Gemini 異常時顯示長者提示並退回文字聊天，恢復即可續用 |
| **衛教 RAG 推論硬體與精度** | Apple MPS（`bge-reranker-v2-m3` `float16`） | Linux x86_64 CPU（`VOCARE_RAG_DEVICE=cpu`，BGE 自動切 `float32`），單次檢索延遲預期高於 Mac MPS |
| **回憶時光照片儲存** | 本機磁碟（`.integration/memory-images`） | Google Cloud Storage 私人值區（S3 相容 HMAC 模式） |
| **驗證信／密碼重設寄信** | 本機 Mailpit（不真的寄出） | 真實 Gmail SMTP（應用程式密碼、TLS port 587） |
| **前端服務方式** | Vite dev server + `/api/v1` proxy | Node 22 Docker 內建置正式產物並執行 `vinext start`，由 Caddy 自動 HTTPS 反向代理 |
| **人體感知／跌倒偵測（port 5001）與實體自走車** | 可於本機接攝影機示範 | **不包含於單機雲端 VM**（雲端無實體攝影機／自走車；人體感知頁會顯示未連線） |
| **展示模式（`DEMO_MODE`）** | 開啟（`APP_ENV=development`） | **關閉**（`APP_ENV=production` 強制禁用展示一鍵登入，需使用註冊的虛構測試帳號） |
| **既有研究與安全限制** | 同 `docs/release/FINAL_RELEASE.md` 第 5 節 | 完全相同（未改動 RAG 語料、Safety 規則、LinUCB 參數或提示詞） |

---

## 8. 資料庫備份與還原方式

> ⚠️ **必須使用 `vocare_owner`（超級使用者）經容器內 Unix socket 執行備份**；`vocare_runtime` 受 `FORCE ROW LEVEL SECURITY` 限制，無法匯出完整 `vocare_agent` 資料。

```bash
# 1. 完整備份（在 GCP VM 專案根目錄執行）
mkdir -p backups
docker compose exec -T db pg_dump -U vocare_owner -d vocare -Fc \
  > "backups/vocare-$(date +%Y%m%d_%H%M%S).dump"

# 2. 隔離資料庫還原演練（不影響正式 vocare 資料庫）
DUMP_FILE="backups/vocare-<時間戳>.dump"
docker compose exec -T db createdb -U vocare_owner restore_check
docker compose exec -T db pg_restore -U vocare_owner -d restore_check --no-owner < "$DUMP_FILE"

# 3. 確認版本與 FORCE RLS 狀態
docker compose exec db psql -U vocare_owner -d restore_check -c "SELECT version_num FROM alembic_version;"
docker compose exec db psql -U vocare_owner -d restore_check -c \
  "SELECT n.nspname, c.relname, c.relrowsecurity, c.relforcerowsecurity
   FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
   WHERE n.nspname = 'vocare_agent' AND c.relkind = 'r' ORDER BY c.relname;"

# 4. 清理隔離檢查庫
docker compose exec -T db dropdb -U vocare_owner restore_check
```

### 正式庫災難還原流程
1. 先停寫入服務：`docker compose stop backend agent`。
2. 再對現行資料庫做一次緊急備份。
3. 以 `vocare_owner` 重建 `vocare` 資料庫（擁有者設回 `vocare_runtime`）並執行 `pg_restore`，最後 `docker compose start agent backend` 並檢查 `/health/ready`。

---

## 9. 組員及手機端使用說明

1. **測試網址**：
   - 長者／家屬網頁：`https://app.<你們的網域>`
   - 後端健康狀態：`https://api.<你們的網域>/health/ready`
2. **帳號原則**：
   - 雲端採 `APP_ENV=production`（無一鍵展示登入），請使用**虛構姓名與測試信箱**註冊長者與家屬帳號，透過 Gmail 驗證信完成啟用。**切勿輸入真實長者個資或真實病歷**。
3. **手機語音對話**：
   - 使用 iOS Safari 或 Android Chrome 開啟 `https://app.<網域>`，首次按語音對話時允許「麥克風」權限。
   - 若遇到語音服務額度耗盡，畫面會顯示中文提示，直接改用下方文字輸入框即可繼續對話，不需重整頁面。
4. **iPhone Apple 健康捷徑同步**：
   - 於長者端「設定」產生 Apple 健康配對 QR Code，使用 iPhone 掃描配對。
   - 若手動設定捷徑，端點為 `https://api.<網域>/api/v1/health/apple/shortcut/activate` 與 `https://api.<網域>/api/v1/health/apple/sync`。
5. **正式發表備援提醒**：
   - 若雲端測試環境尚未完成實機驗收，或發表當下發生外部網路／API 異常，立即切回 **Mac 本機展示版**（`VoCare-release` `fb8d68c` 或 `VoCare-demo` `20115bf`）。

