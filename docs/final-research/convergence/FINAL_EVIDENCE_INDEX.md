# VoCare 最終研究證據索引（FINAL_EVIDENCE_INDEX）

- **建立日期**：2026-12-03
- **涵蓋範圍**：第一階段基礎驗證、第二階段擴展性評估、第三階段 14 天 5 位虛擬使用者長期互動整合實驗、10 項一致性稽核、P0/P1 缺陷修正候選分支、PostgreSQL 一致性驗證、本機語音穩定性驗證。
- **證據原則**：所有簡報與最終報告數字皆對應可重現之 Git 分支、commit、原始結果檔、實驗腳本與圖表；不以單一階段小樣本結果取代大樣本基準評估。

---

## 一、Git 分支與版本對照表

| 用途角色 | 分支名稱 | 最新 Commit | 遠端狀態 | 本機 Worktree 路徑 | 備註 |
|---|---|---|---|---|---|
| **原研究基準與凍結展示基線（保留可回復）** | `demo/vocare-final` | `20115bf` | `origin/demo/vocare-final` | `/Users/tiffany/Projects/語音模型/VoCare-demo` | 第一、二、三階段研究量化數據之基準版本；含使用者未提交前端 4 檔，全程零更動 |
| **第一階段研究（基礎驗證）** | `eval/final-research-claude` | `8561789` | 本機保留 | `/Users/tiffany/Projects/語音模型/VoCare-research-claude` | 211 筆記憶檢索、94/96 完整記憶流程、16/16 隔離網頁 E2E、D-1～D-8 發現 |
| **第一階段研究（驗證文件）** | `eval/final-research-validation` | `90ab2df` | 本機保留 | `/Users/tiffany/Projects/語音模型/VoCare-research` | 既有最終研究驗證報告與文檔 |
| **第二階段擴展性研究（已推送）** | `eval/extended-evaluation-claude` | `aa9930f` | `origin/eval/extended-evaluation-claude` | —（由 `VoCare-extended` 同源） | E1–E7 完整擴展實驗、10 張核心圖表、敏資掃描通過 |
| **第三階段 14 天長期互動＋最終收斂（已推送）** | `eval/persona-longitudinal-study` | 最新收斂 commit（`e9f7105` 後續更新） | `origin/eval/persona-longitudinal-study` | `/Users/tiffany/Projects/語音模型/VoCare-persona-study` | 604 輪長期互動、30 天過期跳躍、Frozen vs Learning、10 項稽核、23 張圖表、最終交付與封版驗收文件 |
| **上游候選修正** | `fix/final-research-defects` | `b264033` | 本機保留 | `/Users/tiffany/Projects/語音模型/VoCare-remediation` | D-1～D-8、P0 第一批與 `order_for_context` |
| **過渡候選分支（已被取代）** | `fix/convergence-p0-p1` | `281ae0a` | 本機留存（因 6 記憶退化與 Manifest 不符遭擋下） | `/Users/tiffany/Projects/語音模型/VoCare-convergence-fix` | 由 `release/vocare-final-candidate` 取代 |
| **唯一最終展示封版候選（✅ GO）** | `release/vocare-final-candidate` | **`b9b0cb0`** | 本機封版候選（不開 PR、不自動合併） | `/Users/tiffany/Projects/語音模型/VoCare-release` | 整合 `b264033`＋`281ae0a`、修畢 6 記憶退化、Manifest 557/557、Playwright 44/44、直接實測語音 429＋Avatar 9/9＋主展示流程全過 |
| **WIP 前端保留分支** | `wip/demo-medication-draft-editor` | `95adce6` | 本機保留 | — | 原樣保存 `VoCare-demo` 4 個未提交用藥編輯器重構檔（與原工作區 SHA256 完全一致） |

---

## 二、12 張核心發表圖表索引（對應主簡報 24 頁）

| 編號 | 圖表主題 | 簡報頁碼 | 證據類型 | 檔案路徑（PNG / SVG） | 來源實驗與樣本分母 |
|---:|---|---|---|---|---|
| 1 | 長期記憶資料庫規模與檢索品質 | Slide 08 | 自建合成資料＋實際檢索程式 | [01_memory_scale_quality.png](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/01_memory_scale_quality.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/01_memory_scale_quality.svg) | Stage 2 E1（211→5,000 筆；250 題內含查詢、25 筆過期、25 題範圍外） |
| 2 | 跨日記憶回想四階段分析 | Slide 09 | 虛擬使用者模擬＋實際系統執行 | [fig06_cross_day_recall.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig06_cross_day_recall.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig06_cross_day_recall.svg) | Stage 3 14 天模擬（24 項跨日回想任務，拆解提取→儲存→檢索→生成） |
| 3 | 五位虛擬人物記憶累積曲線 | Slide 10 | 虛擬使用者模擬＋實際系統執行 | [fig04_memory_accumulation.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig04_memory_accumulation.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig04_memory_accumulation.svg) | Stage 3 14 天模擬（P01–P05 合計 604 輪，217 筆有效記憶） |
| 4 | CareScore 消融實驗 | Slide 11 | 自建合成資料＋實際評分引擎 | [03_carescore_ablation.png](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/03_carescore_ablation.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/03_carescore_ablation.svg) | Stage 2 E2（194 情境、443 輪 × 16 組配置） |
| 5 | 五位虛擬人物關懷歷程 | Slide 12 | 虛擬使用者模擬＋實際系統執行 | [fig11_carescore_timeseries.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig11_carescore_timeseries.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig11_carescore_timeseries.svg) | Stage 3 14 天模擬（87 次實際送達、149 筆狀態更新事件） |
| 6 | LinUCB 基準方法累積回饋 | Slide 13 | 演算法數值模擬 | [05_linucb_cumulative.png](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/05_linucb_cumulative.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/05_linucb_cumulative.svg) | Stage 2 E3（18 種合成使用者類型 × 50 隨機種子 × 1,000 輪） |
| 7 | Discounted LinUCB 偏好反轉比較 | Slide 14 | 演算法數值模擬 | [07_linucb_drift.png](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/07_linucb_drift.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/07_linucb_drift.svg) | Stage 2 E3 偏好反轉（50 種子；標準 LinUCB 中位數 500 輪 vs Discounted 158 輪） |
| 8 | 五位虛擬人物策略選擇分布 | Slide 15 | 虛擬使用者模擬＋實際系統執行 | [fig15_strategy_distribution.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig15_strategy_distribution.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig15_strategy_distribution.svg) | Stage 3 14 天模擬（P01–P05 策略來源：default/rule/learned/skip） |
| 9 | Safety Gate 評估結果 | Slide 16 | 自建合成資料＋實際雙層安全閘門 | [08_safety_confusion.png](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/08_safety_confusion.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/08_safety_confusion.svg) | Stage 2 E4（180 單輪＋30 跨輪＋45 安全狀態＝255 案例；召回 81.0%、精準 92.7%） |
| 10 | RAG 版本選擇與取捨 | Slide 17 | 自建獨立題庫＋實際 RAG 流程 | [09_rag_independent.png](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/09_rag_independent.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/09_rag_independent.svg) | Stage 2 E5（274 題獨立題庫合併評估：Demo `v8-limited` vs `v8.1`） |
| 11 | 本機語音效能 | Slide 18 | 合成音檔＋實際本機管線 | [10_voice_latency.png](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/10_voice_latency.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/10_voice_latency.svg) | Stage 2 E6（60 段合成音檔：本機 59/60、P50 1.72 s、P95 3.01 s；雲端 0/60 429） |
| 12 | 長期整合任務完成率 | Slide 19 | 虛擬使用者模擬＋實際系統執行 | [fig22_overall_metrics_comparison.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig22_overall_metrics_comparison.png) / [SVG](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig22_overall_metrics_comparison.svg) | Stage 3 14 天模擬（128 鎖定任務、123 有效評估：語意 107/123 [87.0%]、嚴格 104/123 [84.6%]） |

---

## 三、補充圖表與系統架構圖索引（附錄與備用）

### 3.1 系統架構與機制圖（Stage 1，`VoCare-research-claude`）
- 系統與 Agent 總架構：[agent_architecture.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/agent_architecture.png)、[agent_turn_flow.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/agent_turn_flow.png)
- 長期記憶分層與生命週期：[memory_layers.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/memory_layers.png)、[memory_lifecycle.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/memory_lifecycle.png)、[seq_memory.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/seq_memory.png)
- CareScore 與 LinUCB 協作關係：[care_linucb_relation.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/care_linucb_relation.png)、[carescore_flow.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/carescore_flow.png)、[linucb_flow.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/linucb_flow.png)
- 安全閘門與狀態機：[safety_gate_flow.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/safety_gate_flow.png)、[safety_state_machine.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/safety_state_machine.png)、[seq_safety.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/seq_safety.png)
- 衛教 RAG 檢索流程：[rag_architecture.png](file:///Users/tiffany/Projects/語音模型/VoCare-research-claude/docs/final-research/figures/rag_architecture.png)

### 3.2 Stage 2 補充圖表（`VoCare-extended`）
- 記憶檢索延遲規模曲線：[02_memory_scale_latency.png](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/02_memory_scale_latency.png)
- CareScore 各情境細項：[04_carescore_scenarios.png](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/04_carescore_scenarios.png)
- LinUCB 探索係數 $\alpha$ 敏感度：[06_linucb_alpha.png](file:///Users/tiffany/Projects/語音模型/VoCare-extended/docs/final-research/extended-evaluation/figures/06_linucb_alpha.png)

### 3.3 Stage 3 補充圖表（`VoCare-persona-study`，共 23 張中之其餘重要圖表）
- 實驗時序與 5 角色總覽：[fig01_experiment_timeline.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig01_experiment_timeline.png)、[fig02_persona_activity_heatmap.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig02_persona_activity_heatmap.png)
- Day 14 記憶分布與 30 天過期跳躍：[fig05_memory_layer_distribution.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig05_memory_layer_distribution.png)、[fig09_memory_expiry_30d.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig09_memory_expiry_30d.png)
- 偏好更新與範圍外檢索防護：[fig07_preference_update_tracking.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig07_preference_update_tracking.png)、[fig08_memory_isolation_and_oos.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig08_memory_isolation_and_oos.png)
- Frozen vs Learning 對照組：[fig18_frozen_vs_learning_linucb.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig18_frozen_vs_learning_linucb.png)
- P05 安全事件與提醒工具細項：[fig19_safety_gate_timeline.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig19_safety_gate_timeline.png)、[fig20_reminder_lifecycle.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig20_reminder_lifecycle.png)
- 系統延遲與失敗案例根因：[fig21_latency_and_tokens.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig21_latency_and_tokens.png)、[fig23_failure_case_taxonomy.png](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/figures/fig23_failure_case_taxonomy.png)

### 3.4 實際系統畫面與展示介面建議清單
> 若評審希望看到真實產品畫面，建議在 Slide 03、Slide 19 或現場 Demo 直接開啟 `http://localhost:5173`（`VoCare-demo`），或預先截圖以下 5 個核心頁面置入簡報備用頁：
1. **長者陪伴主畫面**（含「卡通陪伴／真人陪伴」切換、即時字幕、Barge-in 狀態提示）— 視覺素材位於 `VoCare-demo/frontend/public/vocare-first-screen-mouth.png`、`vocare-logo-transparent.png`。
2. **個人記憶中心：記憶紀錄與隱私控制**（檢視、單筆刪除、勾選「不再記住這件事」、暫停保存）— `設定與隱私 → 查看個人記憶 → 記憶紀錄`。
3. **AI 決策分析分頁**（顯示 CareScore、門檻、允許/排除策略、LinUCB v2 與 v3 影子分數、回饋歸因與模型更新狀態）— `查看個人記憶 → AI 決策分析`。
4. **安全閘門與緊急支援回覆畫面**（119／家屬通知／鎖定狀態指示）— 觸發緊急句後截圖。
5. **家屬照護端儀表板**（提醒清單、安全通知與用藥管理）— 切換至家屬帳號頁面。

---

## 四、原始數據、稽核證據與驗證腳本索引

### 4.1 第三階段 14 天長期互動與 10 項一致性稽核
| 項目 | 檔案路徑 | 核心證據摘要 |
|---|---|---|
| 10 項一致性稽核腳本 | [audit_consistency.py](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/scripts/audit_consistency.py) | 直接讀取 5 個 SQLite DB、`all_turns.jsonl`、`run_metadata.json` 與對照組 DB 交叉驗算 |
| 10 項稽核機器輸出 | [consistency_audit.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/consistency_audit.json) | 驗證 16 次 A/b 矩陣實質更新（P01:2, P02:2, P03:11, P04:1, P05:0）、3 組 DB 隔離、P05 126 輪細分、14/19 提醒加總、149 vs 87 CareScore、13 筆過期 Working Memory、128/123/107/104/16 任務算術、22 模組時鐘實際觸發次數 |
| 更正紀錄文件 | [AUDIT_CORRECTIONS.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/AUDIT_CORRECTIONS.md) | 完整列出 4 項報告描述/統計修正並保留原始數據 |
| 604 輪完整原始紀錄 | [all_turns.jsonl](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/all_turns.jsonl) / [all_turns.csv](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/all_turns.csv) | 604 輪完整輸入、輸出、工具呼叫、延遲、模擬時間戳 |
| 彙總統計與元資料 | [analysis_summary.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/analysis_summary.json) / [run_metadata.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/run_metadata.json) | API 成本 US\$0.87、728 次 LLM 請求、模型與環境鎖定資訊 |
| 30 天過期跳躍結果 | [expiry_30d_result.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/expiry30d/expiry_30d_result.json) | 跳躍 31 天後短期/情境記憶自然過期並自檢索排除、核心記憶 100% 保留 |
| Frozen vs Learning 對照組 | [comparison_result.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/frozen-vs-learning/comparison_result.json) | 隔離 DB 驗證 Frozen（`A=I, b=0, pulls=0`）vs Learning 參數演化差異 |
| 實驗規範與 16 項失敗案例 | [PROTOCOL.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/PROTOCOL.md) / [FAILURE_CASES.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/FAILURE_CASES.md) | 鎖定規則、128 項任務定義與 16 項失敗逐案根因 |

### 4.2 缺陷修正、PostgreSQL 一致性與語音穩定性證據
| 驗證主題 | 檔案路徑 | 核心結果 |
|---|---|---|
| P0/P1 回歸與獨立保留集測試 | [test_convergence_p0_p1.py](file:///Users/tiffany/Projects/語音模型/VoCare-convergence-fix/agent-patches/runtime/tests/test_convergence_p0_p1.py) | 連同全套安全/記憶/提醒/關懷測試 **`737 passed, 35 skipped`**（0 失敗，於 `fix/convergence-p0-p1` `281ae0a`） |
| 拋棄式 PostgreSQL 一致性腳本與結果 | [pg_parity_check.py](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/scripts/pg_parity_check.py) / [pg_parity_result.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/pg_parity_result.json) | PG 17 ephemeral port `55998`、FORCE RLS `rolsuper=false`；既有 PG 測試 **21/21 通過**＋SQLite vs PG 核心 7 項情境 **7/7 完全一致**，正式庫零污染 |
| Gemini 429 語音備援驗證腳本與結果 | [voice_stability_check.py](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/scripts/voice_stability_check.py) / [voice_stability_result.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/voice_stability_result.json) | 零新增 API 費用；模擬 429 自動降級本機 Kokoro TTS（235,244 bytes WAV；熱呼 160.7 ms）＋MLX Whisper STT（準確轉寫；熱呼 305.9 ms），`CLOUD_PAUSE=600s`，Avatar 非阻塞降級確認 |

---

## 五、最終收斂六大交付文件清單

| 文件名稱 | 絕對路徑 | 角色與用途 |
|---|---|---|
| `FINAL_RESEARCH_REPORT.md` | [FINAL_RESEARCH_REPORT.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/FINAL_RESEARCH_REPORT.md) | 整合三階段研究、10 項稽核、P0/P1 修正、PG 與語音驗證之最終總研究報告 |
| `FINAL_PRESENTATION.md` | [FINAL_PRESENTATION.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/FINAL_PRESENTATION.md) | 24 頁正式畢業專題發表主簡報文案（對應 12 張核心圖表與講者備註） |
| `PRESENTATION_APPENDIX.md` | [PRESENTATION_APPENDIX.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/PRESENTATION_APPENDIX.md) | 技術附錄（公式、10 項稽核對帳表、P0/P1 修正前後比較、PG/語音數據、資料來源分類原則） |
| `FINAL_EVIDENCE_INDEX.md` | [FINAL_EVIDENCE_INDEX.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/FINAL_EVIDENCE_INDEX.md) | 本文件：跨分支、圖表、原始數據、腳本與測試之完整追溯索引 |
| `FINAL_QA.md` | [FINAL_QA.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/FINAL_QA.md) | 畢業專題口試與評審尖銳提問標準應答手冊（15 題） |
| `DEMO_CHECKLIST.md` | [DEMO_CHECKLIST.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/DEMO_CHECKLIST.md) | 正式展示前檢核、語音/Avatar 降級操作、安全腳本與現場避雷指南 |
| `PRE_DEPLOYMENT_ACCEPTANCE_REPORT.md` | [PRE_DEPLOYMENT_ACCEPTANCE_REPORT.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/PRE_DEPLOYMENT_ACCEPTANCE_REPORT.md) | 過渡候選 `281ae0a` 部署前驗收報告（揭露 6 項記憶退化與 7 檔 Manifest 不符） |
| `RELEASE_CANDIDATE_VERDICT.md` | [RELEASE_CANDIDATE_VERDICT.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/RELEASE_CANDIDATE_VERDICT.md) | 最終封版候選 `release/vocare-final-candidate` (`b9b0cb0`) 之正式 **Go** 封版判定書、整合／組員更新／回復指令 |
| `DEMO_AND_TEAMMATE_OPERATIONS_MANUAL.md` | [DEMO_AND_TEAMMATE_OPERATIONS_MANUAL.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/DEMO_AND_TEAMMATE_OPERATIONS_MANUAL.md) | 最終展示帳號、測試資料、Demo 順序、故障應變與組員實機部署手冊 |
| `release_b9b0cb0_voice_avatar_demo_e2e.json` | [release_b9b0cb0_voice_avatar_demo_e2e.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/release_b9b0cb0_voice_avatar_demo_e2e.json) | 直接於 `b9b0cb0` 實測之 Gemini 429 語音備援＋`check-avatar.sh` 9/9＋主要展示流程全鏈路 JSON 證據 |
| `release_b9b0cb0_agent_49_missing_artifacts.json` | [release_b9b0cb0_agent_49_missing_artifacts.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/release_b9b0cb0_agent_49_missing_artifacts.json) | `b9b0cb0` 完整 Agent 回歸之 49 項既有缺檔失敗留存紀錄（嚴格不計入通過） |

