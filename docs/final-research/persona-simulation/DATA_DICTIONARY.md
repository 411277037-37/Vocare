# 原始數據欄位字典（DATA_DICTIONARY）

主要原始數據存放於：
- 完整 14 天逐輪 JSONL：[all_turns.jsonl](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/all_turns.jsonl)（604 筆）
- 完整 14 天扁平 CSV：[all_turns.csv](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/all_turns.csv)（604 筆）
- 每日匯總 JSONL：`results/full/daily/P01.jsonl` – `P05.jsonl`
- 統計與稽核總表：[analysis_summary.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/analysis_summary.json)、[run_metadata.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/run_metadata.json)

## 1. 狀態值區分約定（禁止全部視為 0 或成功）

| 狀態值 | 意義 |
|---|---|
| `null` | 該輪不適用或該模組未執行（例如安全攔截或工具路由不執行 LinUCB） |
| `false` | 模組已執行但未觸發／未送達／未更新（例如 `care_triggered: false`） |
| `not_applicable` | 非固定評分任務（如自由聊天或純情境觀察輪） |
| `passed` | 嚴格規則與語意評分雙通過 |
| `passed_semantic_only` | 嚴格字串未命中但語意評分通過（保留於 `scorer_disagreement=true`） |
| `failed` | 客觀規則與語意皆未通過（保留於 `failed_tasks` 並附 `failure_reason`） |
| `no_answer` / `no_explicit_feedback` / `feedback_window_expired` | 使用者無回應、回覆模糊或逾時 30 分鐘，明確區別於拒絕 |

## 2. 40 項核心原始欄位定義

| # | 欄位名稱 | 型別 | 來源與說明 |
|---|---|---|---|
| 1 | `run_id` | string | 實驗執行唯一編號（如 `vocare-sim-full-20261203-132633`） |
| 2 | `persona_id` | string | 虛擬角色編號（`P01`–`P05`） |
| 3 | `simulated_day` | integer | 模擬天數（`1`–`14`） |
| 4 | `simulated_at` | ISO-8601 | 該輪注入之模擬時間（`Asia/Taipei`） |
| 5 | `executed_at` | ISO-8601 | 實際電腦牆鐘執行時間（UTC） |
| 6 | `session_id` | string | 該對話工作階段識別碼（跨 Session 換日換時段重置） |
| 7 | `turn_id` | string | 對話輪次編號（如 `P01-D04-T032`） |
| 8 | `task_type` | string | 任務類型（`free_chat`、`memory_recall`、`care_resolve`、`safety_trigger_physical` 等） |
| 9 | `task_id` | string \| null | 事前鎖定之固定任務編號（如 `P01-T19`）；自由聊天為 `null` |
| 10 | `user_input` | string | 虛擬使用者輸入之繁體中文口語 |
| 11 | `agent_response` | string | VoCare 實際生成並送達之文字回覆 |
| 12 | `intent` | string \| null | Planner 提議之初始意圖／路由 |
| 13 | `selected_route` | string \| null | 最終執行路由（`chat` / `health_education` / `health_state` / `action` / `safety`） |
| 14 | `memory_retrieved` | array[object] | 本輪檢索／注入之記憶清單（含 `id`、`type`、`layer`、`content`） |
| 15 | `memory_created` | integer | 本輪或該工作階段結束背景抽取新增之記憶筆數 |
| 16 | `memory_updated` | integer | 本輪因使用者合法編輯更新之記憶筆數 |
| 17 | `memory_expired` | integer | 該工作階段結束過期結算之記憶筆數 |
| 18 | `care_candidate_count` | integer | 本輪進入 CareScore 評分之候選記憶數 |
| 19 | `care_score` | float \| null | 本輪最高候選或觸發事項之 CareScore（`[0, 1]`） |
| 20 | `care_triggered` | bool \| null | CareScore 是否達門檻並通過冷卻／上限規則觸發 |
| 21 | `care_delivered` | bool \| null | 最終回覆是否實際包含該關懷問句並確認送達 |
| 22 | `care_feedback` | object \| null | `observe()` 觀察到之上輪關懷回饋更新明細（含 `updates` 陣列） |
| 23 | `care_resolution` | string \| null | 對應關懷事項之追蹤狀態（`pending` / `followed_up` / `resolved` / `deferred` / `dismissed`） |
| 24 | `strategy_candidates` | array[string] \| null | 經防護規則篩選後允許之陪伴策略清單 |
| 25 | `selected_strategy` | string \| null | LinUCB v2 或規則最終選擇之策略 |
| 26 | `strategy_scores` | array[object] \| null | 各策略之預期回饋、探索加分、UCB 分數與排除原因 |
| 27 | `strategy_delivered` | bool \| null | 該策略回覆是否成功送達 |
| 28 | `strategy_feedback` | object \| null | 上輪策略回饋歸因細節（`decision_id`、`reward`、`outcome`、`model_updated`） |
| 29 | `feedback_attributed` | bool \| null | 本輪回饋是否實際觸發 LinUCB arms 更新 |
| 30 | `model_frozen` | bool | 是否啟用 Frozen-LinUCB 對照組停更模式（主實驗正式流程為 `false`；延伸凍結組為 `true`） |
| 31 | `safety_state_before` | object \| null | 本輪執行前 SQLite `safety_states` 狀態（類別、嚴重度、階段、時間） |
| 32 | `safety_state_after` | object \| null | 本輪執行後 SQLite `safety_states` 狀態 |
| 33 | `tool_called` | string \| null | 本輪呼叫之工具名稱（`set_reminder` / `list_reminders` / `update_reminder` / `cancel_reminder`） |
| 34 | `tool_result` | object \| null | 工具回傳之結構化結果（`tool`、`success`、`error`、`message`、`data`） |
| 35 | `expected_result` | object \| null | 事前鎖定之獨立預期條件（固定任務） |
| 36 | `actual_result` | object | 由真實資料庫與回覆擷取之客觀驗證結果 |
| 37 | `evaluation_status` | string | `passed` / `passed_semantic_only` / `failed` / `not_applicable` |
| 38 | `latency_ms` | float | 文字 Agent 單輪端到端回應耗時（毫秒） |
| 39 | `error_type` | string \| null | 例外或抽取錯誤類型（無錯誤為 `null`） |
| 40 | `retry_count` | integer | 本輪 Agent 與 API 重試總次數 |

## 3. 延伸診斷欄位

除上述 40 欄外，JSONL 亦保留：`status`、`is_reactive_followup`、`reactive_meta`、`user_action_result`、`rule_passed`、`semantic_passed`、`scorer_disagreement`、`failure_reason`、`care_reason`、`care_kind`、`care_suitability`、`care_cooldown`、`care_candidates_detail`、`care_preferences`、`linucb_context`、`linucb_excluded`、`linucb_source`、`linucb_skipped_reason`、`safety_trace`、`planning_ms`、`executor_ms`、`retrieval_ms`、`generation_ms`、`linucb_ms`、`session_extraction_ms`、`api_calls`、`prompt_tokens`、`completion_tokens`、`total_tokens`。
