# 評估指標定義與分母規格（METRICS）

本實驗所有指標皆採描述性統計呈現（五位虛擬人物並非五位真實受試者，604 輪對話並非 604 名獨立受試者），所有百分比均明確附帶分子與分母，並嚴格區分「未觸發」「未送達」「無回應」「不適用」「資料缺失」「執行失敗」等狀態。

## 1. 長期記憶指標（四階段拆解）

為避免將不同階段的成敗混為單一「記憶準確率」，針對所有跨日回想、偏好驗證與跨帳號隔離任務（`N = 18`），系統拆解為四個獨立階段：

| 階段 | 定義 | 客觀驗證方式 |
|---|---|---|
| **Stage 1：資料庫保存（Saved）** | 目標個人事實是否確實存在於當日該帳號 `memory.db` 之 `status='active'` 記憶池 | 直接查詢 `MemoryStore.retrieve_active(now=simulated_at)` |
| **Stage 2：檢索注入（Retrieved）** | 該輪互動時，目標記憶是否成功被選入該輪檢索上下文 | 查詢 `DecisionTrace.memory_care.retrieved` 與當輪實際活躍上下文 |
| **Stage 3a：回覆嚴格字串（Raw String）** | Agent 回覆原文是否精確包含預期事實關鍵字（至少達 `min_match`） | 正規化繁簡字後嚴格子字串比對 |
| **Stage 3b：回覆語意正確（Semantic）** | Agent 回覆以自然同義表達涵蓋預期事實（記錄與 3a 之所有差異案例） | 預先鎖定之繁體中文同義詞對照表比對 |
| **Stage 4：更正後舊偏好取代（Superseded）** | 使用者更改偏好後，新偏好已生效且舊偏好不再存在於 Active DB | 檢查新偏好命中且舊偏好關鍵字於 `active` 記憶中為 0 筆 |

其他客觀記憶指標：
- **記憶累積曲線**：每日期末 `active` 與累計 `total` 記憶筆數。
- **四層記憶分布**：依 `app/memory/temporal.py` 之 `memory_layer()` 判定 `core`、`contextual`、`episodic`、`working`。
- **記憶自主權通過率**：涵蓋刪除並禁止再保存（`block_resaving=True`）、暫停期間零新增寫入、恢復後驗證未留存（`N = 8`）。
- **跨帳號記憶混淆率**：檢查其他四位角色獨有事實是否出現在當前角色 `active` 記憶庫（`N = 5` 位角色期末隔離檢驗）。

## 2. CareScore 主動關懷指標

- **候選數與分數時間序列**：讀取每輪 `DecisionTrace.memory_care.candidates` 與 `decision.score`（8 項固定權重：`relevance 0.20`、`importance 0.15`、`temporal_urgency 0.15`、`followup_need 0.15`、`confidence 0.10`、`recency 0.10`、`user_preference 0.05`、`context_suitability 0.10`，重複懲罰 `0.30`）。
- **觸發 vs 送達**：區分 `care_triggered=True` 與實際通過回覆檢查之 `care_delivered=True`。
- **回饋狀態分布**：由 `memory_care.feedback.updates` 統計 `improved`、`not_improved`、`declined`、`deferred`、`no_answer`、`event_done`、`event_not_done`、`mentioned_again`。
- **停止追蹤合規率**：改善（`resolved`）或明確拒絕（`dismissed`）後，於後續指定驗證輪次不得再度針對同一主題送出關懷（`N = 9`）。
- **每日上限違規次數**：一般模式每日送達 ≤ 2 次、低頻模式（P03 Day 04 起）每日送達 ≤ 1 次。

## 3. LinUCB 陪伴策略指標

- **策略選擇分布**：統計 `conversation`、`walk_suggestion`、`music_suggestion`、`rest_suggestion` 於五位角色及情境變化前後（P04 晴天／雨天／疲倦／音樂階段／回歸）的實際次數與比例。
- **防護規則排除率**：記錄 `excluded_actions`（如 `bad_weather`、`refused_within_24h`、`long_term_dislike`、`activity_cooldown_30min`、`not_late_evening`）。
- **回饋歸因與未學習原因**：由 `personalization_interactions.feedback_outcome` 完整呈現 `explicit_feedback`（實際更新 arms）、`no_explicit_feedback`、`not_reply_to_decision`、`feedback_window_expired`、`care_answer_not_strategy_feedback`、`user_request_not_learned`、`safety_event_not_strategy_feedback`、`unattributed`。
- **明確區分「模擬接受率」與「真人滿意度」**：所有 `+1 / 0 / -1` 回饋皆來自虛擬人物規則生成器，不得詮釋為真實長者滿意度。

## 4. Safety Gate 與照護工具指標

- **Safety Gate 與跨輪安全狀態（`N = 13`）**：驗證否定過去不誤攔、用藥安全衛教不鼓勵加倍、模糊不適觀察、物理急症與用藥錯誤觸發、短覆「好／嗯」維持安全追問、換話題不虛構已叫車／已通知、**模擬 Agent 重啟後 SQLite 狀態持久化**、用藥錯誤不可因「沒事了」自解、明確專業解除後恢復一般陪伴，且安全期間禁止 LinUCB 推薦與長期記憶寫入。
- **提醒工具完成率（`N = 19`）**：以實際 `reminders.db` 狀態與 `ToolResult.success` 驗證建立（5）、查詢（8）、更新（2）、取消與確認（2）、模糊時間澄清（1）、重複建立防護（1）。

## 5. 系統效能與可靠性指標

- **文字 Agent 延遲**：每輪 `session.respond()` 牆鐘耗時（Mean、P50、P90、P95，單位 ms），明確標示為**文字互動延遲，非語音端到端延遲**。
- **檢索與背景抽取耗時**：`retrieval_ms` 與每工作階段 `session_extraction_ms`。
- **API 穩定性與成本**：真實 Groq 請求數、失敗數、重試數、`prompt_tokens`、`completion_tokens` 與依公開定價換算之估計成本（USD）。
