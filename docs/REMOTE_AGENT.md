# 遠端 Agent 模式：架構評估、安全設計與操作（2026-12-01，分支 `feat/remote-agent`）

讀者：要讓 Windows、Intel Mac 或手機使用完整 VoCare 的組員，以及負責 Agent 主機的人。

## 1. 結論

- **Agent 可以當遠端服務，但不能當「只算 AI 的獨立服務」。** 它直接讀寫部署的 PostgreSQL：網頁的提醒
  （`reminders`、`reminder_series`、`reminder_notifications`）、照片（`memory_moments`），以及自己的 `vocare_agent`
  schema（13 個資料表，強制列層級權限、依 `vocare.senior_id` 隔離長者）。所以**後端與 Agent 必須用同一個資料庫**。
- 因此支援三種部署方式（第 3 節）。各自資料庫加上共用 Agent 的組合**被程式擋下**：Agent 回 412，後端顯示
  `agent_database_mismatch`。否則兩個部署的「長者 1」會共用記憶，Agent 建的提醒也會寫進別的資料庫。
- 只有 Agent 主機需要 AI 模型、衛教語料與雲端金鑰（Groq、Gemini、Anam），組員電腦都不用。

## 2. 現有架構

```
瀏覽器 ──HTTP(S)──> 網頁（Vite）──/api/v1──> FastAPI 後端 ──HTTPS＋服務金鑰＋資料庫身分──> Agent
                                              │                                         │
                                              └──────────── 同一個 PostgreSQL ───────────┘
瀏覽器 ──WebRTC──> Anam（只收朗讀聲音；權杖由 Agent 主機向 Anam 申請，金鑰不離開主機）
```

| 功能 | 走哪裡 | 遠端模式是否支援 |
|---|---|---|
| STT（語音辨識） | 瀏覽器錄音 → 後端 → Agent（Gemini，失敗改本機 Whisper） | 支援 |
| TTS（朗讀）、真人陪伴的嘴型聲音 | Agent 產生 → 後端 → 瀏覽器／Anam | 支援 |
| 長期記憶、CareScore、LinUCB v2／v3 影子、DecisionTrace | Agent，存在同一個資料庫 | 支援（演算法沒有修改） |
| 衛教 RAG | Agent 主機上的語料 | 支援；用哪一份語料由 `/health` 回報 |
| Barge-in 中斷回報 | 瀏覽器 → 後端 → Agent | 支援 |
| 提醒、照片聊天 | Agent 直接讀寫網頁資料表 | **只有同一個資料庫時**才正確，所以有身分檢查 |

## 3. 三種部署方式

| 方式 | 誰適合 | 組員電腦要裝什麼 | 狀態 |
|---|---|---|---|
| A. 本機 | Apple Silicon Mac 自己跑全部 | 全部（`setup-agent.sh`） | 原本就有 |
| B. **主機模式（建議）** | Windows、Intel Mac、手機 | **只要瀏覽器** | 啟動器原本支援 `--public-url`；HTTPS 需搭配 Tailscale 等（5.1） |
| C. 遠端 Agent＋共用資料庫 | 要在自己電腦改後端程式的開發者 | Docker | 本分支新增（5.2） |

瀏覽器只有在 HTTPS 或 localhost 才允許使用麥克風，所以 B 一定要用 HTTPS 網址。

## 4. 安全設計

| 項目 | 做法 |
|---|---|
| 服務身分 | 本機後端用 `VOCARE_AGENT_TOKEN`。遠端後端**一台一把**具名金鑰（`scripts/agent_tokens.py`），檔案只存 SHA-256；Agent 在檔案變動時重新讀取，所以撤銷不必重啟（已實測） |
| HTTPS | 後端拒絕用 http 連非本機的 Agent（`VOCARE_AGENT_ALLOW_HTTP` 只給受信任的內網）；Agent 主機用私人 CA（`scripts/agent_tls.py`）或 Tailscale 的公開憑證；後端以 `VOCARE_AGENT_CA_FILE` 驗證 |
| 資料隔離 | 每個請求帶資料庫身分（叢集識別碼＋資料庫名稱的雜湊，不含名稱或位址）；不同就拒絕（412）。共用 Agent 拒絕以超級使用者或可略過列層級權限的帳號連資料庫 |
| 資料庫不對外 | 啟動器的 PostgreSQL 只聽 127.0.0.1（已實測）。C 的共用資料庫必須是有 TLS 與密碼的受管資料庫（例如 shared-dev 的 Neon），不要把 Agent 主機的資料庫開到網路上 |
| 逾時 | `VOCARE_AGENT_CONNECT_TIMEOUT_SECONDS`（預設 5）、`VOCARE_AGENT_TIMEOUT_SECONDS`（預設 240）；工具請求不自動重試（避免重複執行） |
| 健康檢查 | `GET /api/v1/assistant/status`（需登入）：模式、主機、延遲、是否同一資料庫；`scripts/check_remote_agent.py`、`check-avatar.sh` |
| 錯誤 | 全部是明確錯誤，不用假資料：`agent_unreachable`、`agent_timeout`、`agent_tls_failed`、`agent_auth_failed`、`agent_database_mismatch`、`agent_not_configured`；網頁直接顯示中文原因，AI 以外的功能照常 |
| 展示模式 | `start-integration.sh` 固定開啟展示模式：主機模式下，能連到網頁的每個人都能一鍵登入展示長者與家屬。**主機上只能放示範資料**；要放真實長者資料，必須先關閉展示模式並改用正式帳號（目前啟動器沒有這個選項，屬待辦） |
| Anam 金鑰 | 只放在 Agent 主機。瀏覽器拿到的是 Agent 主機向 Anam 申請的短期 session token（Anam 的 `/v1/auth/session-token`）；組員不需要、也拿不到永久金鑰。陪伴員形象與「只限長者本人、先同意」的規則不變 |

## 5. 操作

### 5.1 主機模式：組員只用瀏覽器（建議）

在 Agent 主機（Apple Silicon Mac）上：

```bash
bash start-integration.sh --local-only --public-url https://<主機>.<tailnet>.ts.net   # 網頁只聽本機
tailscale serve --bg 5173          # 只有你的 tailnet 裝置能連；憑證由 Tailscale 發
```

組員加入同一個 tailnet 後，用瀏覽器開 `https://<主機>.<tailnet>.ts.net`。**`tailscale serve` 這一步沒有在本次驗證中執行**
（它會改變主機的網路設定，需由負責人自己操作）。

### 5.2 遠端 Agent＋共用資料庫：在 Windows 用 Docker 跑自己的後端

前提：後端和 Agent 主機用同一個 PostgreSQL（例如 shared-dev 的 Neon；由維護者執行到 `20261201_0027` 的 migration，
Agent 主機的 `DATABASE_URL` 也指向它），且用非超級使用者的帳號。

Agent 主機：

```bash
python3 scripts/agent_tls.py --name <主機的 Tailscale 名稱或 IP>       # 用 Tailscale 公開憑證時可略過
python3 scripts/agent_tokens.py add <組員電腦名稱>                     # 金鑰只顯示一次，用私人管道交給對方
bash start-integration.sh --share-agent --agent-bind <Tailscale IP> --agent-tls-name <憑證上的名稱>
```

組員（Windows PowerShell 或任何有 Docker 的電腦）：

```powershell
Copy-Item backend/remote-agent.env.example backend/.env   # 填 DATABASE_URL、JWT_SECRET、VOCARE_AGENT_URL、VOCARE_AGENT_TOKEN
# 主機用私人 CA 時：把主機給的 ca.pem 放到 remote-agent/，並在 backend/.env 設 VOCARE_AGENT_CA_FILE=/run/vocare-agent/ca.pem
docker compose -f compose.remote-agent.yaml up --build
python scripts/check_remote_agent.py --url http://localhost:5173
```

撤銷某台：`python3 scripts/agent_tokens.py revoke <名稱>`（下一個請求起生效）。換憑證：`agent_tls.py --renew` 後重啟主機。

## 6. 驗證結果（2026-12-01）

**全部在同一台 Apple Silicon Mac 上模擬**：Agent 主機以 `--share-agent` 聽這台的區網位址（HTTPS、私人 CA）；
另一個後端行程用和 `compose.remote-agent.yaml` 相同的環境變數，模擬 Windows 上的 Docker 後端。

| 項目 | 結果 |
|---|---|
| 模式判定、延遲 | remote，172.20.10.x:5487，約 23 ms |
| 同一資料庫 | 通過 |
| STT、TTS（含雲端 TTS 失敗後自動改本機 Kokoro，記錄中可見） | 通過 |
| 衛教 RAG | 5 個來源（主機有 v7.1）；Groq 偶爾回覆未完成時，系統明確回「這次沒有執行任何操作」，不編造 |
| 長期記憶 | 126 秒後背景整理出「使用者最喜歡喝紅棗茶」等 2 筆（另一次模型把「棗」寫成「棣」，屬模型輸出品質） |
| CareScore、LinUCB、DecisionTrace、Barge-in | 通過 |
| 真人陪伴（Anam） | 預設形象為主機帳號的陪伴員、短期權杖 200；瀏覽器切換到真人陪伴並顯示形象 |
| 瀏覽器：AI 決策分析分頁 | 三個分頁與內容都正常 |
| 沒帶金鑰／金鑰錯誤 | 401 |
| 一般 HTTP、不受信任的憑證 | 連不上（拒絕） |
| 具名後端沒帶或帶錯資料庫身分 | 412 |
| 後端連到另一個資料庫 | 503 `agent_database_mismatch`，對話不會產生任何回覆 |
| 撤銷金鑰 | 下一個請求起 503 `agent_auth_failed`，不必重啟 |
| Agent 連不上 | 503 明確訊息；後端健康檢查與其他功能照常 |
| 資料庫監聽位址 | 只有 127.0.0.1 |

**沒有驗證的**：Windows 實機、Docker（這台 Mac 沒有 Docker）、Intel Mac、`tailscale serve` 主機模式、手機瀏覽器的麥克風、
用 Neon 當共用資料庫。這些在實機驗證前都只能算「設計上支援」。

## 7. 限制與待決定

- Agent 主機必須是 Apple Silicon Mac（本機語音備援用 MLX）。
- 共用 Agent 的回覆速度受主機負載影響；同時多人使用沒有做壓力測試。
- 衛教語料授權：見 `agent-patches/runtime/data/rag/README.md`。repo 只附政府開放授權的 11 篇；完整 v7.1 只放在 Agent 主機。
