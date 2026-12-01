# 真人陪伴（Anam）安裝、初始化與健康檢查

讀者：clone 這個 repository 的組員。照著做完，長者首頁的「真人陪伴」就會和開發機一樣出現並跟著回覆說話。

**先選模式**（詳見 [REMOTE_AGENT.md](REMOTE_AGENT.md)）：

| 你的電腦 | 用哪個模式 | 要做什麼 |
|---|---|---|
| Windows、Intel Mac、手機、平板 | **主機模式**：用瀏覽器開 Agent 主機的 HTTPS 網址 | 什麼都不用裝；真人陪伴、語音、記憶都由主機提供 |
| 在自己電腦改後端程式的開發者（任何平台） | **遠端 Agent**：`compose.remote-agent.yaml` | 裝 Docker；向主機負責人拿服務金鑰；資料庫必須和主機相同 |
| Apple Silicon Mac，想完全在自己電腦跑 | **本機模式**：本文件下面的步驟 | `setup-agent.sh`（需要自己的 Groq／Anam 金鑰） |

主機模式與遠端 Agent 模式下，**Anam 金鑰只放在 Agent 主機**：瀏覽器拿到的是主機向 Anam 申請的短期連線權杖，
組員不需要、也看不到永久金鑰；看到的陪伴員就是主機帳號的那一位，「只限長者本人、先同意」的規則不變。


## 為什麼之前 clone 下來看不到真人

在 2026-12-01 逐項檢查過，原因有六個，前三個任何一個都會讓首頁出現「這台電腦沒有設定真人陪伴服務，先使用卡通陪伴」：

| # | 原因 | 修正 |
|---|---|---|
| 1 | **Agent 不在 repo 裡能直接跑的位置。** 真人陪伴由 Agent（原「語音模型」專案）提供，那個專案沒有放進 git；repo 只有原始碼快照 `agent-patches/runtime`，沒有 Python 環境、沒有安裝流程。用 Docker 的 `start-local.sh` 啟動時根本沒有 Agent（`VOCARE_ASSISTANT_PROVIDER=openai`）。 | `bash setup-agent.sh` 把快照準備成可執行的 Agent |
| 2 | **啟動器寫死路徑。** `start-integration.sh` 只找 `<repo 上兩層>/語音模型`，只有開發機的資料夾排法符合，其他位置一律「找不到語音專案」。 | 改成依序找 `VOCARE_VOICE_PROJECT` → `../../語音模型` → repo 內的 `agent-patches/runtime` |
| 3 | **金鑰只在開發機。** `ANAM_API_KEY` 只寫在開發機的 `語音模型/.env`（不進 git，這是對的），範本 `.env.example` 也沒有這一項，組員不知道要填。 | 範本已加入；`setup-agent.sh` 會用不顯示的輸入詢問並寫入 `agent-patches/runtime/.env` |
| 4 | **預設的「VoCare 陪伴員」是開發機 Anam 帳號自己建立的形象**（`17eb41c9…`，由 AI 產生的照片建立，不是真人照片）。Anam 只讓建立它的帳號使用。 | 要看到同一個人：使用**同一個 Anam 帳號**的金鑰（由專案負責人私下提供，不可放進 git、聊天或 issue）。用自己的 Anam 帳號金鑰也能用，但會顯示那個帳號自己建立的形象；沒有的話是 Anam 內建形象（預設「女生・橘色毛衣」），由 Anam 提供、在其服務中使用 |
| 5 | **衛教索引與模型不在快照裡。** 快照的 `.gitignore` 排除了整個 `data/`，Agent 一回答健康問題就找不到索引；Whisper、Kokoro、E5、reranker 模型只存在開發機的快取。 | 模型由 `setup-agent.sh` 下載並實際試跑。衛教語料：正式版 v7.1 有 51 篇（臺中榮總）未經授權不可散布，repo 只附政府開放授權的 11 篇與其索引（授權子集，不是論文評估的語料）；要完整語料請用主機或遠端模式（`agent-patches/runtime/data/rag/README.md`） |
| 6 | **平台限制。** 本機語音（MLX Whisper、Kokoro）只能在 Apple Silicon 的 Mac 執行；啟動器也是 macOS 版（Homebrew 的 PostgreSQL 17）。 | Windows／Intel Mac 無法執行 Agent 與真人陪伴，請改用 Docker 版看其他功能（見 README） |

不是原因的項目（都檢查過）：Anam 瀏覽器 SDK（`frontend/public/vendor/anam/anam.js`，MIT）已在 repo 裡；repo 沒有使用 Git LFS；
資料庫由啟動器自動建立並建立展示帳號，不需要開發機的資料庫；前端的 `LIVE_PAUSED_ON_DEV_SERVER` 是 `false`，開發伺服器也會連線。

## 本機模式

### 需要什麼

- Apple Silicon（M1 以後）的 Mac，macOS 14 以上，可用空間約 15 GB（套件約 6 GB、模型約 4.5 GB）。
- Homebrew：`brew install python@3.12 postgresql@17 node@22 ffmpeg`
- 金鑰（向專案負責人索取，或自己申請）：
  - `GROQ_API_KEY`（必填）：規劃與回覆。
  - `GEMINI_API_KEY`（選填）：雲端語音辨識與朗讀；沒填或額度用完時自動改用本機 Whisper／Kokoro。
  - `ANAM_API_KEY`（真人陪伴必填）：見上表第 4 點。

### 安裝（第一次，約 15–30 分鐘，視網路而定）

```bash
git clone --branch demo/vocare-final https://github.com/411277037-37/Vocare.git
cd Vocare
bash setup-agent.sh
```

`setup-agent.sh` 依序：

1. 檢查 Mac 晶片、Python 3.12、PostgreSQL 17、npm、ffmpeg。
2. 建立 `agent-patches/runtime/.venv-companion`，安裝固定版本的 Agent、整合與後端套件（有 `uv` 時用 `uv`，否則用 pip）。
3. 詢問三把金鑰（輸入時不顯示），寫入 `agent-patches/runtime/.env`（權限 600，已被 git 忽略）。填了 Gemini 就把語音設成 `gemini`。
4. 向 Groq、Gemini、Anam 各發一個唯讀請求，確認金鑰有效（只顯示狀態碼，不顯示金鑰）。
5. 下載並試跑模型：檢索一次衛教問題、用 Kokoro 念一句、再用 Whisper 聽回來；若有 Anam 金鑰，回報會看到開發機的陪伴員還是 Anam 內建形象。

只想看缺什麼、不改任何東西：`bash setup-agent.sh --check`。不想互動（例如 CI）：先設好環境變數再 `bash setup-agent.sh --non-interactive`。

### 啟動

```bash
bash start-integration.sh            # 第一次會安裝前端套件、建立本機 PostgreSQL 與展示帳號
```

開終端機印出的網址（預設 http://localhost:5173），登入頁選「進入展示模式：長者」。
長者首頁的「卡通陪伴／真人陪伴」選「真人陪伴」，第一次會說明會傳什麼給 Anam，同意後開始說話即可。

### 健康檢查

整合版啟動後，另開一個終端機：

```bash
bash check-avatar.sh                         # 網址不是 5173 時加 --url http://127.0.0.1:<port>
```

它用展示長者登入，經過和瀏覽器相同的路徑檢查：網頁、Anam SDK、後端 → Agent 的形象設定、金鑰是否設定、預設形象是誰、
形象靜態圖、Anam 連線權杖。不會串流影像，所以不消耗 Anam 分鐘數。加 `--speak` 會再實際對話一輪並取得嘴型用的聲音
（會寫入一筆對話，請只在測試資料上用）。

## 常見問題

| 看到 | 原因與處理 |
|---|---|
| 「連不上遠端 AI 服務」「AI 服務拒絕這台伺服器的服務金鑰」「AI 服務使用的是另一個資料庫」 | 遠端模式的明確錯誤，原因與處理見 [REMOTE_AGENT.md](REMOTE_AGENT.md) 第 4 節；`python3 scripts/check_remote_agent.py` 會指出是哪一段 |
| 「這台電腦沒有設定真人陪伴服務，先使用卡通陪伴」 | `check-avatar.sh` 會指出是哪一段：Agent 沒啟動、用了 Docker 版、或 `ANAM_API_KEY` 沒填。改了 `.env` 要重新啟動整合版。 |
| 有真人但不是開發機那位 | 金鑰不是同一個 Anam 帳號的（上表第 4 點）。 |
| 「Anam 沒有開始連線（429）」 | Anam 分鐘數用完。對話不會中斷，改由這台電腦朗讀。 |
| 形象出現但沒聲音或嘴不動 | 看 `.integration/runtime.log` 有沒有 `Cloud TTS failed`（會自動改用本機 Kokoro）或 `Anam speech synthesis failed`。 |
| 學校或公司網路連不上 | Anam 需要連到 `api.anam.ai` 與 `wss://*.anam.ai`；換網路或用手機熱點。 |
| `setup-agent.sh` 說不是 Apple Silicon | 這台電腦不能跑 Agent；用 Docker 版看其他功能。 |

## 隱私與不能提交的東西

- 送到 Anam 的只有每則回覆的朗讀聲音（16 kHz）；文字、照片、錄音和記憶都不會送出。照片聊天不使用形象。
- 金鑰只放在 `agent-patches/runtime/.env`（或開發機的 `語音模型/.env`）。不要提交 `.env`、不要貼到聊天或 issue。
- `agent-patches/runtime/data/` 只有衛教語料會進 git；形象靜態圖快取（`data/integration-anam/`）、錄音、模型都被忽略。
- 不要把真實使用者或家人的照片上傳成 Anam 形象。
