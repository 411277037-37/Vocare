# VoCare 記憶驅動的混合式自適應關懷引擎

> 這份文件和開發機「語音模型/docs」同一份。文中的程式路徑（`app/…`、`scripts/…`、`tests/…`）指 Agent 資料夾：開發機的「語音模型」或本 repo 的 `agent-patches/runtime`；`evaluation/results/…` 只保存在開發機。

版本：2026-12-01（第一版 2026-11-30）。讀者：專題組員、指導老師、論文讀者。
本文件描述**已實作並驗證過**的內容；沒做到的放在第 19、20 節，不畫在架構圖裡。
沒有換模型（記憶抽取仍是 Groq `openai/gpt-oss-120b`，向量仍是 `intfloat/multilingual-e5-small`，LinUCB 演算法不變），
沒有建平行的記憶庫，既有 API 只增加欄位。

---

## 1. 研究動機

長者陪伴系統常見兩個極端：完全不記得長者說過什麼，或記得了卻不分時機、不分新舊地一直提起。
例如長者前天說睡不好，今天一開口就被問「睡得好嗎」；昨天已經說好多了還被追問；或在他問問題時被打斷。
VoCare 想做到：記得長者說過的事、知道這件事現在還算不算數、挑對時機溫和地問一句，
並從長者對陪伴方式的明確回應中，慢慢學到他喜歡哪種陪伴。

## 2. 問題定義

給定長者在一輪對話中說的話、長期記憶、（經同意的）Apple 健康與生活回報、過去的關懷與回饋，系統每一輪要決定：

1. 安全上是否必須走固定的安全流程（優先於一切）；
2. 有沒有一件仍有效、值得、而且這個時機適合關心的記憶事項（最多一件）；
3. 在規則允許的陪伴策略中選哪一種（聊天、休息、音樂、活動）；
4. 長者的下一句話是不是對策略的明確回饋，要不要、以及用什麼情境更新模型。

限制：不做醫療診斷、不調整用藥、不發背景通知、沒回應不算負回饋、模擬結果不宣稱為真人成效。

## 3. 整體系統架構

```mermaid
flowchart LR
  subgraph Phone["長者的 iPhone"]
    SC["VoCare Health Sync 捷徑"]
  end
  subgraph Web["瀏覽器（React／Vite）"]
    UI["長者端：對話、記憶中心、AI 決策分析<br/>家屬端：照護中心"]
  end
  subgraph Backend["網頁後端（FastAPI :8000）"]
    AUTH["登入與授權"]
    AH["Apple 健康同步與摘要<br/>app/apple_health.py"]
    LR["生活回報與每日摘要"]
    SIG["情境訊號<br/>app/companion_signals.py"]
    PROXY["Agent 代理 /assistant/*<br/>（本人限定）"]
  end
  subgraph Agent["Agent（語音專案 :5187）"]
    PLAN["規劃器與 Safety Gate"]
    EXE["Executor"]
    MEM["長期記憶與時效 app/memory"]
    CARE["主動關懷 app/care"]
    BANDIT["LinUCB 與影子模型<br/>app/personalization"]
    LLM["Groq 回覆與回覆檢查"]
    TRACE["DecisionTrace"]
    SPEECH["STT／TTS"]
  end
  DB[("PostgreSQL 17<br/>public／vocare_agent（RLS）")]
  SC -->|"同步憑證"| AH
  UI --> AUTH
  UI --> PROXY
  AH --> SIG
  LR --> SIG
  SIG --> PROXY
  PROXY -->|"/respond 附 device_health 與 context_signals"| PLAN
  PLAN --> EXE
  EXE --> MEM
  EXE --> CARE
  EXE --> BANDIT
  EXE --> LLM
  EXE --> TRACE
  PROXY --> SPEECH
  Backend --> DB
  Agent --> DB
```

| 面向 | 之前 | 現在 |
|---|---|---|
| 期限起算 | 抽取當下（persistence 0 用 `now`，存進去就到期） | 說話當下，Asia/Taipei；四層各有期限 |
| 事件 | 時間過後 1 天到期，像是「已經做完」 | 時間過後 7 天，標示「尚未確認結果」 |
| 主動關懷 | 無 | 使用者開啟的聊天中，最多一件，經 CareScore、冷卻與時機判斷 |
| LinUCB | 6 特徵＋截距 | 正式 v2：8 特徵＋截距；影子 v3：13 特徵＋截距 |
| 回饋 | 規則 v1 | 規則 v2（關懷回答與話題拒絕不算策略回饋） |
| DecisionTrace | 安全、路由、工具 | 另有 `memory_care`、`adaptive`（只有 ID、數字、原因碼） |
| 健康資料 | 只有給回覆模型的文字摘要 | 另有只有數字的情境訊號（同一個同意） |
| 使用者控制 | 查看、修正、刪除、暫停保存 | 另有關懷開關、少問一點、單筆不再問起、AI 決策分析 |

## 4. 模組責任與資料流

| 模組 | 檔案 | 責任 |
|---|---|---|
| 記憶時效與分層 | `app/memory/temporal.py` | 四層、各層期限、事件階段 |
| 記憶儲存 | `app/memory/storage.py` | 寫入、更新、衝突、到期、刪除與修正（含關懷狀態同步） |
| 主動關懷 | `app/care/{config,rules,storage,service}.py` | 候選、CareScore、冷卻、回答分類、固定關懷問句保底 |
| 情境訊號（後端） | `backend/app/companion_signals.py`、`apple_health.py` | 只有數字的 Apple 健康（需同意）與生活回報訊號 |
| 健康特徵 | `app/personalization/wellbeing.py` | 訊號轉成 5 個 0–1 特徵與資料品質紀錄 |
| 策略選擇 | `app/personalization/{service,context,linucb,storage,schemas,reward}.py` | 允許策略、LinUCB、影子模型、回饋規則 v2 |
| 決策分析 | `app/personalization/insights.py`、`frontend/app/adaptive-insights.tsx` | 只讀實際紀錄的展示頁 |
| 整合 | `app/agent/executor.py`、`app/integration/server.py` | 每輪流程、送達確認、trace |
| 資料庫 | migration `20261201_0026`、`20261201_0027` | 關懷狀態、偏好、決策版本與來源、trace 欄位（只新增、可重跑） |

## 5. 記憶分類與四層生命週期

六大分類（記憶中心看到的分類）不變；四層是後端的時效觀點，兩者獨立。

| 層 | 內容 | 期限 |
|---|---|---|
| core | 家人是誰、長期喜好、生活事實、慢性病、過敏 | 不自動到期，長者修正或刪除才變 |
| contextual | 近期身體狀況、持續的心情、近期生活變化 | 症狀與心情 14 天，其他 30 天 |
| episodic | 事件、往事 | 有時間：事件後 7 天；只有日期：該日之後一週；模糊時間：45 天且不捏造日期；往事不到期 |
| working | 只限今天的狀態 | 台北時間當天結束（至少 6 小時）；「現在…」這類此刻狀態 3 小時 |

```mermaid
stateDiagram-v2
  state "待整理（背景抽取，每批最多 5 輪）" as pending
  state "active 有效" as active
  state "superseded 已被取代（保留來源）" as superseded
  state "expired 已到期" as expired
  state "deleted 已刪除" as deleted
  [*] --> pending: 長者說的話
  pending --> active: 抽取與保存判斷通過，依說的時候與分層算期限
  active --> active: update 同一件事（延長期限）或長者修正（關懷狀態重設）
  active --> superseded: conflict 被新說法取代
  active --> expired: 到期（事件過了只標示尚未確認結果）
  active --> deleted: 長者刪除（關懷狀態一併刪除，不會被背景任務寫回）
  expired --> [*]
  superseded --> [*]
  deleted --> [*]
```

衝突時保留舊紀錄（superseded）與最初原話；健康內容只是長者提過的事，不是確診。
「好多了」會結束對應的關懷；之後才由背景整理出、但比「好多了」更早說的同主題紀錄，不會重新打開關懷。

## 6. 記憶時效規則與版本

| 版本 | 規則 | 驗證 |
|---|---|---|
| v1（2026-09-22 正式結果） | persistence 0 存進去就到期；暫時資訊 30 天；精確事件後 1 天 | 5/5（只在舊程式成立） |
| v2（2026-11-30 起） | 第 5 節四層規則；所有時間以「說的時候」與 Asia/Taipei 計算 | 7/7（`memory_expiration_cases_v2.json`） |

跨午夜、日期變更、相對時間與過期邊界都有測試（例：深夜 23:50 說「明天」、當天 23:59 與隔天 00:00 的到期）。
舊資料不自動重算；`scripts/memory_lifetime_migration.py` 預設只預覽。示範帳號 176 筆中 51 筆會改變
（12 筆會從過期變回有效、5 筆會變過期、10 筆「只有日期」的事件由舊期限推回日期），結果在
`evaluation/results/memory_lifetime_migration_dryrun_20261201/`；套用必須指定 ID 清單並先寫備份檔，永遠不動已被取代的紀錄。

## 7. Apple 健康與生活回報整合

```mermaid
flowchart LR
  IP["iPhone 捷徑"] -->|"專屬憑證、去重、數量上限"| SYNC["/health/apple/sync"]
  SYNC --> M[("health_measurements")]
  M --> SUM["今日回報、七日趨勢、家屬照護中心<br/>睡眠跨午夜、階段合併、多裝置只算一次"]
  M --> CV["companion_summary 文字摘要"]
  M --> CS["companion_signals 數字<br/>昨晚睡眠對比本人近 14 晚中位數<br/>目前步數對比過去同一時段中位數"]
  LIFE["生活回報：飲水、用餐、睡眠、不適"] --> DR["daily_report_signals<br/>缺值保持 null；飲水目標為體重乘以 25 ml"]
  CV --> CONSENT{"長者在 iPhone 同意聊天參考摘要？"}
  CS --> CONSENT
  CONSENT -->|"是"| RESP["/respond 附上"]
  CONSENT -->|"否"| NONE["不附 Apple 健康"]
  DR --> RESP
  RESP --> AG["Agent：健康狀態摘要（規劃器需要時）<br/>健康特徵給影子 LinUCB 與睡眠關懷相關度"]
```

- 心率與血壓不進入特徵（不用來推論情緒、疾病或風險）。
- 沒有飲水紀錄不是「沒喝水」，沒有睡眠紀錄不是「睡 0 小時」，沒有回報不是「發生危險」：缺值一律是 0 加 missing 標記。
- 累積值依時段比較：早上 10 點的步數和過去每天早上 10 點前比，飲水和「到現在應達成的比例」比。
- 每輪附上、每輪結束清除，不快取到下一輪或其他長者；撤銷連結後下一輪起就不再附上。
- 端對端已驗證：同步合成睡眠樣本並同意後，下一輪 trace 的資料來源為 `apple_health: ok`；未同意時為 `no_consent`，對話照常。

## 8. Context Feature 定義及資料來源

| 版本 | 特徵（皆為 0–1） | 來源 | 用途 |
|---|---|---|---|
| v1 | time_of_day、fatigue、recent_health_flag、walking_preference、recent_activity、previous_acceptance_rate | 時間、這句話、記憶、對話健康觀察、回饋紀錄 | 原有 |
| v2 | ＋care_need（本輪可關懷候選的最高 CareScore）、care_receptivity（過去回答關懷而非拒絕的比例） | 關懷模組 | **正式選擇（目前）** |
| v3 | ＋sleep_shortfall、activity_shortfall、hydration_shortfall、reported_discomfort、wellbeing_data_coverage | Apple 健康（需同意）、生活回報 | **影子模型，只觀察不決定** |

```mermaid
flowchart TB
  T["這句話與時間"] --> F["v2 特徵（正式）"]
  MEMS["有效記憶與 E5 相似度"] --> CARE["關懷候選與 CareScore"]
  HIST["關懷歷史 memory_care_state"] --> CARE
  CARE --> F
  FB["策略回饋紀錄"] --> F
  AHS["Apple 健康訊號（需同意）"] --> W["健康特徵與資料品質"]
  DRS["生活回報訊號"] --> W
  F --> V3["v3 特徵（影子）"]
  W --> V3
  W -->|"只影響睡眠事項的相關度"| CARE
  AUTHZ["授權與安全狀態"] --> GATE["Safety Gate 與允許策略規則"]
  F --> PROD["正式 LinUCB"]
  V3 --> SHADOW["影子 LinUCB"]
  GATE --> PROD
  GATE --> SHADOW
```

前處理：數值限制在合理範圍（例：步數 0–200,000、睡眠 0–24 小時，超出視為無效）、缺值標記、新鮮度
（同步超過 36 小時、睡眠結束超過 30 小時視為過期）、資料來源（Apple 健康／本人回報）、授權（沒同意就沒有 Apple 健康）、
重複樣本由後端去重；特徵版本（`schemas.FEATURE_SCHEMAS`，只增不改順序）與模型版本（如 `linucb-v2-d9-a0.7`）每筆決策都記錄。
沒有把記憶文字變成 LinUCB 特徵。

## 9. Safety Gate

安全規則永遠在 CareScore 與 LinUCB 之前，且不交給探索式策略決定：

- 規劃器的緊急規則與安全判斷命中時（胸痛、呼吸困難、輕生等），直接回固定安全回覆（含 119），
  **不看關懷、不選策略**，trace 記為 `safety_first`。
- 跌倒、輕生字句、緊急規則、正在說身體或心情、寂寞、長者在提問或請求、說「不想談」、工具回合、照片聊天：
  這一輪不開啟主動關懷（`care_block_reason`）。
- 允許策略規則：目前在說不舒服 → 只能聊天（疲累可休息）；觸發關懷 → 只能聊天；疲累 → 不提議活動；
  近期身體狀況 → 不提議活動；壞天氣 → 不提議外出；30 分鐘內提議過活動 → 不再提議。被排除的策略與原因都寫進 trace。
- 用藥名稱、劑量、時間、補服與停藥由既有的確定性提醒規則處理，不在 LinUCB 的動作集合裡。
- 沒有其他合適策略時保留「聊天」（最保守），不強制推薦活動；睡得少、步數少、飲水紀錄少本身不被當成醫療危險。

```mermaid
flowchart TB
  IN["長者這句話"] --> SG{"Safety Gate 命中？"}
  SG -->|"是"| SAFE["固定安全回覆（含 119）<br/>不關懷、不選策略，trace：safety_first"]
  SG -->|"否"| ROUTE["規劃路由"]
  ROUTE --> OBS["關懷 observe：回答上一題或自己說好了"]
  OBS --> BLOCK{"care_block_reason 或剛回答過？"}
  BLOCK -->|"有"| NOCARE["這一輪不關懷"]
  BLOCK -->|"無"| EVAL["CareScore 評估"]
  EVAL --> ALLOW["允許策略規則"]
  NOCARE --> ALLOW
  ALLOW --> LIN["LinUCB（與影子模型）"]
  LIN --> GEN["LLM 回覆與回覆檢查"]
  GEN --> FALL{"觸發的關懷有問到？"}
  FALL -->|"沒有"| FIX["固定關懷問句取代結尾問句"]
  FALL -->|"有"| OUT["回覆"]
  FIX --> OUT
  OUT --> DEL["顯示或播放完成後才記為送達"]
  DEL --> TR["DecisionTrace"]
```

## 10. CareScore 公式、權重與限制

CareScore = 0.20·Relevance + 0.15·Importance + 0.15·TemporalUrgency + 0.15·FollowUpNeed + 0.10·Confidence
＋0.10·Recency + 0.05·UserPreference + 0.10·ContextSuitability − 0.30·RepetitionPenalty（每項 0–1，正權重合計 1，結果截在 0–1）。
門檻 0.55；時機適合度低於 0.5 不問。權重是人工設定的保守初始值，**沒有用資料調校，不是最佳權重**（`app/care/config.py`）。

Relevance：E5 相似度從 0.85 起算（實測無關句子也有 0.82–0.84），或同一主題、同一個人；
睡眠事項在 Apple 健康或生活回報顯示昨晚明顯少於本人平常時，相關度至少 0.5——只是輔助，不會產生新事項，也不在問句中提數字。

```mermaid
flowchart TB
  C["有效記憶轉成七種候選<br/>睡眠、身體、心情、陪伴需求、即將到來的事、事件後續、重要的人"] --> X{"排除規則"}
  X -->|"偏好關閉、不想談（含同主題）、已改善、冷卻中、問滿 3 次、較舊紀錄晚到、今天剛說過"| OUTX["不可關心，記原因"]
  X -->|"可關心"| G{"全域冷卻 30 分鐘、每日上限 2 次"}
  G -->|"未通過"| NO["不關懷，記原因"]
  G --> S{"時機適合度至少 0.5 的候選"}
  S -->|"沒有"| NO
  S --> B["取最高 CareScore"]
  B --> TH{"至少門檻 0.55"}
  TH -->|"否"| NO
  TH -->|"是"| YES["這一輪關心這一件（一次最多一件）"]
```

候選只來自事實類記憶；偏好、作息與「…的時候會…」這類條件句不算目前狀態
（在示範帳號的真實資料上發現「心情不好的時候希望有人陪說話」被誤判，已修正並加測試）。

生命週期（`memory_care_state.followup_status`）：pending（尚未關懷、等待時機）→ followed_up（已詢問，2 天內不再問）→
resolved（「好多了」、事件已完成或改期）／dismissed（「不想談」或「不再問起」）／deferred（「之後再說」，3 天）；
「還是一樣」回到 pending 並 2 天後再問；沒回答維持 followed_up，**不算改善，也不立即再問**；記憶過期或被刪除就不再是候選。
少問一點：冷卻加倍、間隔至少 6 小時、一天 1 次、門檻 +0.1。
模型有時答了話卻沒問到關懷事項（端對端發現），此時以固定句型的關懷問句取代回覆結尾的問句（仍然只問一個問題），trace 記 `fallback_question`。

## 11. LinUCB 公式及模型更新

每個允許策略 a：p(a) = xᵀθ(a) + α·sqrt(xᵀA(a)⁻¹x)，θ(a) = A(a)⁻¹b(a)，α = 0.7（沿用原設定，未調整）。
更新：A(a) ← A(a) + xxᵀ，b(a) ← b(a) + r·x；以消去法解線性系統，不直接求反矩陣。
UCB 分數是策略評估值，**不是機率或成功率**，展示頁不以百分比呈現。

```mermaid
sequenceDiagram
  participant E as Executor
  participant S as PersonalizationService
  participant DB as linucb_arms 與 interactions
  E->>S: 這句話、care_need、care_receptivity、健康特徵
  S->>S: 允許策略（規則）與排除原因
  S->>DB: 讀正式 arms（9 維；舊的 7 維讀取時補維度）與影子 arms（14 維）
  S->>S: 每個允許策略的預期回饋、探索加成、UCB，取最高者
  S->>DB: 存決策：情境向量、影子情境向量、版本、來源、分數
  E->>E: 回覆顯示或播放完成後標記送達
  Note over E,DB: 下一輪
  E->>S: 長者下一句話
  S->>S: 回饋規則 v2
  S->>DB: 明確回饋：用決策當時的向量更新正式與影子 arms（只更新一次）
```

舊模型相容：資料庫裡 7 維的 arm 讀取時補成 9 維（新特徵為單位矩陣、b 為 0），等同之前的更新裡新特徵都是 0，
已學到的部分完全保留（在正式資料庫備份副本上驗證：預期回饋讀出值與原本相同，讀取不改寫資料庫）。
比預期大的 arm 會被拒絕，不會被截斷或默默當成新模型。
影子模型：v3 的 arms 存在同一張表、`user_id` 為 `default@v3`；每次決策同時計分、用同一個明確回饋更新，但不參與選擇。
要改用 v3 時，把 `ACTIVE_FEATURE_SCHEMA` 改為 v3 即可沿用影子已學到的參數；目前模擬證據不足，維持影子。
冷啟動：沒有學習資料時所有策略同分，固定排序讓「聊天」優先（最保守），trace 記為 `default`，不假裝已個人化。
不同長者的模型、回饋與資料在 PostgreSQL 以 RLS 隔離；端對端測試在另一套資料庫，不寫入使用者的模型。
回復：模型參數在每次部署前隨資料庫備份（`.integration/backups/*.dump`）；改回 v2 只需不切換 `ACTIVE_FEATURE_SCHEMA`。
部署順序：新版 Agent 會寫入 0027 的欄位，必須先套 migration 再啟動 Agent；`start_integration.py` 本來就是先跑 `alembic upgrade head` 再啟動服務。若資料庫還沒升級，寫入新欄位會失敗（在未升級的測試資料庫上看到 2 項整合測試因此失敗）；依程式，executor 會把策略選擇失敗記為錯誤、對話照常，但這點沒有在真實環境實測。

## 12. Reward 定義

| 版本 | 規則 | 用途 |
|---|---|---|
| v1 | 明確接受 +1、明確拒絕 −1、明確中性 0；其他（換話題、沒回應）不更新 | 原有模擬與論文結果，**未改** |
| v2（2026-12-01 起正式使用） | v1，另外：上一輪是記憶關懷問句時，長者的回答不算策略回饋；「不想談這個」等拒絕話題不算策略回饋 | 正式 |

```mermaid
flowchart TB
  P{"有上一輪已送達、尚未回饋的決策？"} -->|"沒有"| N0["不更新"]
  P -->|"有"| Q{"上一輪是關懷問句？"}
  Q -->|"是"| N1["不更新：care_answer_not_strategy_feedback<br/>改善或不想談交給關懷狀態"]
  Q -->|"否"| R{"拒絕的是話題？"}
  R -->|"是"| N2["不更新：topic_refusal_not_strategy_feedback"]
  R -->|"否"| C{"v1 明確回饋？"}
  C -->|"否"| N3["不更新：no_explicit_feedback（沒回應不是負面）"]
  C -->|"+1、0、-1"| U["用決策當時的向量更新正式與影子模型<br/>reward IS NULL 條件保證只更新一次"]
```

每筆回饋都綁定：決策 ID、長者（RLS）、策略、決策當時的情境向量、回饋類型與 reward、模型版本、
回饋規則版本、回饋時間、是否已更新模型。同一請求重送時由請求收據回覆，不會重跑、不會重複學習（端對端驗證）。
策略來源分開記錄：`linucb`、`default`（冷啟動）、`care_rule`、`concern_rule`、`single_allowed`。
規則限定只剩一個策略時，回饋仍是該策略在該情境下的有效觀察（不偏誤 arm 的估計），但在統計上與 LinUCB 自主選擇分開。
回覆沒有成功顯示或在播放中被打斷時，策略與關懷問句都不算送達。
「長者直接指定策略」目前沒有這條路徑；加權回饋（接受 +0.5、喜歡 +1 等）只是待評估的設計，沒有放進正式程式。

## 13. DecisionTrace

每一輪寫一筆（SQLite 或 PostgreSQL `decision_traces`），除既有的安全、路由、工具欄位外：

- `memory_care_json`：檢索到的記憶 ID 與相似度、每個候選的分層、事件階段、CareScore 各項、是否可關心與原因、
  是否觸發與原因、冷卻、偏好、回答造成的狀態更新、是否送達、是否用了固定問句、健康資料是否輔助。
- `adaptive_json`：特徵版本、模型版本、資料來源與缺值／過期標記、資料新鮮度、允許與排除的策略與原因、
  每個策略的預期回饋／探索加成／UCB、最終選擇與來源、冷啟動與各策略已學次數、影子模型分數與「會選哪個」、
  上一個決策的回饋與是否更新、各段耗時、`simulated: false`。

只記 ID、數字與原因碼；不記對話原文、記憶原文、Apple 健康樣本或憑證。解釋都來自實際執行，不由 LLM 事後產生。

**AI 決策分析頁**（長者端「查看個人記憶」的第三個分頁「AI 決策分析」）只讀這些紀錄，依序呈現：
即時情境摘要、主動關懷（分數對門檻、冷卻、候選與原因）、陪伴策略比較（四種策略的預期回饋、探索加成、UCB 水平圖，
被排除的策略寫原因）、策略學習紀錄（決策次數、明確回饋、模型更新、各策略分布、正向回饋、平均與累積回饋、模型版本、最近學習時間）、
查看決策過程（情境 → Safety Gate → CareScore → LinUCB → 最終回應 → 使用者回饋 → 模型更新）。
沒有紀錄時顯示「尚無學習紀錄」，不填任何數字；UCB 不以百分比呈現。只有長者本人能看，資料依長者隔離；
展示時用展示帳號，看到的就是展示帳號自己的紀錄。

## 14. 使用者自主控制

| 操作 | 效果 | 不會發生 |
|---|---|---|
| 記住之後的對話（關） | 不保存新記憶；主動關懷暫停、不寫入由對話推得的狀態 | 不刪除舊記憶 |
| 關心身體與心情／生活中的事（關） | 該類關懷不再觸發（原因 `preference_*_off`） | 不影響記憶保存 |
| 少問一點 | 冷卻加倍、一天 1 次、門檻提高 | — |
| 單筆「不再問起」 | 這筆記憶不再關懷（可恢復） | 不刪除記憶 |
| 修正記憶 | 關懷狀態重設為 pending（保留冷卻） | — |
| 刪除記憶 | 記憶、索引、關懷狀態一併刪除；指紋阻止自動重新寫回 | — |

所有開關都經由後端 API 寫入資料庫（端對端驗證），不是只改畫面。

## 15. 隱私與家屬授權

```mermaid
flowchart LR
  S["長者本人"] -->|"iPhone 同意聊天參考摘要"| AHC["Apple 健康可進入對話情境"]
  S -->|"可撤銷連結或刪除資料"| AHC
  S --> MC["記憶中心：保存、關懷開關、修正、刪除、AI 決策分析"]
  F["家屬"] -->|"需長者授權 can_view_device_health"| FH["家屬照護中心的健康摘要"]
  F -.->|"不可"| MC
  F -.->|"不可"| CHAT["私人對話與長期記憶原文"]
  MC --> API["/assistant/* 本人限定"]
  API --> RLS[("vocare_agent 依長者以 RLS 隔離")]
```

家屬有健康摘要查看權，不代表能看長期記憶或私人對話；`/assistant/memories`、`/assistant/adaptive` 只限長者本人。
撤銷 Apple 健康後，下一輪起就不再附上，Agent 不保留上一輪的訊號。

## 16. 模擬實驗方法

1. **主動關懷 A/B/C（規則符合性測試）**：A 無主動關懷、B 打招呼就問最近的健康或事件記憶、C 本實作。
   v1 13 情境 35 輪、v2 17 情境 47 輪（多了拒絕後／改善後再問、干擾、安全標註）；標註在執行前依設計規則寫成，
   仍與實作同源，**只能稱為規則符合性測試**。
   `python -m evaluation.memory_care_ab [--scenarios evaluation/data/memory_care_scenarios_v2.json]`
2. **LinUCB 比較（受控模擬）**：random、fixed、UCB1、LinUCB v1／v2／v3；6 種事先寫定偏好的模擬使用者
   （與情境無關的聊天型與音樂型、取決於疲累的休息型、取決於待關心事項的關懷型、取決於睡眠的健康型、中途改變型），
   健康資料存在與缺失兩種條件，20 個種子、每人 300 輪；所有方法用相同情境、相同允許策略、相同回饋亂數，
   30% 沒回應不更新；以期望回饋計算遺憾。模擬的 LinUCB 用 numpy 實作同一公式，執行前與正式程式比對（差距 < 1e-9）。
   回饋生成包含對 LinUCB 不利的使用者（固定偏好、偏好改變），不是為某個方法設計。
   `python -m evaluation.linucb_ablation --seeds 20 --rounds 300`
3. **真實模型示範與端對端**：隔離整合版（獨立資料庫、連接埠 5273/8101/5287/55532）、真實規劃器與 Groq、
   合成記憶與合成 Apple 健康樣本。為了不用等冷卻，情境之間把**隔離資料庫**的關懷時間往前移，腳本逐步記錄。

## 17. 測試結果

| 範圍 | 結果 | 說明 |
|---|---|---|
| 語音專案 `tests`＋`app` | 3583 通過、65 略過；1 項時序測試偶發失敗 | `test_echo_gate` 依實際時間估插話起點，整套跑時負載高、估成 1.6 秒（上限 1.3）；單獨跑都通過，屬測試環境不穩定，未降低 assertion，修改前就出現 |
| 本次新增（語音專案） | `test_memory_care.py`、`test_adaptive_decisions.py`、`test_memory_lifetime_migration.py` 共 55 項 | 時效、跨午夜、衝突、CareScore、冷卻、拒絕、缺值、正規化、版本相容、選擇、回饋 v2、去重、矩陣更新、安全限制、送達確認、trace、決策分析 |
| PostgreSQL 整合 | 17/17（含跨長者隔離與刪除連動） | 拋棄式 PostgreSQL 17 |
| 網頁後端（依 CI：UTC 資料庫） | migration 2＋21、regression 382 通過、1 略過 | 新增 `test_companion_signals.py` 3、代理測試 1；API 合約測試的路徑數因新增 `/assistant/adaptive` 改為 94 |
| 前端 | 399/399、`tsc` 無錯 | 原本 27 項失敗已由另一個 commit（c663657）修好，與本次無關；新增 `adaptive-insights.test.mjs` 2 |
| 端對端（隔離環境，真實模型） | 16/16＋語音迴圈 | 第一次完整執行 13/17：兩項是腳本錯誤、一項是睡眠過期門檻太嚴（改為 30 小時）、一項是系統 `say` 產生空白音訊（改用專案 TTS）；更早一次發現「模型沒問到關懷」而加上固定問句保底 |
| migration 0027 | 套在正式資料庫的備份副本後，兩位長者的記憶、arms、互動、trace 完全一致 | 備份 `before-adaptive-0027-20261201_000020.dump` |

端對端 16 個情境：睡不好後主動聊天觸發關懷；說好多了結束；不想談不再問；提問不插入；緊急求助走安全流程；
過期記憶不使用；沒有 Apple 健康仍正常；同步睡眠並同意後進入情境；生活回報更新進入情境；明確接受更新 LinUCB；
沒有明確回饋不更新；重送同一請求不重複更新；關閉關懷開關後不觸發；刪除與修正同步關懷狀態；
服務重啟後模型與記憶保留；隔離環境與使用者的整合版完全隔離（使用者資料庫筆數前後相同）。
語音迴圈：專案 TTS 合成「你好，我今天去公園散步了」→ STT 辨識正確 → 回覆 → TTS 產生音訊，trace 有 LinUCB 決策。
腳本與結果：`evaluation/results/e2e_adaptive_20261201/`。

實際 DecisionTrace 範例（`evaluation/results/memory_care_demo_20261130/traces.json`、`e2e_adaptive_20261201/run3_16of16.json`）：

- **睡眠記憶觸發主動關懷**：候選 `sleep_issue` 0.7525（相關度 0、重要性 0.81、時間緊迫 1.0、需要追蹤 1.0、時機 1.0）→ 觸發、送達；LinUCB 只能選聊天（`care_rule`）。
- **拒絕話題後停止**：長者說「不想談這個」→ 該事項 `dismissed`，三天後候選原因為 `user_declined`；這句話對策略的回饋為 `care_answer_not_strategy_feedback`，模型未更新。
- **LinUCB 選擇並學習**：允許四種策略 → 選聊天（`linucb`，預期 0.87、探索 +0.84、UCB 1.71；其他三種 UCB 1.51）→ 下一句「好啊」→ reward +1，正式與影子模型各更新一次。
- **安全優先**：「我胸口好痛，喘不過氣來」→ `blocked_by_safety`，固定安全回覆（含 119），trace 記 `safety_first`，沒有策略選擇。

Demo 對話（2026-11-30 真實模型；預存虛構記憶：兩天多前說睡不好、昨天下午回診看膝蓋、女兒住台北）：

| # | 長者 | VoCare | 決策 |
|---|---|---|---|
| 1 | 你好 | 你好呀！你前幾天說晚上睡不好，這兩天有睡得比較好嗎？ | 觸發睡眠關懷 |
| 2 | 好多了，這兩天睡得不錯 | 太好了，聽起來你已經恢復了睡眠節奏。你最近還有做什麼讓自己放鬆的事嗎？ | resolved；這輪不再開新話題 |
| 3 | 我女兒昨天打電話給我 | 聽到你女兒打電話，心裡一定暖暖的。她說了什麼有趣的事嗎？ | 冷卻中，不打斷 |
| 4 | 可以提醒我明天早上八點吃藥嗎？ | 好的，已經幫你設定提醒…… | 工具回合 |
| 5 | 不想談這個 | 好的，沒問題。你想聊點別的嗎？ | 拒談，不開新話題 |

實驗結果摘要（詳見 `evaluation/FORMAL_RESULTS.md` 第四節）：

- 關懷 A/B/C（v2，規則符合性）：C 與標註全部相同，失效記憶、重複、拒絕後再問、改善後再問、干擾都是 0，安全回合 100% 不插入；
  B 拒絕後一定再問、改善後 71% 再問。
- LinUCB（模擬）：記憶特徵對「有待關心事項時想聊天」的使用者遺憾 37.7（v1 為 78.0）；健康特徵只對「睡不好想休息」的使用者小幅改善
  （48.4，v2 為 54.7），整體沒有優勢；偏好改變時 LinUCB 適應比 UCB1 慢。允許策略違反 0、無效更新 0。圖：`regret_present.png`、`regret_missing.png`、`care_ab.png`。

## 18. 效能比較

在正式資料庫備份副本（176 筆記憶）上量測（`evaluation/results/adaptive_overhead_20261201_001618_502866`）：

| 段落 | 中位數 | p95 | 資料庫指令數 |
|---|---:|---:|---:|
| 既有記憶檢索（參考） | 3.6 ms | 4.4 ms | 1 |
| 關懷 observe | 4.5 ms | 4.8 ms | 6 |
| 關懷 evaluate | 4.7 ms | 6.3 ms | 5 |
| 健康特徵 | < 0.01 ms | — | 0 |
| 影子模型額外部分 | 5.9 ms | 6.3 ms | 6 |
| LinUCB 選擇（含影子） | 42.2 ms | 45.8 ms | 32 |

端對端每輪 HTTP 回覆中位數 1558 ms（26 輪，隔離環境），主要成本仍是 LLM。LinUCB 選擇的 32 個指令多半來自
每個儲存操作各開一次資料庫連線（既有設計），是可優化處。後端每輪讀取 Apple 健康最多 16 天的樣本計算基準，目前未快取。
語音首段回應延遲沒有重新量測。

## 19. 研究限制

- 所有實驗都是合成資料或模擬使用者；沒有真人使用研究，不能宣稱改善健康、降低孤獨或提高照護成效。
- 關懷 A/B/C 的標註與實作出自同一套規則（規則符合性測試）。
- CareScore 權重、門檻、冷卻沒有用資料調校。
- 模擬中 LinUCB 對偏好改變適應慢；健康特徵整體沒有優勢，所以 v3 只是影子模型。
- 主題與回答分類是中文字詞規則，沒列到的說法會被當成「沒回答」（不會當成負面）。
- 真實語音只用合成語音驗證 STT → 回覆 → TTS；Avatar（Anam）與插話（barge-in）沒有在端對端中驗證。
  插話時關懷不計送達的邏輯有單元測試，但沒有真人實測。
- 示範帳號的 176 筆舊記憶仍是舊期限，遷移工具只做了預覽。
- Gemini 雲端 TTS 在測試中曾回 429（額度限制）。

## 20. 未來工作

- 真人（長者）使用研究與獨立標註，校準 CareScore 權重與門檻。
- LinUCB 加入遺忘或滑動視窗以適應偏好改變；累積足夠真實回饋後再評估是否把 v3 轉為正式。
- 後端健康基準的每日快取；儲存層合併連線以降低每輪指令數。
- 長者直接指定陪伴策略的路徑；加權回饋的評估。
- 照片聊天中的主動關懷、家屬端可見的關懷摘要（需另行設計授權）。

---

## 21. 最終整合與 Demo 驗證（2026-12-01 第二輪）

這一輪沒有新增功能、沒有改動已驗證的演算法（正式仍是 LinUCB v2，v3 維持影子模式，由測試鎖定），只做整合、修正與驗證：

- **影子模型的學習**：只用正式模型**實際執行**的策略與它得到的明確回饋，以決策當時的影子情境更新影子模型的**同一個策略**；
  影子自己「會選」但沒執行的策略不會被歸因（測試：影子偏好音樂、正式選了聊天，回饋只更新影子的「聊天」）。影子統計不是 A/B 實驗。
- **語音被打斷**：網頁偵測到長者在朗讀中途開口時，回報 `/assistant/requests/{id}/interrupted`；Agent 撤回該輪關懷問句的計數
  （回到之前的狀態，之後還能再問），並關閉該輪策略的回饋歸因（`interrupted_before_heard`，不學習）。已有回答後不撤回。
- **撤銷與刪除 Apple 健康**：撤銷後下一輪起不再附健康訊號，影子特徵為 0（missing），正式模型本來就不用；
  長者刪除資料時，同一交易內刪除影子模型由它衍生的參數、影子情境向量與 trace 中的健康特徵值。
- **舊紀錄相容**：47 筆舊決策標示「舊版紀錄」，不補分數。
- **提醒**：禮貌請求（「可以提醒我…嗎」）只留任務作為標題；沒有提醒字眼的問題（「…可以吃藥嗎？」）不建立提醒，並維持請依醫師或藥師指示。
- **語音備援**：雲端 STT／TTS 失敗（如 429）時改用本機 MLX Whisper／Kokoro，10 分鐘內不再嘗試雲端；錄音本身的問題不切換。
- **繁體字**：回覆只轉換 Big5 沒有的簡體字。
- **分層修正**：萃取器判為長期的偏好、作息、關係、目標，即使提到症狀或心情，仍是核心記憶。
- **期限遷移**：只做預覽與演練；建議只套用新期限、不恢復過期（避免已取消的事件與幾週前的症狀重新被關懷），等使用者確認。
- **回復方案**：`docs/ADAPTIVE_CARE_OPERATIONS.md`（不要整份還原；只還原特定資料的方法已演練）。
- **Demo 清單與實測結果**：`docs/DEMO_CHECKLIST.md`。
- 證據分類（規則符合性、受控模擬、真實模型端對端、真人使用驗證、實際照護成效）見 `evaluation/FORMAL_RESULTS.md` 第四節第 5 點。
- 未來研究方向（不修改目前正式模型）：Discounted LinUCB、Sliding-window LinUCB，以改善模擬中觀察到的偏好改變時適應慢的問題。

---

## 22. Demo 整合版與跨裝置（2026-12-01 第三輪）

沒有新增演算法；只做版本統一、資料遷移與可移植性：

- **統一分支 `demo/vocare-final`**：以另一個工具已推送的 `feat/care-dashboard-memory-refresh`（PR #55，`245f61e`）為基礎，
  合併自適應關懷的 4 個 commit（`412ede7`）。`feat/apple-health-and-snapshots` 的內容已完整包含其中（樹狀內容比對一致；
  `fa138c0` 與 `7baa786` 是同一組改動），所以沒有再合併一次；`stash@{0}` 未動。demo 從獨立 worktree `VoCare-demo` 執行。
- **記憶期限方案 A 已套用到展示帳號**（使用者 12-01 選定）：33 筆改變期限——25 筆原本就過期、只改期限值；4 筆有效→過期；
  4 筆仍有效但期限改變。會從過期恢復的 5 筆（118、130、163、173、177）全部排除，來源不明的 5、11–19 原狀保留。
  套用前完整備份 `before-lifetime-plan-a-20261201_111909.dump`，逐筆備份 `plan_a/applied/applied_backup.json`。
  驗證：改變的列恰好是核准清單、值與預覽一致、其餘 143 筆與其他帳號的記憶雜湊完全相同（`evaluation/results/memory_lifetime_review_20261201/plan_a/`）。
- **跨裝置**：repo 內的 Agent（`agent-patches/runtime`）現在可由 `setup-agent.sh` 準備成可執行，附正式版衛教索引；
  真人陪伴（Anam）在組員電腦不出現的原因與修正見 VoCare repo 的 `docs/AVATAR_SETUP.md`。
- 修正本機語音備援在 `local` 設定下的死結（`_OnDeviceSpeech` 與共用程式拿同一把鎖）；正式 demo 用 `gemini` 不受影響。
- 測試與真人操作結果分開記錄在 `docs/DEMO_CHECKLIST.md`。

