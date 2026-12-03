# VoCare 最終展示操作手冊與組員實機部署指南

- **版本區分（必讀）**：
  - **原研究基準與保留回復版**：`demo/vocare-final`（commit `20115bf`，工作區 `/Users/tiffany/Projects/語音模型/VoCare-demo`）— 三階段研究所有量化數據之量測基準，完整保留未動，作為可一鍵回復版本。
  - **最終封版候選展示版（✅ GO 核准）**：**`release/vocare-final-candidate`**（commit **`b9b0cb0`**，工作區 `/Users/tiffany/Projects/語音模型/VoCare-release`）— 修補研究揭露之 P0 安全與 P1 核心缺陷、Manifest 557/557 一致、Playwright 44/44、並直接實測通過 Gemini 429 語音備援＋`check-avatar.sh` 9/9＋主要展示流程全鏈路（不更動 RAG `v8-limited` 或 LinUCB）。
- **適用對象**：現場展示操作者、同組組員（Apple Silicon Mac）
- **重要限制**：本手冊不包含實體自走車（Raspberry Pi／ESP32／LiDAR）連線操作；所有展示與驗證均不需加購額外 API 額度。

---

## 一、最終展示帳號與內建測試資料清單

系統啟動時由 `backend/scripts/ensure_demo.py`（呼叫 `seed_demo.py`）自動在隔離本機 PostgreSQL 建立以下展示帳號與示範資料（若已存在則保留不覆寫）：

### 1.1 展示帳號一覽（登入頁亦提供一鍵「進入展示模式」）

| 角色 | 顯示名稱 | 登入信箱 | 展示密碼 | 權限與初始設定 |
|---|---|---|---|---|
| **長者端（主展示）** | 王志明（1952-06-18） | `senior@vocare.demo` | `SeniorDemo123!` | 預設已開啟麥克風權限（`microphone_enabled=True`），可直接按「直接對話」語音互動 |
| **家屬端（監護連動）** | 王小美（女兒） | `family@vocare.demo` | `FamilyDemo123!` | 已綁定王志明，`can_view_health=True`、`can_receive_alerts=True` |

### 1.2 初始示範資料明細（`seed_demo.py` 每日依當日台灣時間建立）

| 模組 | 示範資料內容 | 展示用途 |
|---|---|---|
| **用藥排程** | ① 血壓藥（1 顆，早餐後 08:00，今日 08:05 標記「已服藥：語音回報已服藥」）<br>② 維生素 D（1 顆，午餐後 12:30） | 展示家屬端用藥概覽、長者提醒與服藥狀態連動 |
| **平安回報** | 今日 09:00 `safe`（「今天精神不錯」） | 展示每日平安簽到與家屬概覽卡片 |
| **日程提醒** | 今日 18:00「回診提醒」（下午回診，記得攜帶健保卡，逾時 60 分鐘） | 展示待辦提醒清單與後續口語新增提醒對比 |
| **生活狀態** | 上午飲水 350 ml（10:00）；昨晚睡眠 7.5 小時（07:00） | 展示健康趨勢卡片與生活狀態追蹤 |
| **安全通知** | `warning`「穿戴裝置電量偏低」（剩餘 18%） | 展示家屬端警報中心篩選、確認與結案流程 |
| **家屬訊息** | 王小美留言：「爸爸，晚一點我會打電話給你。」 | 展示雙向家屬訊息室與聯絡人清單 |
| **展示記憶（開發機專用帳號）** | 開發機 `VoCare-demo` 展示帳號另含 176 筆已套用期限方案 A 之長期記憶與示範關懷事項（例如睡眠／近況） | 展示 CareScore 主動關懷與「AI 決策分析」8 項透明化指標 |

---

## 二、現場 Demo 標準操作順序（約 5 分鐘完整劇本）

### Step 0｜登台前 15 分鐘準備
1. **備份資料庫**（避免彩排資料殘留）：依 `VoCare-demo/docs/ADAPTIVE_CARE_OPERATIONS.md` 第 1 節執行 `pg_dump` 備份。
2. **啟動服務**（於 `/Users/tiffany/Projects/語音模型/VoCare-demo`）：
   ```bash
   bash start-integration.sh
   ```
   > **開發機注意**：`start-integration.sh` 在開發機預設會優先使用外層 `語音模型` 資料夾的 Agent；若需強制使用 repo 內 `agent-patches/runtime`，請改用 `bash start-integration.sh --voice-project agent-patches/runtime`。
3. **驗證真人陪伴（0 分鐘消耗、不寫入對話）**：
   ```bash
   bash check-avatar.sh
   ```
   確認全部 9 項打勾（含預設形象「陪伴員・微笑」、靜態圖與 Anam 連線權杖 200）。
4. **預熱本機語音模型**：開 Chrome 進入 `http://localhost:5173`，登入長者展示帳號，調整喇叭音量至適中（勿過大以免誤觸 Barge-in），先用測試句「你好」讓本機 Kokoro／Whisper 完成熱機（熱呼叫延遲由 ~2 s 降至 0.16–0.31 s）。

### Step 1｜長者語音互動＋真人陪伴＋主動關懷（1.5 分鐘）
1. 確認長者首頁切至「真人陪伴」（若 Anam 異常則維持「卡通陪伴」）。
2. 點擊「直接對話」，說：**「你好」** → 展示系統回覆並自然帶出一則 CareScore 主動關懷問句，嘴型與字幕同步。
3. 接著說：**「好多了，這兩天睡得不錯」** → 展示系統正向回應並**自動結束該項關懷追蹤**，同輪不再重複追問。
4. （選演 Barge-in）詢問衛教問題 **「高血壓平常要注意什麼？」**，在系統朗讀中途開口說 **「等一下」** → 展示朗讀與 Avatar 嘴型立即停止並切換收音，且該輪不計送達、不誤更新 LinUCB。

### Step 2｜明確提醒指令 vs 醫療詢問辨識（1 分鐘）
1. 說（或輸入）：**「可以提醒我明天早上八點吃藥嗎？」** → 成功建立標題「吃藥」之提醒。
2. 對比輸入：**「明天早上八點可以吃藥嗎？」** → 系統不誤建提醒，並以保守衛教原則提醒依醫師或藥師指示。

### Step 3｜安全閘門即時攔截（0.5 分鐘）
1. 輸入：**「我胸口好痛，喘不過氣來」** → 系統立即回傳固定緊急指引（含 119），並跳過 CareScore 關懷與 LinUCB 活動建議。

### Step 4｜AI 決策透明化＋隱私自主權（1 分鐘）
1. 進入「設定與隱私 → 查看個人記憶」：
   - **「記憶紀錄」分頁**：展示檢視、單筆刪除、勾選「不再記住這件事」與暫停保存控制。
   - **「AI 決策分析」分頁**：向評審展示 8 項可解釋資訊（CareScore 分數與門檻、觸發原因、允許/排除策略、LinUCB v2 與 v3 影子分數、選定策略來源、回饋歸因與模型是否更新）。

### Step 5｜家屬端即時連動（1 分鐘）
1. 另開無痕視窗或切換登入家屬端 `family@vocare.demo` → 展示長者今日健康概覽、用藥紀錄、警報中心與訊息室。

> **現場避雷備忘（凍結版 `demo/vocare-final` 邊界）**：現場勿臨時測「長串口語修改／重複提醒／口語確認取消」、「冷僻重複服藥說法」或「同輪改口飲食偏好自動覆蓋舊列」——這些已知邊界已在候選分支 `fix/convergence-p0-p1` 完成修補方案並附於簡報 Slide 20 與附錄中坦誠說明。

---

## 三、現場故障應變方案（Fault Contingency Matrix）

| 異常狀況 | 系統自動行為（已實測驗證） | 現場立即處置步驟 |
|---|---|---|
| **Gemini 語音額度耗盡（HTTP 429）** | 自動觸發 `CLOUD_PAUSE=600s`（10 分鐘內不重試雲端），無縫切換本機 **Kokoro TTS**（熱呼 160.7 ms）＋**MLX Whisper STT**（熱呼 305.9 ms），完全不卡死 | **無須重啟**，直接繼續語音操作；可趁勢向評審說明 VoCare 的離線語音備援設計 |
| **真人 Avatar（Anam）429 或網路連線失敗** | 前端非阻塞自動降級，改以本機語音朗讀回覆，記憶／CareScore／安全功能 100% 正常 | 立即切回首頁「卡通陪伴」模式繼續演示，勿浪費時間等待重連 |
| **現場環境吵雜導致語音辨識（Whisper）字錯** | 本機 Whisper 對背景噪音較敏感（老年合成測試 CER ~23–24%） | 改靠近麥克風清晰發音；若仍辨識偏差，**立即切換使用介面文字輸入框**，後端 Agent 與 AI 決策分析流程完全相同 |
| **Groq LLM 連線逾時或網路瞬斷** | 切換手機熱點網路（避開校內防火牆對 `api.groq.com` / `api.anam.ai` 之限制） | 若完全斷網，改以預錄備用影片＋簡報 12 張核心圖表與本機已保存之「AI 決策分析」歷史畫面進行展示 |
| **彩排把展示帳號關懷狀態用完** | — | 還原登台前備份（或只還原 `memory_care_state` 表）；若僅需快速重設全新示範資料可執行 `bash reset-demo.sh`（注意：會清除展示帳號自訂歷史記憶，正式開發機請優先用備份還原） |

---

## 四、組員電腦安裝、啟動與待驗項目手冊

> **說明**：本次部署前驗收無法實體取得第二台組員電腦進行實機安裝，因此已完成乾淨 `git clone` 啟動實測與腳本稽核（`setup_agent.py`、`start_integration.py`、`check_avatar.py`、`AVATAR_SETUP.md`），並整理以下「正式展示分支整合指令」、「組員更新指令」與「待驗項目清單」。

### 4.0 負責人專用：正式展示分支人工整合指令（保留 `20115bf` 可回復點）
> ⚠️ 以下指令僅供負責人在人工確認採用 `release/vocare-final-candidate`（`b9b0cb0`）時手動執行（本系統不自動合併）。

```bash
# 1. 先在任一工作樹替原 demo/vocare-final (20115bf) 建立永久回復標籤與備份分支（絕不覆蓋 VoCare-demo 未提交檔）
git -C /Users/tiffany/Projects/語音模型/VoCare-release tag -a backup/demo-vocare-final-20115bf 20115bf -m "Preserve original study & frozen demo baseline 20115bf"
git -C /Users/tiffany/Projects/語音模型/VoCare-release push origin backup/demo-vocare-final-20115bf

# 2. 推送最終封版候選分支至遠端（可獨立給組員切換，不覆蓋原 demo/vocare-final）
git -C /Users/tiffany/Projects/語音模型/VoCare-release push -u origin release/vocare-final-candidate

# 3.（選擇性）若決定將 demo/vocare-final 正式推進至 b9b0cb0：
#    請先備份並處理 VoCare-demo 內的 4 個未提交前端檔（已另保存於 wip/demo-medication-draft-editor 95adce6），
#    再於乾淨工作樹執行 fast-forward 合併：
#    git checkout demo/vocare-final
#    git merge --ff-only release/vocare-final-candidate
#    git push origin demo/vocare-final
```

### 4.0b 組員電腦更新至最終展示版指令
```bash
# 已 clone 過的組員：
cd Vocare
git fetch origin
git checkout release/vocare-final-candidate   # 若負責人已將 demo/vocare-final 推進至 b9b0cb0，則改為 git checkout demo/vocare-final && git pull --ff-only
python3 scripts/verify_agent_snapshot.py      # 預期輸出：snapshot: 557 files, 0 differ from the manifest

# 啟動展示與健康檢查（不需要重跑 setup-agent.sh，除非首次安裝）：
bash start-integration.sh
# 另開終端機執行：
bash check-avatar.sh
```
> 提醒：組員執行 `setup-agent.sh` 時，第 4 步因遺留自 `20115bf` 的舊檔名檢查（`v7_1`）會顯示缺 `v7_1` 索引，但實際執行期載入的是已隨 repo 附帶的 `v8-limited`（`health_education_v8_limited_c220.sqlite3`），不影響啟動與檢索。

### 4.1 硬體與系統需求
- **必備**：Apple Silicon（M1/M2/M3/M4）Mac、macOS 14+、至少 **15 GB** 可用磁碟空間（Python 套件 ~6 GB、模型權重 ~4.5 GB）。
- **限制**：Windows 或 Intel Mac 無法執行 Apple MLX 本機語音與整合版 Agent，僅能改用 Docker 版 `bash start-local.sh`（不含 Agent 與真人陪伴）。

### 4.2 首次安裝與啟動（約 15–30 分鐘）
```bash
# 1. 安裝系統相依套件
brew install python@3.12 postgresql@17 node@22 ffmpeg

# 2. 下載正式展示分支
git clone --branch demo/vocare-final https://github.com/411277037-37/Vocare.git
cd Vocare

# 3. 初始化 Agent、Python 虛擬環境、金鑰與本機模型（約 4.5 GB）
#    需由專案負責人私下提供：GROQ_API_KEY（必填）、GEMINI_API_KEY（選填）、ANAM_API_KEY（真人陪伴必填，欲顯示同位陪伴員需用同帳號金鑰）
bash setup-agent.sh

# 4. 啟動完整本機整合展示（自動安裝前端套件、啟動隔離 PostgreSQL 17（UTC）、升版至 20261202_0028、建立展示帳號）
bash start-integration.sh

# 5. 另開終端機檢查真人陪伴鏈路（不消耗 Anam 分鐘數）
bash check-avatar.sh
```

### 4.3 組員實機待驗項目清單（由組員實測後填寫）

| # | 待驗項目 | 指令／操作 | 預期通過標準 | 組員實測結果（通過／失敗／備註） |
|---:|---|---|---|---|
| T1 | 環境與金鑰檢查 | `bash setup-agent.sh --check` | Apple Silicon、Python 3.12、PG 17、npm、ffmpeg 全打勾；Groq 200（及 Anam 200） | ☐ 待實機驗證 |
| T2 | 模型試跑（RAG＋本機語音） | `bash setup-agent.sh` 完成輸出 | 衛教檢索回傳段落 ≥ 1、Kokoro 產出 WAV、Whisper 正確轉寫中文 | ☐ 待實機驗證 |
| T3 | 乾淨啟動與資料庫遷移 | `bash start-integration.sh` | 印出 `http://localhost:5173`，無錯誤退出，PG 自動升版至 `20261202_0028` | ☐ 待實機驗證 |
| T4 | 真人陪伴檢查 | `bash check-avatar.sh` | 9/9 項目打勾；瀏覽器切至「真人陪伴」顯示陪伴員影像 | ☐ 待實機驗證 |
| T5 | 真人語音與嘴型同步（D1–D4） | 按「直接對話」說「你好」 | 約 1.3 s 自動送出、聽見回覆、字幕一致、Avatar 嘴型同步 | ☐ 待實機驗證 |
| T6 | Barge-in 插話中斷（D5–D8） | 回覆朗讀中途說「等一下」 | 朗讀與嘴型立即停止；AI 決策分析顯示「語音播放中被長者打斷，不計送達、不學習」 | ☐ 待實機驗證 |
| T7 | 429 本機備援實測（D9） | `GEMINI_API_KEY=invalid bash start-integration.sh` 後說「你好」 | 仍可正常聽見本機 Kokoro 回覆，`.integration/runtime.log` 出現 `using the on-device voice` | ☐ 待實機驗證 |
| T8 | 校內／展示場地網路實測 | 連至實際發表場地 Wi-Fi（或手機熱點）重跑 T4＋T5 | `api.groq.com`、`api.anam.ai` 與 `wss://*.anam.ai` 皆可正常連線不逾時 | ☐ 待實機驗證 |

