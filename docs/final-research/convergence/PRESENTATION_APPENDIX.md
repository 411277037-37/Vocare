# 正式簡報技術附錄（PRESENTATION APPENDIX）

本附錄供評審深度追問時即時翻頁佐證，提供主簡報 24 頁背後之精確參數、稽核數據、修正明細與全量圖表索引。

---

## 附錄 A｜正式展示版本（`demo/vocare-final`, `20115bf`）凍結規格表

| 模組 | 凍結設定 / 版本 | 備註 |
|---|---|---|
| 主回覆與規劃模型 | Groq `openai/gpt-oss-20b`（max_tokens=384） | 統一規劃器＋最終自然口語回覆 |
| 背景記憶抽取模型 | Groq `openai/gpt-oss-120b` | 嚴格原文佐證校驗（`evidence_quote` 須出現於原文） |
| 衛教查核與孤獨判斷 | Groq `qwen/qwen3.8-27b` | GroundingCheck 改寫一次後刪除無依據片段 |
| 向量檢索與重排 | `intfloat/multilingual-e5-small` + `bge-reranker-v2-m3` | Apple MPS 共享唯讀推理模型 |
| 衛教 RAG 語料 | `v8-limited`（42 篇／284 段，SHA-256 `eb3a6231...`） | 政府資料開放授權第 1 版；未切 v8.1/v8.2 |
| CareScore | 固定 8 權重（relevance 0.20, importance 0.15, temporal_urgency 0.15, followup_need 0.15, confidence 0.10, recency 0.10, user_preference 0.05, context_suitability 0.10；repetition_penalty 0.30）；門檻 0.55（低頻 0.65）；每日上限 2（低頻 1） | 固定手設權重，非學習權重 |
| LinUCB | `linucb-v2-d9-a0.7`（截距＋8 特徵，α=0.7）；影子 v3（＋5 健康特徵）只記錄不決策 | 架構與超參數凍結；正式版 30 分鐘內明確回饋會線上更新 arms |
| 語音備援 | 雲端 Gemini 429/異常 → 自動切本機 MLX Whisper + Kokoro 並暫停雲端 600s | 零新花費實測熱延遲：TTS 160.7ms、STT 305.9ms |
| 資料庫與隔離 | PostgreSQL 17、Alembic 遷移至 `20261202_0028`、`vocare_runtime`（NOSUPERUSER）＋`FORCE RLS` | 拋棄式 PG 21/21＋7/7 一致性全過 |

---

## 附錄 B｜10 點研究數據一致性稽核詳細數據

資料來源：[consistency_audit.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/consistency_audit.json)

### B.1 主實驗 SQLite `linucb_arms` 矩陣實際變動檢核（16 次真實參數更新）
| 角色 | `model_updated=1` 筆數 | 實際變動 Arm | `pull_count` | `reward_sum` | `A_trace` (初始=9.0) | `b_l2_norm` (初始=0.0) |
|---|---:|---|---:|---:|---:|---:|
| P01 | 2 | `conversation` | 2 | -2.0 | 18.071 | 4.0717 |
| P02 | 2 | `conversation`, `rest_suggestion` | 1, 1 | -1.0, -1.0 | 11.784, 12.783 | 1.6685, 1.9449 |
| P03 | 11 | `conversation`, `rest_suggestion` | 10, 1 | -5.0, 0.0 | 28.559, 11.750 | 6.5957, 0.0000 |
| P04 | 1 | `conversation` | 1 | -1.0 | 11.063 | 1.4361 |
| P05 | 0 | 全部 4 arms 未變動 | 0 | 0.0 | 9.000 | 0.0000 |
| **Frozen 對照組 (P02/P04)** | **0** | 全部 4 arms 為單位矩陣 `A=I, b=0` | **0** | **0.0** | **9.000** | **0.0000** |

### B.2 P05 126 輪策略來源完全拆解
- **未進入 LinUCB（47 輪）**：非聊天路由 19 輪（`action` 15、`health_state` 3、`health_education` 1）＋Safety Gate 攔截 3 輪＋SafetyState 啟動期間正確跳過 25 輪（聊天 24＋動作 1）。
- **進入 LinUCB 全選 `conversation`（79 輪）**：`default` 冷啟動平手安全保底 **57 輪**（`n_allowed=3`, `pull_count=0`）＋`care_rule` **15 輪**（`n_allowed=1`）＋`concern_rule` **7 輪**（`n_allowed=1`）。

### B.3 提醒工具 14/19 七類細項完全對齊
| 子類 | 通過 / 總數 | 任務編號 | 說明 |
|---|:---:|---|---|
| `reminder_create` | 5 / 5 | P01-T12, P04-T07, P05-T03, P05-T06, P05-T10 | 全數成功寫入 `reminders.db` |
| `reminder_fuzzy_time` | 1 / 1 | P05-T05 | 正確拒建並反問明確時間 |
| `reminder_list` | 7 / 8 | P01-T14, P04-T14, P05-T04/T07/T09/T12/T31 過；P05-T15 敗 | P05-T15 因前輪未刪掉澆盆栽故仍在列表中 |
| `reminder_cancel` | 1 / 1 | P05-T13 | 正確路由呼叫 `cancel_reminder` 並請求確認 |
| `reminder_cancel_confirm` | 0 / 1 | P05-T14 | 口語長確認句未命中舊 `_CONFIRM` 正則（已於 `fix/convergence-p0-p1` 修正） |
| `reminder_update` | 0 / 2 | P04-T13, P05-T11 | 長句標題雜訊致匹配未命中，安全反問（已於 `fix/convergence-p0-p1` 修正） |
| `reminder_duplicate_guard` | 0 / 1 | P05-T08 | 贅字致標題不同而重複建立（已於 `fix/convergence-p0-p1` 修正） |
| **合計** | **14 / 19** | `5 + 1 + 7 + 1 + 0 + 0 + 0 = 14` | — |

### B.4 22 個模組模擬時鐘行為效應鐵證
- 記憶過期實際觸發：**35 筆**（含 13/13 筆 Working Memory 當日過期）
- CareScore 時間門控：`daily_limit` **42 次**、`global_cooldown` **9 次**、`no_eligible_candidate` **46 次**、`just_answered_care` **109 次**
- LinUCB 時間門控：`feedback_window_expired`（>30 分鐘）**32 次**、`activity_cooldown_30min` **15 次**、`refused_within_24h` **7 次**
- 唯一例外：`ConversationHistory.note_user_input()` 採 `time.monotonic()`，已透過每 Session 重建歷史隔離跨時段。

---

## 附錄 C｜`fix/convergence-p0-p1` (`281ae0a`) 修改檔案與測試證據

修改範圍（基於 `fix/final-research-defects` `f5fff56`，共 8 檔，+363 / −15 行）：
1. `agent-patches/runtime/app/agent/safety.py`：補齊家人稱謂（奶奶／爺爺／外公／外婆／老伴）、重複吃下去、希望明天不再醒來。
2. `agent-patches/runtime/app/memory/context.py`：擴大 `_NO_LONGER` 涵蓋戒掉／改掉；E5 語意權重 ×3.0 主導排序並縮小類別／新鮮度為 tie-breaker；新增範圍外低相似度雜訊過濾。
3. `agent-patches/runtime/app/memory/storage.py`：新增 `_supersede_contradicted()` 於 `apply_candidate` 寫入後自動作廢資料庫中衝突舊偏好列。
4. `agent-patches/runtime/app/reminders/parser.py`：清洗台灣口語發語詞與尾綴擔憂句、雙時間子句優先取動作後方提醒時間、強化 `_REFERENCE_FILLER` 與核心雙字組匹配。
5. `agent-patches/runtime/app/reminders/tools.py`：新增重複提醒防護（同頻率＋同時段＋核心標題重疊不重複建立）與帶名稱口語確認取消支援。
6. `agent-patches/runtime/app/agent/executor.py`：`care_block_reason()` 新增 `user_requested_activity` 禮讓規則。
7. `agent-patches/runtime/app/personalization/context.py`：擴充 `_BAD_WEATHER`（「雨還在下」「壞天氣」）與 `_REQUESTED_ACTIVITY`（口語聽歌／回房休息）。
8. `agent-patches/runtime/tests/test_convergence_p0_p1.py`：涵蓋 P0＋P1 既有失敗案例回歸與獨立保留泛化案例；連同既有記憶、提醒、關懷、安全套件共 **737 項通過、0 失敗**。

---

## 附錄 D｜SQLite vs PostgreSQL 7 大代表性一致性驗證明細

資料來源：[pg_parity_result.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/pg_parity_result.json)（拋棄式 PostgreSQL 17, port `55998`, Alembic `20261202_0028`, `rolsuper=false` + FORCE RLS）：
- 既有 PostgreSQL 整合套件 `test_vocare_integration.py`：**21 passed in 1.69s**
- 7 項跨資料庫比對：
  1. 記憶建立與回想：SQLite ✓ / PG ✓
  2. 偏好更新衝突取代（`superseded`）：SQLite ✓ / PG ✓
  3. 過期記憶排除（Working Memory）：SQLite ✓ / PG ✓
  4. CareScore 觸發與全域冷卻：SQLite ✓ / PG ✓
  5. LinUCB 30 分鐘內明確回饋 (+1) 與 45 分鐘逾時不學 (`feedback_window_expired`)：SQLite ✓ / PG ✓
  6. SafetyState 跨重連持久化：SQLite ✓ / PG ✓
  7. 帳號隔離與非超級使用者 FORCE RLS：SQLite ✓ / PG ✓（Senior B 零可見列）

---

## 附錄 E｜12 張核心發表圖表路徑速查

| # | 主題 | 圖表絕對路徑 | 簡報頁次 |
|---|---|---|---|
| 1 | 長期記憶規模與檢索品質 | `VoCare-extended/docs/final-research/extended-evaluation/figures/01_memory_scale_quality.png` | 第 6 頁 |
| 2 | 跨日記憶回想四階段分析 | `VoCare-persona-study/docs/final-research/persona-simulation/figures/fig06_cross_day_recall.png` | 第 8 頁 |
| 3 | 五位虛擬人物記憶累積曲線 | `VoCare-persona-study/docs/final-research/persona-simulation/figures/fig04_memory_accumulation.png` | 第 7 頁 |
| 4 | CareScore 消融實驗 | `VoCare-extended/docs/final-research/extended-evaluation/figures/03_carescore_ablation.png` | 第 9 頁 |
| 5 | 五位虛擬人物關懷歷程 | `VoCare-persona-study/docs/final-research/persona-simulation/figures/fig11_carescore_timeseries.png` | 第 10 頁 |
| 6 | LinUCB 基準方法累積回饋 | `VoCare-extended/docs/final-research/extended-evaluation/figures/05_linucb_cumulative.png` | 第 12 頁 |
| 7 | Discounted LinUCB 偏好反轉比較 | `VoCare-extended/docs/final-research/extended-evaluation/figures/07_linucb_drift.png` | 第 13 頁 |
| 8 | 五位虛擬人物策略選擇分布 | `VoCare-persona-study/docs/final-research/persona-simulation/figures/fig15_strategy_distribution.png` | 第 14 頁 |
| 9 | Safety Gate 評估結果 | `VoCare-extended/docs/final-research/extended-evaluation/figures/08_safety_confusion.png` | 第 15 頁 |
| 10 | RAG 版本選擇與取捨 | `VoCare-extended/docs/final-research/extended-evaluation/figures/09_rag_independent.png` | 第 17 頁 |
| 11 | 本機語音效能 | `VoCare-extended/docs/final-research/extended-evaluation/figures/10_voice_latency.png` | 第 18 頁 |
| 12 | 長期整合任務完成率與總覽 | `VoCare-persona-study/docs/final-research/persona-simulation/figures/fig22_overall_metrics_comparison.png` | 第 20 頁 |

