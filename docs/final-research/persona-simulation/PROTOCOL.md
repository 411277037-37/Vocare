# 實驗方法與模擬協議（PROTOCOL）

## 1. 實驗類型與邊界

本實驗為 **Longitudinal Persona-based Simulation（14 天虛擬人物長期互動模擬）**，核心目標是於受控、可追溯、可重現的隔離環境下，驗證 VoCare 各模組（長期記憶、CareScore、LinUCB、Safety Gate、衛教 RAG、提醒工具與狀態持久化）在多日連續互動中的整合表現。

- **嚴格不碰觸正式展示環境**：所有實驗執行於從 `demo/vocare-final`（commit `20115bf`）開出的獨立研究分支 `eval/persona-longitudinal-study`（worktree `VoCare-persona-study`），不修改 `VoCare-demo`、不污染 PostgreSQL `55432` 正式資料庫、不開 PR、不自動合併。
- **實體硬體邊界**：本次未連接 Raspberry Pi、ESP32、LiDAR 或實體自走車，不執行 SLAM／導航／馬達控制測試；以純文字互動通道（`AgentTextSession` + `CompleteTextReplyProvider`）執行核心 AI Agent，不混稱文字延遲為語音端到端延遲。
- **零外部副作用**：所有用藥與急症測試皆使用虛構研究文字與隔離本機 SQLite，絕不觸發真實家屬通報、119、簡訊或外部醫療服務。

## 2. 系統執行架構與真實模組路徑

每位虛擬使用者皆配置獨立的隔離 SQLite 目錄 `results/<mode>/dbs/<persona_id>/`（含 `memory.db`、`reminders.db`、`personalization.db`、`decision_traces.db`），並呼叫 `VoCare-persona-study/agent-patches/runtime/app` 中的正式凍結版元件：

1. **Unified Planner + Safety Gate**（`make_unified_agent_planner`）：先執行確定性安全規則，未命中時才由 `openai/gpt-oss-20b` 進行安全判斷與意圖路由（`chat` / `health_education` / `health_state` / `action`）。
2. **Short-term Safety State**（`SafetyStateStore`）：跨輪與跨重啟持久化於各自 `memory.db` 之 `safety_states` 表；啟動期間鎖定安全追問／提醒，禁止寫入長期記憶、禁止陪伴策略推薦與 LinUCB 更新。
3. **Executor & CareScore**（`AgentExecutor` + `MemoryCareService`）：於聊天路由先執行 `observe()` 觀察上輪關懷回應，再執行 `evaluate()` 以固定 8 項權重計算 CareScore，套用門檻（`0.55`／低頻 `0.65`）、情境適宜度（`≥0.5`）、冷卻（未回 2 天、未改善 2 天、延後 3 天、全域 30 分鐘）與每日上限（2 次／低頻 1 次）。
4. **LinUCB v2 Contextual Bandit**（`PersonalizationService`）：先歸因上輪策略回饋（嚴格限定下一輪、對應原 `decision_id`、30 分鐘視窗內且為明確回饋），再經防護規則（疲倦、擔憂、壞天氣、30 分鐘活動冷卻、拒絕後 24 小時冷卻、長期不喜歡記憶）篩選候選動作，最後由 9 維 Disjoint LinUCB（α=0.7）計分選擇。
5. **衛教 RAG v8-limited**：凍結索引 `data/rag/index/health_education_v8_limited_c220.sqlite3`（42 篇／284 段政府開放授權文章）＋ `intfloat/multilingual-e5-small` ＋ `bge-reranker-v2-m3` ＋ `GroundingCheck`（`qwen/qwen3.8-27b`）。
6. **提醒工具**（`ReminderTools`）：`set_reminder`、`list_reminders`、`update_reminder`、`cancel_reminder`。
7. **背景記憶抽取與生命週期**（`ConversationMemoryRuntime` + `MemoryStore`）：每輪完成後寫入 `memory_outbox`，於每個工作階段（Session）結束時顯式 `await session.memory.extract_now(reason="session_end")` 呼叫 `openai/gpt-oss-120b` 完成記憶抽取、語意關係比對（`new` / `update` / `reinforce`）與過期清理，確保所有背景工作寫入資料庫後才進入下一個工作階段或跨日驗證。

## 3. 非侵入式模擬時鐘機制（Simulated Clock）

為在不修改正式展示版本的前提下，讓 14 天模擬時間（`2026-12-01` 至 `2026-12-14`，時區 `Asia/Taipei`）一致作用於全部模組且支援五位角色平行執行，`scripts/sim_clock.py` 採用 Python `contextvars.ContextVar` 實作隔離式模擬時鐘：

- 每位角色協程（coroutine）維護獨立的 `vocare_sim_now` ContextVar（Python `asyncio.to_thread` 自動複製 Context 至背景執行緒）。
- `now_provider=get_sim_now` 正式注入 `MemoryCareService`、`PersonalizationService`、`ReminderTools` 與 `HealthTrendProvider`。
- 針對 22 個執行期模組內部的 `datetime` 參考點，於研究行程啟動時在記憶體內替換為讀取 `vocare_sim_now` 之 `SimDatetime` 子類別（不修改硬碟上任何正式程式碼）。
- **事後全表時間稽核**：完整實驗結束後自動檢查 5 位角色全部 4 個 SQLite 資料庫共 5 類時間戳欄位，確認 **100% 落於 `2026-12-01` 至 `2026-12-14` 模擬視窗內**（`run_metadata.json` 之 `clock_audit` 全部為 `True`）。

## 4. 獨立角色生成器與評分分離原則

- **獨立生成器**（`scripts/persona_generator.py`，`persona-rule-v1.0-tc`，隨機種子 `20261203 + persona_index × 1009`）：僅讀取鎖定角色 JSON 與 VoCare 實際輸出給使用者的純文字回覆，**完全無法存取 VoCare 內部資料庫、CareScore 分數、LinUCB 決策或評分器**。
- **客觀評分器**（`scripts/evaluator.py`）：以實際 SQLite 資料庫狀態、工具回傳結構與 DecisionTrace 作為客觀依據，不因 Agent 口頭宣稱已完成即判通過；同時保留嚴格字串評分與語意評分之差異案例。
- **事前鎖定與試跑隔離**：先執行 Day 01–02 小規模試跑（`results/pilot/`），修正實驗腳本之 `ToolResult.success` 與 `set_reminder` 欄位映射後即鎖定所有角色設定、128 項任務與評分規則；正式 14 天實驗（`results/full/`）開始後未修改任何角色設定或刪除不利樣本。

## 5. 獨立補充實驗設計

1. **獨立 30+ 天記憶過期時間跳轉驗證**（`results/expiry30d/`）：另開獨立資料庫於 Day+0 寫入 Core／Contextual（健康與一般）／Episodic 記憶，依序跳轉至 Day+2、Day+12、Day+16、Day+35，驗證 7 天事件、14 天健康情境、30 天一般情境過期與 Core 永久保留，**不混入 14 天主實驗指標**。
2. **延伸對照實驗：Frozen vs Learning-enabled LinUCB**（`results/frozen_vs_learning/`）：對 P02 與 P04 以相同初始模型、相同 Day 01–07 腳本與回饋規則、相同防護規則，比較關閉模型更新（Frozen）與正式線上學習（Learning-enabled）之策略分布差異。
