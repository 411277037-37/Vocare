# VoCare 本機整合版 v1.3.0

## Demo 整合版（`demo/vocare-final`，2026-12-01）— 組員從這裡開始

這個分支是專題展示與組員 clone 的標準版本：網頁（長者端、家屬照護中心、快照、Apple 健康同步、每日生活回報、用藥提醒）、
完整 Agent（長期記憶與四層期限、記憶驅動主動關懷與 CareScore、LinUCB v2 正式＋v3 影子、AI 決策分析與 DecisionTrace、
衛教 RAG 與安全決策、本機語音備援、Barge-in、繁體整理）與真人陪伴（Anam）。

**需要 Apple Silicon 的 Mac**（本機語音用 Apple MLX）。Windows／Intel 電腦請用下方 Docker 版，沒有 Agent 與真人陪伴。

```bash
brew install python@3.12 postgresql@17 node@22 ffmpeg   # 一次
git clone --branch demo/vocare-final https://github.com/411277037-37/Vocare.git
cd Vocare
bash setup-agent.sh          # 一次：Agent 的 Python 環境、套件、金鑰（不顯示輸入）、模型下載與試跑
bash start-integration.sh    # 每次：PostgreSQL、Agent、FastAPI、網頁；開它印出的網址
bash check-avatar.sh         # 另開終端機：檢查真人陪伴整條路徑
```

- 金鑰：`GROQ_API_KEY` 必填；`GEMINI_API_KEY` 選填（雲端語音，失敗時自動改用本機）；`ANAM_API_KEY` 真人陪伴必填。
  要看到和開發機相同的「VoCare 陪伴員」，必須用同一個 Anam 帳號的金鑰，向專案負責人私下索取。金鑰只寫在被 git 忽略的
  `agent-patches/runtime/.env`，不要提交或貼到任何地方。
- 登入頁選「進入展示模式：長者」或「家屬」。資料存在本機 `.integration/`（被 git 忽略），停止後保留。
- 文件：[docs/AVATAR_SETUP.md](docs/AVATAR_SETUP.md)（真人陪伴安裝與排錯）、[docs/DEMO_CHECKLIST.md](docs/DEMO_CHECKLIST.md)（展示流程與實測結果）、
  [docs/MEMORY_ADAPTIVE_CARE.md](docs/MEMORY_ADAPTIVE_CARE.md)（記憶驅動自適應關懷）、[docs/ADAPTIVE_CARE_OPERATIONS.md](docs/ADAPTIVE_CARE_OPERATIONS.md)（備份與回復）、
  [INTEGRATION.md](INTEGRATION.md)（網頁與 Agent 的接點）。
- 開發機（已有原本的「語音模型」資料夾）照舊執行 `bash start-integration.sh`，會優先使用那個資料夾；
  `python3 scripts/verify_agent_snapshot.py --agent ../語音模型` 可確認它和 repo 內的 Agent 程式相同。

## 人體感知、人物追蹤與自走車控制模擬（交接與 LiDAR 融合前導）

本分支已納入 `fall-detection/` 視覺感知後端（含訓練完成的 YOLO 權重 `fall-detection/runs/detect/fall_train2/weights/best.pt`，約 6 MB，已隨 Git 同步，**無須另外傳送模型檔**）與獨立網頁 `/human-perception`，共用既有的 YOLO + MediaPipe Pose 單例模型，保留原有跌倒偵測功能。

### 1. 安裝與啟動（另一台電腦）

1. 啟動人體感知與跌倒偵測後端（需 Python 3.11，監聽 `http://127.0.0.1:5001`）：

```bash
cd fall-detection
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env          # 已預設本機 CORS（localhost:5173），請勿提交 .env
.venv/bin/python backend/app.py
```

2. 另開終端機啟動 VoCare 前端（只需要測 `/human-perception` 時可直接啟動前端，不必先設定 AI 金鑰）：

```bash
cd frontend
npm ci
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

> 若同時需要完整 VoCare 長者端／家屬端（含 PostgreSQL 與 AI 陪伴），改執行根目錄 `bash start-integration.sh` 即可。

### 2. 開啟測試頁面

- **獨立人體感知與自走車模擬頁**：http://localhost:5173/human-perception
  - 提供「啟動攝影機／停止攝影機／切換攝影機」與「鏡像顯示（同步座標）」切換。
  - 即時疊加水平三區（左側／中央／右側）、33 點人體骨架、多人 Bounding Box、鎖定主目標與中心點座標。
  - 內建「虛擬自走車控制模擬」：支援主目標鎖定、多人防跳轉、EMA 座標平滑、轉向死區與遲滯防抖動、無人／資料過期／斷線即時 `STOP`。
  - 僅模擬轉向（`linear_x = 0`），不以人物框大小推算距離，待後續整合 LiDAR 距離與安全停靠機制。
- **家屬端安全與跌倒偵測頁**：http://localhost:5173 → 家屬端 →「安全與跌倒偵測」。

### 3. 模組與 ROS 2 / Raspberry Pi 交接介面

- 前端純邏輯模組位於 `frontend/app/human-perception/`（`types.ts`、`geometry.ts`、`camera.ts`、`overlay.ts`、`client.ts`、`tracking-controller.ts`、`robot-simulator.tsx`）。
- 已預留 `PerceptionPositionPublisher`（`vocare.human_perception.v1`）與 `RoverControlCommandPublisher`（`vocare.rover_control_cmd.v1`，含 `angular_z` 與固定為 `0` 的 `linear_x`），後續可直接接上 Raspberry Pi／ROS 2 橋接與 LiDAR 融合模組，不需更動現有感測與 UI 程式碼。

### 4. 驗證測試

```bash
# 跌倒偵測與人體感知後端測試（確認未破壞跌倒偵測）
cd fall-detection && .venv/bin/python -m unittest discover -v

# 前端型別、Lint 與追蹤／感知單元測試
cd frontend
npm run typecheck
npm run lint
node --experimental-strip-types --test tests/human-perception.test.mjs tests/tracking-controller.test.mjs tests/family-fall-detection.test.mjs
```


## 原語音系統整合（2026-11-16）

已加入 Mac 本機 Agent、Whisper、Kokoro 與 PostgreSQL 整合。請依 [INTEGRATION.md](INTEGRATION.md) 執行 `bash start-integration.sh`。原本 Docker／OpenAI 啟動方式保留於下方。

本版保留原有老人端、家屬端、資料同步與所有功能，重新依長者常用頻率排列，並新增常駐語音入口、大型求助流程、用藥建立與真實 AI 藥袋拍照辨識。

這個資料夾包含已串接的 VoCare 前端、FastAPI 後端與 PostgreSQL。本版只在自己的電腦執行，不會把後端或資料庫公開到網路，也不會更新原本的 ChatGPT Sites 公開網址。

## 需要先安裝

- Docker Desktop
- Git
- macOS、Linux，或 Windows 的 WSL／Git Bash

## 取得專案

```bash
git clone https://github.com/411277037-37/Vocare.git
cd Vocare
```

私人 repository 需先取得存取權限。組員應從預設的 `main` 開始，不要直接從舊 feature branch 開發。

## 啟動

第一次使用先建立本機設定檔：

```bash
cp .env.example .env
```

使用純文字編輯器打開 `.env`，將自己的 OpenAI API Key 填在：

```env
OPENAI_API_KEY=你的_API_Key
```

`.env.example` 已包含只供本機展示使用的 `JWT_SECRET`、`DEMO_MODE=true` 與台北時區。公開範例密鑰僅供 loopback 與合成資料展示，production 會拒絕此值；即使關閉 Demo 也不可沿用。共享環境或真實資料請使用獨立隨機密鑰；正式部署依 `.env.production.example` 與 production 文件使用 Secret file，不要提交密鑰或真實 `.env`。API Key 只由本機 FastAPI 後端讀取，不會放入前端；若暫時不設定，除 AI 對話與藥袋辨識外的功能仍可使用。

接著在終端機進入此資料夾後執行：

```bash
chmod +x start-local.sh stop-local.sh verify-local.sh reset-demo.sh
./start-local.sh
```

若尚未建立 `.env`，`start-local.sh` 會自動由 `.env.example` 複製。Windows PowerShell 可使用：

```powershell
Copy-Item .env.example .env
docker compose -f compose.local.yaml up --build
```

第一次啟動需要下載映像與安裝前端套件，會比之後久。看到前端與後端都完成啟動後，開啟：

- VoCare 本機前端：http://localhost:5173
- FastAPI 文件：http://localhost:8000/docs
- 後端就緒檢查：http://localhost:8000/health/ready

畫面進入「更多功能」後會顯示「本機後端已連線・兩端資料已同步」。

## 啟用本機 OCR 文件辨識與辨識歷史（選用）

`start-local.sh` 啟動的是標準映像，不含 PaddleOCR，也未開啟文件辨識，因此拍照辨識、人工核對、正式儲存與辨識歷史不會出現。要使用真正的 PP-OCRv5 Mobile 辨識：

```bash
./start-ocr-local.sh        # 前端 http://localhost:5174，後端 http://127.0.0.1:8100
docker compose -f compose.ocr.yaml down   # 停止（保留資料）
```

- 模型權重不在 Git 中。請把官方 `PP-OCRv5_mobile_det`、`PP-OCRv5_mobile_rec` 推論模型（各含 `inference.json`、`inference.pdiparams`、`inference.yml`）放在 `backend/experiments/medication_ocr/common/artifacts/models/official_models/`，或以 `VOCARE_OCR_MODEL_DIR` 指定資料夾。啟動前會以 `backend/experiments/medication_ocr/MODELS.SHA256SUMS` 驗證，不一致就不啟動，不會改用其他模型或假資料。
- 使用獨立的專案名稱、連接埠、資料卷與映像名稱（`vocare-ocr-local`），不會沿用其他資料夾 `compose.local.yaml` 的資料庫或映像。
- 第一次建置會從 PyPI 安裝 `backend/experiments/medication_ocr/common/requirements.txt` 指定版本的 PaddlePaddle 與 PaddleOCR，需要數分鐘。

## 團隊共用 development database（選用）

本機 Docker PostgreSQL 仍是預設且最安全的開發方式。需要共用開發資料時，向專案負責人取得 `vocare_app` 使用的 **Neon runtime pooled `DATABASE_URL`**。`vocare_app` 是 backend 連 PostgreSQL 的帳號，不是 VoCare 網頁登入帳號；一般組員不應取得 `neondb_owner` 或 migration URL。

新組員使用下列流程；設定程式會隱藏輸入、產生每台電腦自己的安全 `JWT_SECRET`，並保留既有 OpenAI、SMTP 等本機設定：

```bash
git switch main
git fetch origin
git pull --ff-only origin main
git status
git switch -c feature/功能名稱
./setup-shared-dev.sh
./start-shared-dev.sh
```

`setup-shared-dev.sh` 只建立或更新被 Git 忽略的 `backend/.env`，不執行 migration、seed 或 reset。`start-shared-dev.sh` 不啟動本機 PostgreSQL，會先執行唯讀的連線與 schema 驗證，再啟動 frontend 與 backend。結束時執行 `./stop-shared-dev.sh`。

必要 Secret 只有專案負責人提供的 runtime `DATABASE_URL`；JWT 由每台電腦自行產生。若要測試 AI 或寄信功能，再個別向負責人取得開發用 `OPENAI_API_KEY` 或 SMTP 憑證並填入 `backend/.env`，不可共用 production Secret。

所有組員連到同一個 Neon shared-dev，因此 A 電腦建立的 VoCare 測試帳號可在 B 電腦登入。每台電腦可以有不同的 `JWT_SECRET`；這會使其他電腦簽發的既有登入 Token 失效，但不影響資料庫帳號。shared-dev 只放測試或合成資料，禁止放真人個資或醫療資料。

絕對不要把 `DATABASE_URL`、JWT、API Key、`.env` 貼到 issue、聊天、log 或 GitHub。只有 migration 維護者才可在 `backend/.env` 手動保留 direct/unpooled `MIGRATION_DATABASE_URL`；一般組員的設定程式不會建立它。shared-dev 也禁止 `seed_demo.py`、`ensure_demo.py`、`reset-demo` 與 `verify_local_stack.py` 等寫入式工具。測試仍只能指向名稱以 `_test` 結尾的隔離資料庫。

## 展示帳號

開啟 `DEMO_MODE=true` 後，登入畫面會顯示長者與家屬的「進入展示模式」按鈕：

| 身分 | Email | 密碼 |
|---|---|---|
| 長者 | `senior@vocare.demo` | `SeniorDemo123!` |
| 家屬 | `family@vocare.demo` | `FamilyDemo123!` |

## 已串接的操作

- 陪伴首頁保留機器人表情，可點擊說話或開啟「嗨 VoCare」語音喚醒；一般聊天會透過真實 AI 回應並念出答覆
- 可用語音開啟打電話、用藥設定與求助流程，重要操作會再次確認
- 用藥資料可由長者或家屬手動建立
- 藥袋拍照透過 OpenAI Responses API 的視覺辨識與結構化輸出預填資料
- AI 辨識後必須由人核對藥名、劑量與時間，確認後才會寫入 PostgreSQL
- 藥袋照片只用於當次辨識，VoCare 不會把照片寫入資料庫
- AI 陪伴對話不會寫入 VoCare 資料庫；對話與藥袋影像都會透過本機後端送到已設定的 OpenAI API
- 到點時顯示大型用藥提醒，同時以語音念出，可選擇已服用、30 分鐘後提醒或略過
- 「我需要幫助」可分流到 119、身體不適確認、聯絡家人或取消
- 長者側邊選單依「今日總覽→家人聯絡→行程與提醒→安全與求助→機器人與裝置→設定與隱私」排列
- 讀取、新增與完成提醒
- 讀取今日用藥，確認服用、稍後提醒與略過
- 儲存喝水、吃飯、睡眠與身體狀態
- 儲存平安回報
- 家屬端讀取今日摘要
- 老人端新增提醒後，照顧端立即讀取並顯示待完成行程
- 老人端的提醒完成、用藥、生活回報和平安回報同步到照顧端
- 照顧端開啟期間每 5 秒自動同步，切回分頁或進入照顧端時也會立即更新
- 老人端與照顧端留言寫入後端並雙向同步
- 重新整理頁面後從 PostgreSQL 重新讀取資料

## 藥袋拍照注意事項

- 請拍完整、平整、光線充足的藥袋，並避免反光。
- AI 只擷取畫面上可讀取的文字，不推測疾病、補服方式或自行調藥。
- 若藥袋只寫「每日三次」或「飯後」而沒有固定時間，系統會請使用者自行確認提醒時間。
- 建立提醒前務必對照藥袋；有疑問時請詢問醫師或藥師。

## 驗證真的有連接

系統啟動後，另外開一個終端機執行：

```bash
./verify-local.sh
```

驗證會實際登入長者與家屬帳號，由老人端新增提醒，再以照顧端帳號立即讀取；同時更新服藥、生活狀態及平安回報，重啟測試用 FastAPI 後再讀回同一筆資料。看到 `"status": "passed"` 代表兩端同步、HTTP 與 PostgreSQL 持久化都成功。

## 停止與資料保存

```bash
./stop-local.sh
```

停止後 PostgreSQL 資料仍保留在 Docker volume，下次啟動不會清空。若只想把展示資料重設成初始狀態，可在系統啟動期間執行：

```bash
./reset-demo.sh
```

不要使用 `docker compose down -v`，除非確定要刪除整個本機資料庫。

## 維運、備份與可觀測性（第八階段）

參閱 [完整維運文件](backend/docs/OPERATIONS_OBSERVABILITY.md)：手動 PostgreSQL custom-format 備份、manifest/checksum、隔離還原演練、opt-in 自動備份、保留政策 dry-run、Request ID、live/ready、受保護 metrics 與安全暫存清理。

沒有新增業務稽核或 Session 系統；DataAccessLog 與照護資料不會自動清除。目前唯一 migration head 為 `20261117_0021`。

## 第九階段：正式環境準備

[Production Readiness、Secrets 與 Release／Rollback 文件](backend/docs/PRODUCTION_READINESS.md)。本階段僅驗證與產生計畫，不部署；正式設定模板為專案根目錄的 `.env.production.example`，不可填入真實 Secret 後提交。
