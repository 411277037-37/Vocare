# VoCare 語音與網頁整合（本機）

新版網頁沿用既有 FastAPI、帳號與 PostgreSQL；AI 陪伴改由「語音模型」專案的完整 Agent 處理。安全閘門、規劃器、記憶、健康檢索與回覆檢查沿用原流程，沒有改動規劃器提示詞。

## 啟動

開發機已有原本的「語音模型」資料夾與 `.venv-companion`；其他 Apple Silicon Mac 先執行一次 `bash setup-agent.sh`，
把 repo 內的 Agent（`agent-patches/runtime`）準備好（詳見 [docs/AVATAR_SETUP.md](docs/AVATAR_SETUP.md)）。之後兩者都是：

```bash
bash start-integration.sh
```

啟動器依序使用 `--voice-project`、環境變數 `VOCARE_VOICE_PROJECT`、`../../語音模型`（開發機）、`agent-patches/runtime`（組員），
並在畫面印出實際使用的 Agent 位置。

啟動程式會建立專用的本機 PostgreSQL、執行 migration、準備展示帳號，再啟動語音服務、FastAPI 與前端。缺少前端或後端依賴時會先安裝。預設網頁連接埠為 5173；若被使用會選用鄰近的空閒連接埠，請開啟終端機印出的網址。

在登入頁選「進入展示模式：長者」即可測試；家屬展示帳號可以讀取同一份提醒。按 Ctrl+C 停止這次啟動的服務，資料會保留，下次啟動不會重設。

只檢查環境、不啟動服務：

```bash
bash start-integration.sh --check
```

若要指定別的 Agent 資料夾：

```bash
bash start-integration.sh --voice-project /完整路徑/語音模型
```

Agent 資料夾的 `.env`（開發機是 `語音模型/.env`，組員是 `agent-patches/runtime/.env`）負責 `GROQ_API_KEY`、`GEMINI_API_KEY`、`ANAM_API_KEY`，不必把金鑰填進網頁。

`agent-patches/runtime` 是和網頁配套的完整 Agent 原始碼，`setup-agent.sh` 會把它準備成可執行；舊補丁檔只保留作為歷史，不要再套用。原本 Docker 的 `start-local.sh` 保留既有啟動方式；要使用這次的 Mac 語音整合，請使用 `start-integration.sh`。

## 已接上的操作

- 網頁輸入文字，呼叫原本完整 Agent，顯示回覆與實際檢索來源。
- 網頁錄音，上傳到 Mac 的 MLX Whisper 辨識。語音對話像通話：說完停頓約 1.3 秒自動辨識並送出，回覆唸完後自動再聽下一句；10 秒沒有說話就停止聆聽，不上傳。語音送出的句子帶 `confirm_reminders`：要建立或修改提醒時 Agent 只回「要幫您設定這個提醒嗎？我聽到的是：「…」」（狀態 `needs_confirmation`，不寫入、不進對話歷史），長者說「好」或按「好，就這樣」後，網頁用新的請求識別碼重送同一句才執行；取消提醒仍由 Agent 問「確定」。打字送出的句子照舊直接執行。緊急回覆後不再自動聆聽。
- 回覆由原本 Kokoro 產生 WAV，網頁播放；再次錄音或關閉對話會停止播放。
- 透過原本提醒解析器建立、查詢、修改、確認取消提醒，直接操作網頁的 PostgreSQL 提醒資料表。
- 每日／每週提醒會在 PostgreSQL 保留週期，沿用 FastAPI 排程掃描產生後續提醒。
- 長者端與家屬端共用同一份提醒；Agent 不另建立一套 SQLite 提醒。
- 個人記憶的查看、修正、刪除與暫停保存，可由「設定與隱私」裡的「查看個人記憶」開啟。
- 長者首頁可以在「卡通陪伴」和「真人陪伴」之間切換（預設卡通陪伴，選擇記在這台瀏覽器）。真人陪伴是 Anam 雲端的「VoCare 陪伴員」（AI 形象，不是真人或家人），第一次開啟會先說明：需要網路；每則回覆的朗讀聲音會傳到 Anam 產生嘴型，文字、照片和錄音不會傳出。打開語音對話時才連線（實測約 4 秒），關掉對話就斷線；連不上時改用這台電腦朗讀。Anam 金鑰放在 Agent 資料夾的 `.env`，不進 git；組員設定方式見 [docs/AVATAR_SETUP.md](docs/AVATAR_SETUP.md)。SDK 是 `frontend/public/vendor/anam/`（@anam-ai/js-sdk 4.27.1，MIT）。照片聊天不使用形象。
- 家屬端「健康與用藥」有一區「對話中提到的身體與心情」，列出最近 30 天 Agent 從長者對話整理出的摘要（分類、內容、狀態、時間），不是對話全文。家屬要有「健康」授權才看得到，每次查看都寫進長者看得到的存取紀錄（「對話中的身體與心情」）。長者刪除那筆記憶，這裡也會一起消失；已改時間或取消的預約不會列出。長者的「查看個人記憶」裡有說明哪些內容家人看得到。
- 回憶時光的照片聊天：長者在「瀏覽回憶」按目前照片說明下方的「和 VoCare 聊這張照片」，就會以這張照片開啟對話。Agent 只拿到標題、描述、日期和上傳者，看不到照片本身。家屬寫的描述會被當成背景註記，不會說成長者說過的話；長者自己寫的描述則當成本人的故事。每張照片有自己的對話前文，不和一般聊天混在一起。照片聊天裡講到的往事，以及提到照片的記憶，會連到那張照片；聊別張照片時不會拿出來用。回覆途中如果照片的標題或描述被修改，這次回覆不保存，並請長者再說一次。家屬帳號不能使用照片聊天。
- 相同請求識別碼不會重複執行工具；連線中斷時可查詢原結果，不自動重送。
- 還沒呼叫任何工具就失敗的一輪（例如規劃模型的回應被退回），會回「這次沒有執行任何操作，請再說一次」，打字的原句會留在輸入框，按一次「確認送出」即可重送（語音對話則直接再說一次）；已經呼叫過工具才失敗的一輪，仍標為未確認，只能查詢原結果。

## 資料位置與帳號隔離

新整合的對話、記憶、健康觀察、個人化狀態與決策紀錄都存入同一個 PostgreSQL 的 `vocare_agent` schema。每個長者帳號分開保存，並由 PostgreSQL 強制列層級權限（RLS）隔離。對話、音訊與個人記憶 API 僅供長者本人使用；家屬仍沿用原本授權機制讀取提醒與照護資料。

本機啟動資料位於專案的 `.integration/`，包含 PostgreSQL 資料、僅供本機的隨機憑證與執行紀錄，已排除於 Git。此啟動器使用專用本機資料庫，不讀寫 shared-dev 或 production 資料庫。

舊語音專案的 SQLite 個人紀錄保留原地，沒有自動匯入或指派到展示帳號。原本的語音／文字 CLI 入口也維持既有資料設定。衛教檢索索引仍使用原專案的唯讀 SQLite 索引，這是參考資料，不是另建的使用者資料庫。

## 現有功能邊界

這版網頁使用分段錄音與完整回覆，原生 CLI 的即時 VAD、逐段串流與自動插話仍保留在原入口。網頁的語音喚醒沿用既有瀏覽器功能；主要對話辨識與回覆朗讀已改用 Whisper／Kokoro。用藥與行程的到期通知保留既有通知流程。

藥袋辨識仍需要另外提供 OpenAI 設定；實際註冊寄信仍需要 SMTP 設定。這些既有功能不會改走 Groq Agent，也不會因為啟動本機整合而自動送出影像或信件。

## 開發接點

- `backend/app/main.py`：既有登入與權限檢查，以及 Agent、錄音、朗讀、結果查詢、記憶管理 API。
- `backend/app/agent_client.py`：FastAPI 呼叫本機模型服務，使用僅後端可取得的服務憑證，不自動重試工具請求。
- `backend/alembic/versions/20261116_0019_agent_integration.py`：Agent PostgreSQL schema、帳號隔離與提醒週期 migration。
- `backend/alembic/versions/20261117_0020_agent_photo_chat.py`：對話紀錄加上照片編號，讓每張照片有自己的對話前文。
- `backend/alembic/versions/20261117_0021_conversation_health_access.py`：家屬查看「對話中提到的身體與心情」時寫入存取紀錄。
- `frontend/app/agent-voice-dialog.tsx`：錄音、文字確認、對話、來源、朗讀與未確認結果查詢。
- `frontend/app/agent-memory-dialog.tsx`：本人記憶管理。
- 原語音專案 `app/integration/`：模型服務與 PostgreSQL 儲存介接，重用既有 Agent 與 STT／TTS。照片聊天的欄位對應在 `app/integration/photos.py`。

兩份 Python 專案都有 `app` 套件，所以使用分開的程序與工作目錄，透過本機 HTTP 通訊。
