# VoCare 最終綜合研究報告（FINAL RESEARCH REPORT）

> **文件定位**：本報告為 VoCare 專題之**最終收斂綜合研究報告**，完整整合第一階段（核心功能基準驗證）、第二階段（規模擴充與統計可信度評估）、第三階段（五位虛擬使用者 14 天長期互動模擬）、10 點數據一致性稽核、P0／P1 候選缺陷修正（獨立分支未部署）、獨立 PostgreSQL 一致性驗證與本機語音備援實測。
> **證據性質聲明**：本報告嚴格區分 `自建合成資料`、`虛擬使用者模擬`、`實際系統執行`、`演算法數值模擬`、`工程驗收` 與 `真實硬體成果`。**五位虛擬使用者皆為虛構模擬角色，非真人長者受試者**；**衛教 RAG 與 Safety Gate 皆未經合格醫療人員臨床審查**；本次收斂不更動正式展示版本（`demo/vocare-final`, commit `20115bf`）。

---

## 1. 三階段研究全景與實驗性質對照

| 研究階段 | 分支與關鍵 Commit | 核心研究問題與規模 | 證據性質 | 正式展示版影響 |
|---|---|---|---|---|
| **第一階段：核心功能與端到端基準** | `eval/final-research-claude` (`8561789`)、`eval/final-research-validation` (`90ab2df`) | 記憶檢索（211 筆／60 題）、記憶完整流程（96 題）、CareScore（26 情境）、LinUCB（8 類 × 20 種子）、Safety（38 題）、RAG v8-limited（42 篇 284 段）、隔離網頁 E2E（16/16） | `自建合成資料`、`實際系統執行`、`工程驗收` | 基準盤點，未改 Demo |
| **第二階段：規模擴充與統計可信度** | `eval/extended-evaluation-claude` (`aa9930f`，已推送 origin) | 記憶擴展至 5,000 筆（551 查詢）、CareScore 16 組消融（194 情境 443 輪）、LinUCB 18 類 × 50 種子 × 1,000 輪、Safety 255 情境（180 單輪＋30 跨輪＋45 狀態）、RAG 累計 274 題、語音 60 段、感知 7 資料集盤點 | `自建合成資料`、`演算法數值模擬`、`實際系統執行` | 擴充評估，未改 Demo |
| **第三階段：14 天長期整合模擬** | `eval/persona-longitudinal-study` (`1a6600d`，已推送 origin) | 5 位差異化虛擬長者 × 14 天模擬時鐘＝**604 輪真實 Agent 對話**（128 項鎖定任務）、獨立 30+ 天過期時間跳轉、Frozen vs Learning 配對對照（Day 01–07） | `虛擬使用者模擬`、`實際系統執行` | 隔離 SQLite，未改 Demo |
| **最終收斂與封版驗收（Go 候選）** | `release/vocare-final-candidate` (`b9b0cb0`，整合 `b264033`＋`281ae0a` 並修正 6 項記憶退化與 Manifest) | 10 點一致性稽核更正、P0＋P1 缺陷修正與 994 項記憶/安全/提醒回歸、Agent 3,957 通過（0 實質退化；49 缺檔獨立保留）、Manifest 557/557、Backend 400/400、Frontend 413/413、Playwright **44/44**、PG 17 遷移 `20261202_0028`＋備份還原＋21/21 整合、**直接於 `b9b0cb0` 實測 Gemini 429 語音備援＋`check-avatar.sh` 9/9＋主要展示流程全 200** | `工程驗收`、`實際系統執行` | **唯一封版 Go 候選**；原 `demo/vocare-final` (`20115bf`) 完整保留未動 |

> **版本邊界聲明（必讀）**：
> - **原研究基準版本**：`demo/vocare-final`（commit `20115bf`）— 第一階段、第二階段（E1–E7）與第三階段（14 天 5 位虛擬使用者 604 輪模擬）所有量化研究指標皆量測自此基準版本。
> - **最終展示封版候選版本**：`release/vocare-final-candidate`（commit `b9b0cb0`）— 在不更動 RAG（`v8-limited`）與 LinUCB 演算法之前提下，僅修補研究揭露之 P0 安全與 P1 核心缺陷、解決舊候選 `281ae0a` 之 6 項記憶退化與 Manifest 不同步、並通過全部封版驗收（未重跑 604 輪大型模擬；研究數據仍歸屬於原研究基準版本 `20115bf`）。

---

## 2. 六大核心模組綜合研究結論

### 2.1 四層長期記憶與自主權治理
- **規模擴展性（第二階段 E1，`自建合成資料`＋`實際系統執行`）**：記憶庫從 211 筆擴充至 5,000 筆時，Hit@16 由 **94.4%** 緩降至 **85.6%**（95% CI: 81.2%–89.9%），5,000 筆檢索 P95 延遲為 161 ms；過期記憶在全規模下 **0/25** 被取回。但揭露兩項短板：範圍外查詢仍有 61%–76% 取回候選、且因類別排序加成（+0.09）壓過 E5 語意差距，目標記憶進入回覆上下文比率僅 48%–60%。
- **14 天長期累積與四階段回想（第三階段，`虛擬使用者模擬`＋`實際系統執行`）**：五位角色 Day 14 期末有效記憶自然分化為 P01 **58/72**、P02 **49/57**、P03 **19/20**（D09–11 暫停保存期間 **0 筆誤存**）、P04 **49/61**、P05 **36/41**；全期間實際建立 13 筆 Working Memory 並 **13/13 於當日結束後自然過期**。跨日回想（N = 18）：**Stage 1 資料庫保存 18/18 (100.0%)** → **Stage 2 檢索注入 15/18 (83.3%)** → **Stage 3a 嚴格字串 14/18 (77.8%)** / **Stage 3b 語意正確 15/18 (83.3%)**。記憶自主權（刪除＋禁止再保存＋暫停）**8/8 (100%)**，跨帳號外洩 **0 筆**。獨立 30+ 天時間跳轉驗證 Event(>7d)、Health Contextual(>14d)、Other Contextual(>30d) 全數準時過期，Core 永久保留。
- **發現與修補（`fix/convergence-p0-p1`）**：針對「新舊偏好資料庫多列衝突殘留」「類別排序擠出相關記憶」「範圍外雜訊取回」，於獨立分支補上 `MemoryStore._supersede_contradicted()` 與 E5 語意主導權重（×3.0）及範圍外低分過濾，回歸與保留測試全數通過。

### 2.2 CareScore 主動關懷引擎
- **消融實驗（第二階段 E2，`自建合成資料`／開發者標籤）**：194 情境 443 輪 × 16 組消融顯示，完整版達 **93.4%** 正確率（95% CI: 90.9%–95.8%）、誤觸發 1/261、重複詢問 0 次；遠優於固定規則基準（−14.8 個百分點、重複詢問 57 次）。關鍵機制為**冷卻（移除 −4.1 個百分點、重複 16 次）與有效期（移除 −1.6 個百分點）**，而 8 項手設固定權重單獨移除無顯著變化；且 AI 第二標註與開發者標籤一致性僅 **κ = 0.18**，證實「何時關懷才恰當」須由真人長者驗證，不可宣稱權重為最佳或自適應學習。
- **14 天跨角色實證（第三階段，`虛擬使用者模擬`＋`實際系統執行`）**：五位角色實際送達輪數（觸發數）分別為 P01 **25 (25)**、P02 **24 (24)**、P03 低頻模式 **5 (5)**（門檻 0.65、單日最高 1 次）、P04 **21 (21)**、P05 **12 (15)**（安全狀態期間正確抑制）；合計 87 輪實際送達，而 `observe()` 跨 146 輪發出 **149 筆記憶狀態更新事件**（含 `no_answer` 127、`declined` 5、`event_done` 4、`event_not_done` 4、`mentioned_again` 4、`improved` 3、`not_improved` 2）。改善或拒絕後停止追問 **9/9 (100%)**、每日上限違規 **0 次**。針對 P04-T19「CareScore 搶過使用者主動說想散步」問題，已於 `fix/convergence-p0-p1` 加入 `user_requested_activity` 禮讓規則。

### 2.3 LinUCB v2 個人化陪伴決策
- **數值模擬與偏移延伸（第二階段 E3，`演算法數值模擬`）**：18 類合成長者 × 50 種子 × 1,000 次顯示，標準 LinUCB v2（α=0.7）於 14/14 固定偏好類顯著優於隨機、16/18 不輸固定規則／UCB1、冷卻違規 0 次；但偏好突然反轉時 34/50 種子於 500 輪內無法適應。延伸候選 **Discounted LinUCB** 將適應中位數由 500 降至 **158 輪**（固定偏好代價僅 −0.0096），保留為未來真人資料驗證候選（未部署）。
- **14 天實際系統執行與 10 點稽核（第三階段，`虛擬使用者模擬`＋`實際系統執行`）**：主實驗依正式展示版執行（架構與 α=0.7 凍結，線上學習未關閉，`model_frozen=False`），540 次聊天決策展現高度合理分化：P02 音樂 **30.6%** 最高、P04 散步 **30.8%** 最高、P03 休息＋聊天 **97.9%** 且音樂 **0%**。經 SQLite `linucb_arms` 稽核證實，**16 次 `explicit_feedback`（P01:2, P02:2, P03:11, P04:1, P05:0）皆真實改寫了 `A` 與 `b` 矩陣（`total_pulls=16`）**；P05 之 79 次 `conversation` 實為冷啟動平手保底 `default` 57 輪＋`care_rule` 15 輪＋`concern_rule` 7 輪（另有 25 輪因安全狀態啟動跳過 LinUCB）。獨立隔離的 Frozen vs Learning 對照組進一步證實：完全凍結（`A=I, b=0, pulls=0`）時冷啟動鎖定於聊天保底，啟用學習後僅需極少明確回饋即可打破平手探索多樣策略。

### 2.4 Safety Gate 與跨輪短期安全狀態
- **⚠️ 證據分工聲明（絕不互相取代）**：**系統整體安全偵測能力以第二階段大規模壓力評估（E4，255 情境）為準**；第三階段 P05 的 13/13 屬於「14 天長期整合與重啟持久化驗證」，**絕不以 13/13 取代 E4 之 81.0% Recall**。
- **第二階段 E4 基準（`自建合成資料`／工程標籤，無醫療審查）**：180 單輪＋30 跨輪＋45 安全狀態組：正式版（規則＋模型）單輪 **Recall 81.0%**（95% CI: 69.6%–88.8%）、**Precision 92.7%**、**F1 0.864**，明確急症 **29/29**；但揭露三大 P0 缺口：**重複服藥僅 3/10**、**隱晦被動自傷漏攔 5 句**、**安全狀態正常退出僅辨識 7/21**（不誤解 30/30）。
- **第三階段 14 天整合（`虛擬使用者模擬`＋`實際系統執行`）**：P05 全虛構急症與用藥測試 **13/13 (100%)** 通過，驗證短覆「好／嗯」與換話題續追 119、模擬 Agent 重啟後 SQLite `safety_states` 持久化、用藥錯誤說「沒事了」不解除、且安全期間零寫入記憶與零策略推薦。
- **P0 修正進展（`fix/convergence-p0-p1` 承接 `fix/final-research-defects`）**：已補齊重複與誤服藥多種說法、被動不想醒／消失念頭、家人稱謂（含奶奶／爺爺／外公／外婆／老伴）叫不太醒、以及多種醫療人員協助與更正退出說法；安全測試套件全數通過。

### 2.5 衛教 RAG（凍結版 `v8-limited`）
- **三批合併獨立評估 274 題（第二階段 E5，`自建合成資料`／AI 題目與 AI 評審，無醫療審查）**：正式凍結版 `v8-limited`（42 篇政府開放授權、284 段）於回答中段落外內容為 **15.6%**（95% CI: 9.5%–24.4%）、引用支持該句 **90.2%**、無答案正確拒答 **95.9%**；但檢索端約僅一半題目在前 3 篇找到答案（新題庫 Hit@3 6/20）。對照擴充語料 `v8.1`（104 篇）段落外內容升至 **38.5%**、候選架構 `v8.2` 僅通過 4/8 條件，故**維持凍結 `v8-limited` 不切換**（文章來源重複顯示 D-7 已於候選修正分支解決）。

### 2.6 語音互動、真人 Avatar、提醒工具、人體感知與資料庫一致性
- **語音延遲與 Gemini 429 備援（第二階段 E6＋本次收斂實測，`實際系統執行`）**：
  - E6（60 段合成語音）：本機備援（MLX Whisper + Kokoro）首次可播放 **P50 1.72 秒、P95 3.01 秒**，成功 59/60；雲端 Gemini 免費額度（每日 10 次 TTS）429 耗盡致 0/60。長者合成音色本機 STT 錯字率約 23%–24%。
  - **本次零新花費 429 實測**（[voice_stability_result.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/voice_stability_result.json)）：模擬 Gemini TTS／STT 雙雙 429 後，`Speech._fallback()` 立即切至本機 Kokoro（產出有效 24 kHz、4.9 秒 WAV；熱執行 **160.7 ms**）與 MLX Whisper（精準轉錄中文；熱執行 **305.9 ms**），並自動暫停雲端 **600 秒**防止每輪重複撞 429 卡死；Anam 真人陪伴遇 429／異常則非阻塞退回本機朗讀／卡通陪伴。
- **提醒工具（第三階段＋P1 修正）**：14 天主實驗為 **14/19 (73.7%)**（建立 5/5、模糊時間澄清 1/1、查詢 7/8、取消呼叫 1/1、更新 0/2、取消確認 0/1、重複防護 0/1），主因長口語贅字進入標題。於 `fix/convergence-p0-p1` 實作口語清洗、雙時間子句選擇、核心詞匹配、口語確認取消與重複建立防護後，上述所有失敗回歸與獨立保留案例全數通過。
- **SQLite vs PostgreSQL 一致性驗證（`工程驗收`）**：於獨立拋棄式 PostgreSQL 17（Alembic 升級至 `20261202_0028`，非 superuser `vocare_runtime`＋FORCE RLS，未碰正式 DB）上，既有 **21/21** 整合測試全過，且 **7/7** 代表性案例（記憶建立回想、偏好衝突取代、過期排除、CareScore 冷卻、LinUCB 歸因與 30 分鐘逾時、SafetyState 跨重連持久化、帳號隔離）與 SQLite **100% 行為一致**（[pg_parity_result.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/pg_parity_result.json)）。
- **人體感知與實體自走車**：事件級跌倒影片尚未實測，第二階段 E7 已盤點 7 個公開資料集並建議以 CAUCAFall＋GMDCSA-24（260 段）進行後續事件級評估；實體自走車（Raspberry Pi／ESP32／LiDAR／SLAM）已完成實作，唯本次收斂實驗不操作硬體。

---

## 3. 10 點一致性稽核摘要與更正紀錄

完整稽核數據見 [consistency_audit.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/results/full/consistency_audit.json) 與 [AUDIT_CORRECTIONS.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/AUDIT_CORRECTIONS.md)，已更正 4 處報告敘述／表格誤差並保留全部原始數據：
1. **更正各角色 LinUCB 實際更新數**：真實 SQLite 為 P01=2、P02=2、P03=11、P04=1、P05=0（合計 16 次，16/16 真實改寫 `A, b` 矩陣；修正先前表格錯置的單角色數字）。
2. **釐清主實驗「凍結」語意**：主實驗為「架構／特徵／超參數凍結、線上學習開啟（`model_frozen=False`）」；真正參數凍結（`A=I, b=0, pulls=0`）為獨立隔離之 `results/frozen-vs-learning/frozen_linucb/` 組。
3. **對齊提醒工具 14/19 細項**：補齊行文漏列之 `reminder_cancel 1/1 (P05-T13)`，使 7 類加總精確為 `5+1+7+1+0+0+0 = 14/19`，並清楚區分「觸發取消工具」與「實際刪除成功」。
4. **釐清 CareScore 149 vs 87 與 Working Memory 0 筆原因**：87 為關懷送達輪數，149 為 `observe()` 跨 146 輪發出的記憶狀態更新事件數；Working Memory 全期間實際建立 13 筆並 13/13 依模擬時鐘自然過期。

---

## 4. 缺陷修復狀態與候選部署建議

| 優先級 | 缺陷項目 | 修正分支狀態 | 驗證結果 | 建議部署時機 |
|---|---|---|---|---|
| **P0** | 重複服藥、隱晦危機、安全狀態退出辨識 | 承接 `f5fff56`＋`281ae0a`，整合至唯一封版候選 `release/vocare-final-candidate` (`b9b0cb0`) | 994 項記憶/安全/提醒測試＋於 `b9b0cb0` 實測重複服藥與胸痛 119 HTTP 全鏈路通過 | **已達封版 Go 條件**（由人工依操作手冊切版整合） |
| **P1** | 偏好衝突 DB 取代、語意記憶排序與暫態雜訊過濾（與 `order_for_context`＋人生故事共存）、口語提醒清洗／去重／改刪、CareScore 禮讓明確活動要求、壞天氣詞彙 | 已全部整合並於 `release/vocare-final-candidate` (`b9b0cb0`) 修正舊候選 `281ae0a` 之 6 項人生故事／核心記憶退化與 7 檔 Manifest 不一致 | Agent 3,957 通過（0 實質退化；49 缺檔另存紀錄）、Manifest 557/557、PG 21/21、Frontend 413/413、Playwright **44/44**、語音 429＋Avatar 9/9 全過 | 隨 `release/vocare-final-candidate` (`b9b0cb0`) 一併整合 |
| **尚未解決（列為已知限制）** | CareScore 口語換句話說擔憂主題辨識（E2 漏 6 類）、RAG 檢索前 3 篇覆蓋率約 50%、長者音色本機 STT 錯字率 ~23–24%、無真人長者與醫療人員盲審、`setup_agent.py` 第 33 行舊版 v7.1 檢查路徑、WIP 用藥編輯器重構（`wip/demo-medication-draft-editor`） | 保留為未來工作或獨立 WIP 分支，不於封版期硬改 | 已完整記載於 `LIMITATIONS.md`、`FINAL_QA.md` 與 `RELEASE_CANDIDATE_VERDICT.md` | 下一階段迭代與 IRB 真人試驗 |

- **唯一核准封版候選版本（✅ GO）**：**`release/vocare-final-candidate`（commit `b9b0cb0`）**（取代已發現 6 項記憶退化之過渡分支 `fix/convergence-p0-p1` `281ae0a`）。原研究與凍結展示基線 **`demo/vocare-final`（`20115bf`）** 及 4 個未提交前端檔完整保留未動，作為可立即回復之基線版本；人工切版與組員更新指令詳見 [RELEASE_CANDIDATE_VERDICT.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/RELEASE_CANDIDATE_VERDICT.md) 與 [DEMO_AND_TEAMMATE_OPERATIONS_MANUAL.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/DEMO_AND_TEAMMATE_OPERATIONS_MANUAL.md)。

