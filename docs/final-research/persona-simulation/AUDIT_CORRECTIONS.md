# 14 天長期互動實驗數據一致性稽核與更正紀錄（AUDIT_CORRECTIONS）

稽核日期：2026-12-03。稽核程式：`scripts/audit_consistency.py`，完整稽核輸出：[consistency_audit.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/consistency_audit.json)。所有原始實驗數據（`all_turns.jsonl`、`all_turns.csv`、SQLite DBs）均原封不動保留。

## 1. 稽核發現與文字／表格更正清單

| 編號 | 稽核項目 | 原報告描述問題 | SQLite + JSONL 實證真相 | 更正處置 |
|---|---|---|---|---|
| **C-01** | **主實驗各角色 LinUCB 模型更新數** | `REPORT.md` 11.1 節表格誤植為 `P01:3, P02:4, P03:2, P04:7, P05:0`（雖加總同為 16，但單一角色欄位錯置） | 真實 `personalization.db` 之 `model_updated=1` 與 `linucb_arms.pull_count` 為：**P01=2, P02=2, P03=11, P04=1, P05=0**（合計 16 次，且 16 次全數真實改寫 `A` 與 `b` 矩陣，`total_pulls=16`） | 更正 `REPORT.md` 11.1 表格與 `FINAL_RESEARCH_REPORT.md` |
| **C-02** | **主實驗「凍結」定義精準化** | 易讓讀者誤以為主實驗關閉了 arms 更新 | 主實驗以正式展示版（`demo/vocare-final`）執行：**演算法架構、9 維特徵與超參數（α=0.7）凍結**，但線上學習未關閉（`model_frozen=False`，16 次更新真實改變 `A, b`）。真正完全凍結參數（`A=I, b=0, pulls=0`）者為獨立隔離之 `results/frozen-vs-learning/frozen_linucb/` 對照組 | 於 `REPORT.md` 與 `PRESENTATION.md` 明示架構凍結 vs 參數線上更新 |
| **C-03** | **提醒工具 14/19 細項加總** | 行文簡述列了建立 5/5、模糊澄清 1/1、查詢 7/8（合計 13），漏列 `reminder_cancel` 1/1 致加總看似差 1 | 完整 7 類：`reminder_create` 5/5 + `reminder_list` 7/8 + `reminder_fuzzy_time` 1/1 + `reminder_cancel` 1/1 (`P05-T13`) + `reminder_update` 0/2 + `reminder_cancel_confirm` 0/1 (`P05-T14`) + `reminder_duplicate_guard` 0/1 (`P05-T08`) = **14/19**；且明確說明 `P05-T13` 僅通過工具路由呼叫，`P05-T14` 實際未刪除 | 補齊全部 7 項於 `REPORT.md`、`PRESENTATION.md` 與最終報告 |
| **C-04** | **P05 策略分布與 CareScore 統計單位** | 未細拆 P05 79 次聊天來源，且未解釋 CareScore 149 筆狀態更新 vs 87 次送達差異 | P05 126 輪 = 47 輪未跑 LinUCB（非聊天 19、安全攔截 3、安全狀態跳過 25）＋ 79 輪全選 `conversation`（`default` 冷啟動平手保底 57、`care_rule` 15、`concern_rule` 7，實際學得推薦 = 0）。CareScore 87 為「實際送達關懷之對話輪數」，149 為 `observe()` 跨 146 輪發出的「記憶狀態更新事件數」（單輪可同時記錄上輪關懷 `no_answer` 與對其他記憶的主動提及/改善） | 完整寫入 `REPORT.md` 10、11 節與最終報告 |

## 2. 通過驗證之關鍵一致性項目

- **資料完全隔離**：`results/full/dbs`、`results/frozen-vs-learning/frozen_linucb/dbs`、`results/frozen-vs-learning/learning_linucb/dbs` 三組路徑完全分離，零共用資料庫。
- **Working Memory 缺席 Day 14 Active 之原因**：14 天全期間共實際建立 **13 筆** Working Memory（如 P04 `id=22`「使用者今天感到很累」建於 `12/06`、於 `12/07 00:00+08:00` 準時過期），至 Day 14 期末 **13/13 全數依設計自然過期**，故 Day 14 Active 為 0 筆。
- **任務分母算術 100% 一致**：總鎖定任務 `128` − 純情境觀察 `5`（`P04-T04/T05/T16/T20/T21`）= 有效評估 `123`；嚴格通過 `104` + 僅語意通過 `3`（`P01-T02`, `P05-T07`, `P05-T32`）= 語意總通過 `107`；加上未通過 `16` = `123`。
- **模擬時鐘行為效應鐵證（不僅時間戳落在視窗）**：14 天內實際觸發 35 筆記憶過期、42 次 CareScore `daily_limit`、9 次 `global_cooldown`、32 次 LinUCB `feedback_window_expired`（>30 分鐘）、15 次 `activity_cooldown_30min`、7 次 `refused_within_24h`，以及 7 筆相對模擬日期解析的提醒時間（唯一例外 `ConversationHistory.note_user_input()` 採 `time.monotonic()`，已於 `LIMITATIONS.md` 誠實記載）。
