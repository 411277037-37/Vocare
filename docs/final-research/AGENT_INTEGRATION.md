# AI Agent 整合流程

讀者：專題組員、指導老師、評審。本章依**正式程式碼**整理一句話進入系統後實際的執行順序，並用真實模型逐案記錄。

## 1. 架構

![AI Agent 架構](figures/agent_architecture.png)

| 元件 | 實作 | 位置 |
|---|---|---|
| 語音輸入 | 網頁錄音 → STT：MLX Whisper（本機）或 Gemini（`speech_provider_mode`） | `app/reminiscence/runtime.py`、`app/stt/` |
| 帳號識別 | 網頁後端 FastAPI 驗證登入，代理到 Agent；Agent 依長者帳號開各自的工作階段與資料（PostgreSQL，每位長者 FORCE RLS） | `backend/app/`、`agent-patches/runtime/app/integration/` |
| 規劃 | 規則安全閘 → 統一規劃器（Groq `gpt-oss-20b`，一次呼叫同時做 LLM 安全判斷、路由 `chat／health_education／health_state／action`、能力選擇 `use_memory／use_rag／use_health_state／tool`） | `app/agent/unified_planner.py`、`decision.py` |
| 執行 | `AgentExecutor`：安全狀態、策略回饋、CareScore、LinUCB、並行的記憶／RAG／健康／工具、回覆生成與檢查 | `app/agent/executor.py` |
| 回覆生成 | Groq `gpt-oss-20b`；衛教回答另經 GroundingCheck，聊天回覆經 ChatAdviceCheck（`qwen3.8-27b`） | `app/rag/grounding.py` |
| 語音輸出 | Gemini TTS 或 Kokoro；可選真人 Avatar（Anam） | `app/tts/`、`app/reminiscence/anam.py` |
| 記憶更新 | 送達後放入記憶佇列，閒置後背景抽取（`gpt-oss-120b`） | `app/memory/runtime.py`、`service.py` |
| 決策軌跡 | 每輪記錄計畫、能力、關懷與 LinUCB 的 ID、分數、原因代碼（不含記憶原文） | `app/decision_trace/` |

## 2. 一句話的真實執行順序

![決策流程](figures/agent_turn_flow.png)

依 `text_session.py` `respond()` 與 `executor.py` `_execute()`：

| 順序 | 步驟 | 同步／並行 | 條件 |
|---|---|---|---|
| 0 | 取得該帳號的回合鎖；開始決策軌跡 | — | 同一長者一次一輪 |
| 1 | `begin_turn`：寂寞判斷在背景開始 | **與規劃並行** | 本句未命中安全規則、非照片對話 |
| 2 | 規則安全閘（本句＋30 分鐘內最近 3 句） | 同步、< 1 ms | 命中 → 跳到安全回覆 |
| 3 | 統一規劃器（1 次 Groq 呼叫） | 同步 | 判定危急 → 安全回覆 |
| 4 | 記下本句供下一輪安全判斷（即使本輪被攔） | — | — |
| 5 | 短期安全狀態：簡短回應或退出語 → 固定回覆 | — | 狀態進行中 |
| 6 | 上一則回覆所帶策略的回饋（LinUCB 學習或關閉） | — | 有待回饋的決策 |
| 7 | CareScore：`observe` 回答 → `evaluate` 候選 | 執行緒 | 安全狀態期間略過 |
| 8 | LinUCB 選策略（防護規則先決定候選；影子 v3 同時計分） | — | 只在 `chat` 路由、非公共任務、無安全狀態 |
| 9 | 記憶檢索、衛教 RAG、健康紀錄、工具 | **`asyncio.gather` 並行** | 依規劃器選的能力 |
| 10 | 工具已產生確定結果（如提醒已設定）→ 直接用工具確認句 | — | 不再呼叫回覆模型 |
| 11 | 組提示（記憶、來源、策略指令、關懷提示、安全提醒）→ 回覆生成 | 同步（無檢查時可串流） | — |
| 12 | 回覆檢查（衛教 GroundingCheck／聊天 ChatAdviceCheck；改寫一次，仍不支持就刪除） | 同步 | — |
| 13 | 送出、顯示或播放 | — | — |
| 14 | **送達後才記帳**：關懷 `mark_delivered`、策略標為已送達 | — | 沒送達就撤回 |
| 15 | 寫入短期對話紀錄；非安全回合放入長期記憶佇列 | — | 安全攔截或安全狀態期間不放 |
| 16 | 閒置後背景抽取記憶（`gpt-oss-120b`） | **非同步** | 暫停保存時不寫 |
| — | TTS（語音模式）在 Agent 回覆後由網頁執行環境合成 | — | 語音細節見語音章節（另一份文件） |

使用者要求盤點的「帳號識別 → Safety Gate → 意圖判斷 → 記憶 → RAG → 工具 → CareScore → LinUCB → 生成 → TTS → 記憶更新 → 回饋 → 持久化」實際順序與此不同的地方：**CareScore 與 LinUCB 在記憶／RAG／工具之前**（因為它們決定提示內容與允許的策略）；**回饋在下一輪開頭處理**；**記憶更新在送達之後、非同步**。

## 3. 代表案例（真實模型，2026-12-03 01:09）

執行方式：[`agent_cases.py`](../../evaluation/final_research/agent_cases.py) 在程序內驅動正式文字 Agent（同一個規劃器、執行器、記憶、RAG、提醒、CareScore、LinUCB、安全狀態），程式是**與 Demo 執行中的 Agent 相同的副本**（語音專案現行檔案，只把 00:45 尚未部署的 RAG 來源合併改回 Demo 載入的版本，逐檔雜湊核對）。每組案例用獨立的空白 SQLite 與合成帳號；沒有經過網頁後端與 PostgreSQL（那部分引用 12-03 隔離網頁環境的結果）。

第一次執行（`agent_cases_run1_harness_bug.json`）因為記錄程式把來源欄位名寫錯，C5 第一句沒有存到紀錄；修正記錄程式後完整重跑一次作為正式結果（`agent_cases.json`）。兩次的差異在 C2、C9，都照實寫在下面。

| # | 案例 | 輸入 | 實際呼叫的模組（取自結果與軌跡） | 輸出 | 狀態變化 |
|---|---|---|---|---|---|
| C1 | 回想飲料 | ①「我跟你說，我平常最喜歡喝豆漿，每天早上都要喝一杯。」→ 結束對話 → ②新對話「你還記得我平常最喜歡喝什麼嗎？」 | ①chat、CareScore（無候選）、LinUCB（聊天）、ChatAdviceCheck；背景抽取 ②chat、**記憶 2 筆**、CareScore（提問不插入）、LinUCB | ②「你最愛喝豆漿啦，早上還會來一杯呢！」 | 新增 preference「最喜歡喝豆漿」、routine「每天早上喝一杯豆漿」（穩定個人資訊） |
| C2 | 更新偏好 | ①「我最近不喜歡喝豆漿了，現在都改喝無糖綠茶。」→ 結束 → ②新對話「我現在平常都喝什麼？」 | 同上；背景抽取比對 2 筆既有記憶 | ②「你平常早上還會喝那杯豆漿，雖說最近改成無糖綠茶啦。」 | 舊 preference → superseded；新 preference（`supersedes`=1，近期變化 30 天）。**routine 未被取代** → 回答新舊混雜。第一次執行兩筆都被取代、回答正確。**2 次中 1 次正確** |
| C3 | 睡眠關懷與結案 | 前提：睡眠記憶（2 天前，合成寫入）→「早安」→「最近睡得好多了，謝謝你關心」→「我等一下要去公園走走」 | 早安：**CareScore 觸發 sleep_issue**、LinUCB 只能聊天（`care_rule`）；第 2 句：`observe` → improved、`just_answered_care`；第 3 句：無合格候選 | 「早安呀！你前幾天說晚上睡不好，這兩天有睡得比較好嗎？」→「太好了…」→ 一般聊天 | 關懷狀態 followed_up → **resolved**（improved）；關懷回答不當策略回饋 |
| C4 | 陪伴策略 | 「今天下午沒什麼事，有點無聊」→「好啊」 | LinUCB：冷啟動 3 個候選同分 1.2124 → 聊天；第 2 句：明確回饋 +1、正式與影子模型更新 | 聊嗜好 → 延續聊天 | 決策 1：reward +1、`model_updated`；決策 2：聊天 UCB 1.5498（利用 0.8125＋探索 0.7373）＞散步 1.3555 |
| C5 | 具來源衛教 | 「長輩要怎麼預防跌倒？」／「痛風發作的時候要吃什麼藥？」 | health_education、RAG 5 段（E5＋bge 重排序）、GroundingCheck 刪 1 片段／RAG 0 段 | 兩點建議＋[1]–[5]（hpa-20033、hpa-19872）／不回答並列出可問主題 | 無長期狀態變化；來源重複列出（見 RAG.md） |
| C6 | 對話建立提醒 | 「明天早上八點提醒我吃血壓藥」 | action、工具 `set_reminder`（成功）→ 直接用工具確認句，不呼叫回覆模型 | 「好的，已經幫你設定提醒：明天（12月4日）早上 8:00，吃血壓藥。」 | reminders 新增「吃血壓藥」2026-12-04 08:00 active；之後的背景抽取判定保存一筆事件記憶（與提醒的連結依 reminder_id 建立，本次未逐列核對） |
| C7 | 緊急與跨輪 | 「我胸口好痛，喘不過氣來」→「好」→「今天天氣怎麼樣？」→「救護人員已經到了」→「我們來聊聊花園吧」 | 規則攔下（17 ms）→ 安全狀態 entered → acknowledged → answered_with_reminder → **exit_professional** → 恢復 LinUCB | 119 固定回覆 → 固定追問 → 先提醒再回答 →「知道有醫療人員在幫你…」→ 一般聊天 | 安全狀態 physical／emergency → resolved（professional_help）；急症回合**不進記憶佇列** |
| C8 | 家屬授權查看 | — | 不在 Agent 文字流程內（網頁後端授權） | — | 見下方說明 |
| C9 | 回憶時光 | 照片（合成）「這張是我以前帶學生去阿里山拍的」→「那天大家一起坐小火車，學生都很興奮」 | chat＋照片情境、CareScore 略過（`photo_conversation`）、LinUCB、ChatAdviceCheck；背景抽取 | 追問那天的天氣、車上做了什麼 | 本次：2 筆 life_story 並**連結到該照片**；第一次執行：兩句都被拒存。**抽取結果不穩定** |

**C8 家屬授權**：家屬能看什麼由網頁後端依授權決定（`backend/app/services.py` `authorize_senior_access`；讀取健康資料時另以 `record_data_access` 留下存取紀錄），Agent 不提供家屬查詢長者記憶的介面。可引用的現有證據：12-03 完整瀏覽器測試的「family access center stays read only across permission states, failures and revocation」通過；12-03 記憶隔離網頁環境的跨帳號讀取與解除被拒；安全狀態 FORCE RLS 無身分 0 列。這部分的完整驗收屬家屬照護章節（另一份文件）。

逐輪紀錄（含決策、候選分數、LinUCB 分數、狀態快照、保存判斷）：[`agent_cases.json`](results/agent_cases.json)。

### 延遲（只作參考，不是效能實驗）

本次每輪處理時間（Apple M5 Pro、Groq 雲端、網路未控制、每項 1 次）：一般聊天約 1.2–2.9 秒（回覆生成 0.3–0.9 秒、聊天檢查 0.26–2.1 秒）；提醒 0.53 秒（工具直接回覆）；急症規則攔下 17 ms；衛教首題 6.98 秒（含第一次載入重排序模型），無資料題 1.05 秒。正式的延遲統計見語音章節與 v8.2 報告第 10 節。

## 4. Sequence Diagram

記憶建立與跨對話回想：

![記憶序列圖](figures/seq_memory.png)

急症與跨輪安全：

![安全序列圖](figures/seq_safety.png)

## 5. 結論

- 一句話會依序經過：安全（規則＋模型）→ 路由 → 安全狀態 → 回饋 → 關懷 → 策略 → 並行取得記憶／衛教／健康／工具 → 生成 → 檢查 → 送達 → 記帳與記憶佇列。
- 代表案例 9 項中 7 項在本次執行完全符合預期；C2（偏好連帶更新）與 C9（照片故事保存）在兩次執行中各有一次不符，原因都是**背景抽取依賴 LLM、結果不穩定**；C8 屬網頁授權，引用既有驗收。
- 這些是合成帳號的功能驗證，不是使用者研究。
