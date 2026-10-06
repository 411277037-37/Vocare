# VoCare 本機整合版 v1.3.0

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

## 團隊共用 development database（選用）

本機 Docker PostgreSQL 仍是預設且最安全的開發方式。需要共用開發資料時，先向專案負責人取得 **shared-dev 專用**的資料庫角色、連線字串與 JWT secret；不要使用 production 憑證，也不要把任何 connection string 貼到 issue、聊天、log 或 Git。

在 `backend/.env` 設定 `APP_ENV=shared-dev`、`DATABASE_URL` 與必要的後端 Secret。該檔案已被 Git 忽略。Neon runtime URL 可使用 pooled endpoint；只有獲授權執行 migration 的維護者才設定 direct/unpooled `MIGRATION_DATABASE_URL`。未設定後者時 Alembic維持沿用 `DATABASE_URL` 的相容行為。

在 `backend` 目錄執行下列唯讀檢查；它只做連線、`SELECT 1`、Alembic revision 與必要資料表檢查，不會 seed 或修改資料：

```bash
python scripts/verify_shared_database.py
```

shared-dev 禁止 `seed_demo.py`、`ensure_demo.py`、`reset-demo` 與 `verify_local_stack.py` 等會建立、清除或寫入展示資料的工具。測試仍只能指向名稱以 `_test` 結尾的隔離資料庫。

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

沒有新增業務稽核或 Session 系統；DataAccessLog 與照護資料不會自動清除。目前唯一 migration head 為 `20261004_0016`。

## 第九階段：正式環境準備

[Production Readiness、Secrets 與 Release／Rollback 文件](backend/docs/PRODUCTION_READINESS.md)。本階段僅驗證與產生計畫，不部署；正式設定模板為專案根目錄的 `.env.production.example`，不可填入真實 Secret 後提交。
