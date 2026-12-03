# 實驗證據索引（EVIDENCE_INDEX）

本索引提供本研究所有主張、指標、圖表與原始檔案之雙向追溯路徑，確保評審與指導老師可直接複核每一筆真實數據。

## 1. 版本與環境證據

| 項目 | 內容 / 路徑 |
|---|---|
| 基準正式展示版本 | 分支 `demo/vocare-final`，commit `20115bf`（未更動） |
| 獨立研究分支 | `eval/persona-longitudinal-study`（worktree：`VoCare-persona-study`） |
| 執行期程式碼快照 | `VoCare-persona-study/agent-patches/runtime/app` |
| 正式凍結 RAG 索引 | `/Users/tiffany/Projects/語音模型/data/rag/index/health_education_v8_limited_c220.sqlite3` |
| 角色設定與任務鎖定檔 | `personas/P01.json`–`P05.json`、`personas/TASK_REGISTRY.json`（seed=`20261203`） |

## 2. 原始數據與執行日誌

| 資料集 | 檔案路徑 | 內容摘要 |
|---|---|---|
| **小規模試跑（分離保存）** | `results/pilot/all_turns.jsonl`, `results/pilot/run_metadata.json`, `logs/pilot.log` | Day 01–02 共 89 輪試跑、模擬時鐘 100% 驗證與評估欄位校正前證據 |
| **完整 14 天主實驗（JSONL）** | `results/full/all_turns.jsonl` | 604 輪完整逐輪原始紀錄（40 項核心欄位＋延伸診斷欄位） |
| **完整 14 天主實驗（CSV）** | `results/full/all_turns.csv` | 604 輪扁平表格檔，可直接匯入 Excel／R／Python 複核 |
| **完整 14 天逐日匯總** | `results/full/daily/P01.jsonl`–`P05.jsonl` | 每日記憶累積、四層分布、Care 送達數、抽取耗時與缺席標記 |
| **完整 14 天統計與稽核** | `results/full/analysis_summary.json`, `results/full/run_metadata.json`, `logs/full_run.log` | 全表模擬時鐘稽核（100%）、API 請求／Token／成本、所有失敗與評分不一致案例 |
| **隔離 SQLite 資料庫** | `results/full/dbs/P01..P05/{memory,reminders,personalization,decision_traces}.db` | 五位角色完全獨立之真實資料庫檔案 |
| **獨立 30+ 天過期跳轉測試** | `results/expiry30d/expiry_30d_result.json`, `logs/expiry30d.log` | Day+0 → Day+35 四層記憶期限過期驗證（不混入 14 天主數據） |
| **延伸 Frozen vs Learning 對照組** | `results/frozen-vs-learning/comparison_result.json`, `logs/frozen_vs_learning.log` | P02 & P04 Day 01–07 配對 Frozen vs Learning-enabled LinUCB 結果 |

## 3. 23 張研究圖表對照表（全部含 `.svg` 與 300 DPI `.png`）

| 編號 | 檔名 | 主題 | 對應資料來源 | 簡報精選 |
|---|---|---|---|---|
| 01 | `figures/fig01_persona_comparison.{svg,png}` | 五位人物研究設定比較表 | `personas/*.json`, `analysis_summary.json` | ★ 第 1 頁 |
| 02 | `figures/fig02_daily_turns.{svg,png}` | 五位人物每日互動輪數 | `results/full/daily/*.jsonl` | |
| 03 | `figures/fig03_event_timeline.{svg,png}` | 14 天生活事件與關鍵節點時間軸 | `personas/*.json`, `TASK_REGISTRY.json` | |
| 04 | `figures/fig04_memory_accumulation.{svg,png}` | 五位人物記憶累積曲線 | `results/full/daily/*.jsonl` | ★ 第 2 頁 |
| 05 | `figures/fig05_memory_layers.{svg,png}` | Day 14 四層記憶分布 | `results/full/dbs/*/memory.db` | |
| 06 | `figures/fig06_cross_day_recall.{svg,png}` | 跨日記憶回想四階段成功率拆解 | `analysis_summary.json` (`memory_recall_4stage`) | ★ 第 2 頁 |
| 07 | `figures/fig07_preference_update.{svg,png}` | 偏好更新與記憶抽取保存成功率 | `analysis_summary.json` (`preference_updates`) | |
| 08 | `figures/fig08_memory_lifecycle.{svg,png}` | 14 天記憶狀態變化與獨立 30+ 天過期跳轉 | `dbs/*/memory.db`, `expiry_30d_result.json` | |
| 09 | `figures/fig09_memory_governance.{svg,png}` | 記憶刪除封鎖、暫停保存與跨帳號隔離 | `analysis_summary.json` (`memory_governance`) | |
| 10 | `figures/fig10_care_daily_triggers.{svg,png}` | 五位人物每日關懷實際送達次數 | `results/full/daily/*.jsonl` | |
| 11 | `figures/fig11_carescore_timeseries.{svg,png}` | CareScore 分數時間序列與 0.55/0.65 門檻 | `results/full/all_turns.jsonl` | ★ 第 3 頁 |
| 12 | `figures/fig12_care_feedback_dist.{svg,png}` | CareScore 關懷回饋分類分布 | `analysis_summary.json` (`care_feedback_counts`) | |
| 13 | `figures/fig13_care_resolution.{svg,png}` | 關懷事項最終追蹤狀態與停止追問驗證 | `dbs/*/memory.db` (`memory_care_state`) | |
| 14 | `figures/fig14_care_cooldown_cap.{svg,png}` | 關懷觸發、送達與每日上限驗證 | `analysis_summary.json` (`care_by_persona`) | |
| 15 | `figures/fig15_strategy_distribution.{svg,png}` | 五位人物 LinUCB 陪伴策略選擇分布 | `analysis_summary.json` (`linucb.by_persona`) | ★ 第 4 頁 |
| 16 | `figures/fig16_strategy_feedback.{svg,png}` | 各策略之模擬接受、拒絕與未歸因次數 | `dbs/*/personalization.db` | |
| 17 | `figures/fig17_context_strategy_shift.{svg,png}` | P04 情境變化前後之策略分布對照 | `results/full/all_turns.jsonl` (P04) | |
| 18 | `figures/fig18_feedback_attribution.{svg,png}` | 回饋歸因成功與未學習原因分布 | `dbs/*/personalization.db` | |
| 19 | `figures/fig19_reminder_care_tools.{svg,png}` | 提醒及照護工具各子類任務完成率 | `analysis_summary.json` (`reminders`) | |
| 20 | `figures/fig20_safety_state_transitions.{svg,png}` | P05 虛構安全狀態轉換與跨輪／重啟維持 | `analysis_summary.json` (`safety`) | ★ 第 5 頁 |
| 21 | `figures/fig21_latency_distribution.{svg,png}` | 文字 Agent 單輪回覆延遲分布（非語音） | `results/full/all_turns.jsonl` | |
| 22 | `figures/fig22_overall_metrics_comparison.{svg,png}` | 五位人物整體研究指標綜合對照矩陣 | `analysis_summary.json` | ★ 第 6 頁 |
| 23 | `figures/fig23_representative_cases.{svg,png}` | 代表性成功與失敗案例視覺摘要表 | `results/full/all_turns.jsonl`, `failed_tasks` | |

## 4. 核心腳本清單

- `scripts/sim_clock.py`：非侵入式 `ContextVar` 模擬時鐘與 Groq API 用量／退避追蹤器
- `scripts/build_personas.py`：五位角色 JSON 與 128 項任務登錄表鎖定生成器
- `scripts/persona_generator.py`：獨立於 VoCare 與評分器之外的虛擬角色自然口語回饋生成器
- `scripts/evaluator.py`：資料庫＋工具客觀評分器與嚴格字串／語意雙評分器
- `scripts/run_simulation.py`：支援 `pilot` / `full` / `expiry30d` / `frozen-vs-learning` 與 checkpoint 續跑之主執行器
- `scripts/analyze_and_plot.py`：統計彙整與 23 張 SVG／PNG 圖表生成器
