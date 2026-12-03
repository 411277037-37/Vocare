# VoCare 最終展示版本部署前驗收報告（PRE_DEPLOYMENT_ACCEPTANCE_REPORT）

- **驗收日期**：2026-12-03
- **受測候選分支**：`fix/convergence-p0-p1`（commit `281ae0a`，工作區 `/Users/tiffany/Projects/語音模型/VoCare-convergence-fix`）
- **對照凍結展示版**：`demo/vocare-final`（commit `20115bf`，工作區 `/Users/tiffany/Projects/語音模型/VoCare-demo`，**全程零更動**）
- **驗收限制遵守**：未新增研究實驗或產品功能、未操作實體自走車、未購買額外 API 額度、未覆蓋未提交檔案、未污染正式 PostgreSQL（`55432`）、未自動合併正式展示分支。

---

## 一、最終版本採用結論（Go / No-Go）

> **明確結論：❌ 暫不建議以 `fix/convergence-p0-p1`（`281ae0a`）直接取代 `demo/vocare-final`（`20115bf`）作為本次現場展示版（Conditional No-Go）。**
>
> **建議方案**：
> 1. **本次畢業專題現場展示**：**採用穩定的 `demo/vocare-final`（`20115bf`）**（0 已知功能退化、已內含資料庫遷移 `20261202_0028`、保留 `VoCare-demo` 既有 4 個未提交前端調整、`check-avatar.sh` 9/9 全數通過）。
> 2. **後續部署候選（展示後升級路徑）**：`fix/convergence-p0-p1`（`281ae0a`）已驗證在 Playwright 44/44、PostgreSQL 遷移備份還原、Backend 400/400、Frontend 410/410 與語音 429／Avatar 全鏈路皆無問題，但本次完整 4,078 項 Agent 測試**抓出 1 項實質退化（6 個往事＋核心一般記憶共存測試失敗）與 `source-manifest.json` 7 檔雜湊未同步**。僅需修補 `app/memory/context.py` 的範圍外過濾白名單並更新 manifest，即可安全升級合併。

---

## 二、七大驗收項目實測總表

| # | 驗收項目 | 環境與隔離方式 | 實測結果 | 狀態 |
|---:|---|---|---|---|
| 1 | **全部 44 項 Playwright E2E 測試**（`fix/convergence-p0-p1`） | 拋棄式 PG 17（UTC）＋本機 Mailpit＋斷網 Socket Guard＋臨時目錄（無 `.env`） | **44/44 通過**（0 失敗，retries=0，耗時 100.0 s）；產物白名單與敏資掃描通過 | ✅ 通過 |
| 2 | **PostgreSQL 遷移 `20261202_0028`、備份與還原** | 拋棄式 PG 17（獨立埠） | CI 遷移測試 **2/2**、CI 備份還原測試 **1/1**；實測 `20261201_0027 → 20261202_0028` 升級、`pg_dump -Fc`（194,297 bytes，SHA256 `c59fb51070e14cad`）、`pg_restore`、`FORCE RLS` `[true, true]`、跨帳號零洩漏（未設 `senior_id` 回 0 筆）、CHECK 約束生效、降版再升版資料無損 | ✅ 通過 |
| 3a | **後端完整回歸（CI 基準，UTC）** | 拋棄式 PG 17（`-c timezone=UTC`） | 回歸 **384 通過、1 略過（0 失敗）**；正式環境合約 **13 通過、1 略過（0 失敗）**（合計後端 400/400） | ✅ 通過 |
| 3b | **前端完整回歸（CI 基準）** | ASCII 臨時目錄複製（啟用產物路徑檢查） | `tsc --noEmit` 0 錯、ESLint 0 錯（313 既有警告）、`npm run build` 通過、單元測試 **410/410 通過**、`validate:artifact` 通過 | ✅ 通過 |
| 3c | **Agent 完整回歸（4,078 項）與 Manifest 稽核** | `VoCare-convergence-fix/agent-patches/runtime`（`.venv-companion`） | 3,947 通過、75 略過、**56 失敗**＝**6 項實質退化（Blocker）**＋49 項既有乾淨 clone 缺研究資料／舊圖示＋1 項 `test_echo_gate` 重跑通過；另發現 **`source-manifest.json` 7 檔雜湊不符** | ❌ **未通過（退化阻斷）** |
| 4 | **Gemini 額度耗盡本機語音備援、真人 Avatar 與完整語音流程** | 獨立隔離 PG 17＋候選版 Agent（`GEMINI_API_KEY=invalid`）＋Backend；另對執行中 `VoCare-demo` 唯讀跑 `check-avatar.sh` | `check-avatar.sh` **9/9 通過**（0 分鐘消耗）；語音／Avatar 單元測試 **95/95 通過**；隔離 HTTP 全鏈路（`transcribe` 3.20 s→`respond` 1.81 s→`speech` WAV 354 KB→`companion/speech` 4.08 s 嘴型音檔 176.6 ms→`interrupted` Barge-in 撤回→`adaptive` 決策 API→P0 重複服藥即時攔截）**全數 HTTP 200**，日誌確認 `Cloud STT/TTS failed → on-device` | ✅ 通過 |
| 5 | **組員電腦安裝、啟動與展示流程** | 本機無第二台組員 Mac；已完成腳本稽核（`setup_agent.py`、`start_integration.py`、`check_avatar.py`、`AVATAR_SETUP.md`） | 產出完整 [DEMO_AND_TEAMMATE_OPERATIONS_MANUAL.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/DEMO_AND_TEAMMATE_OPERATIONS_MANUAL.md) 與待驗項目清單；並揭露開發機 `start-integration.sh` 預設路徑陷阱 | ⚠️ 待組員實機驗收 |

---

## 三、未通過項目與阻斷根因詳細清單

### 3.1 阻斷項（Blocker）— 必須修補後才可合併 `fix/convergence-p0-p1`

1. **Agent 記憶上下文實質退化（6 項測試失敗）**
   - 失敗案例：
     - `tests/test_life_story.py::test_reply_gets_only_the_story_matching_this_sentence`
     - `tests/test_life_story_review_regressions.py::test_executor_budgets_general_memory_and_stories_together[500]`
     - `tests/test_life_story_review_regressions.py::test_executor_budgets_general_memory_and_stories_together[1000]`
     - `tests/test_memory_edge_regressions.py::test_crowded_memory_keeps_requested_story_and_core_general_facts[500]`
     - `tests/test_memory_edge_regressions.py::test_crowded_memory_keeps_requested_story_and_core_general_facts[1000]`
     - `tests/test_memory_edge_regressions.py::test_crowded_memory_keeps_requested_story_and_core_general_facts[2000]`
   - **對照組證據**：上述測試（連同 `[1]`、`[100]` 共 8 項）在 **`demo/vocare-final`（`20115bf`）8/8 全數通過**，在 **`fix/final-research-defects`（`b264033`）亦 8/8 全數通過**，證實為 `281ae0a` 新增之退化。
   - **根因**：`281ae0a` 在 `app/memory/context.py` 加入範圍外低相似度過濾（當 `sem_val < 0.835` 且無字面重疊時濾除），誤將使用者聊往事時應保留於一般記憶區塊的核心常規事實（例如「使用者每天晚上散步」、「使用者每天晚上十點睡覺」）一併剔除。
   - **修補方向**：在該過濾條件中豁免 `core`／常規基本生活偏好與健康過敏核心事實，或僅對一般知識／無關外來查詢啟動低相似度剔除，並重跑上述 8 項與 `test_convergence_p0_p1.py` 確認雙邊通過。

2. **`agent-patches/runtime/source-manifest.json` 雜湊不同步（7 檔）**
   - `281ae0a` 修改的 7 支執行檔（`app/agent/executor.py`、`app/agent/safety.py`、`app/memory/context.py`、`app/memory/storage.py`、`app/personalization/context.py`、`app/reminders/parser.py`、`app/reminders/tools.py`）之 SHA256 與 `source-manifest.json` 不一致，且未收錄新測試檔 `tests/test_convergence_p0_p1.py`。合併前須重新產生 manifest。

3. **未提交前端調整尚未整合**
   - `VoCare-demo` 工作區存在 4 筆未提交前端修改（`frontend/app/globals.css`、`frontend/app/page.tsx`、`frontend/tests/medication-management.test.mjs`、`frontend/app/medication-draft-editor.tsx`），不在 `281ae0a` 內。合併任何分支前須先決定是否提交或保留。

### 3.2 非阻斷項／環境限制（記錄備查）

1. **乾淨 clone 預期缺檔之 49 項 Agent 測試**（與 `demo/vocare-final` 既有紀錄一致，非本次退化）：
   - 32 項舊版 5186 介面靜態圖示（`/icons/*.svg`）
   - 1 項舊版備份說明文件（`test_local_backup.py`）
   - 16 項未隨 repo 附帶之開發機研究結果檔（`eval/results/*`、`evaluation/data/*`、`evaluation/PAPER_RESULTS_MANIFEST.json` 及舊版衛教語料庫）
2. **本機無 Docker CLI**：`backend/scripts/verify_production_ci.py --compose` 無法於本機執行（該項於 GitHub Actions CI 執行）；所有 PostgreSQL 與 Playwright 測試已改用本機真實 PostgreSQL 17（UTC）與 Mailpit 完整取代。
3. **本機 PostgreSQL 預設時區注意**：macOS Homebrew 啟動 `postgres` 預設會套用 `Asia/Taipei`（UTC+8），會導致 4 項台灣時區轉換後端測試失敗；`start_integration.py` 已正確加上 `-c timezone=UTC`，手動跑測試時亦須加上 `-c timezone=UTC`。
4. **開發機啟動路徑陷阱**：`scripts/start_integration.py` 依序搜尋 `VOCARE_VOICE_PROJECT` → `../../語音模型` → `agent-patches/runtime`。在開發機上若不加 `--voice-project agent-patches/runtime`，會載入外層 `語音模型/app` 而非分支內部的 `agent-patches/runtime/app`。

---

## 四、實測證據檔案索引

- 隔離語音 429 備援＋Anam Avatar＋Barge-in＋P0 安全全鏈路 JSON：[pre_deploy_voice_avatar_e2e.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/pre_deploy_voice_avatar_e2e.json)
- 展示操作與組員安裝手冊：[DEMO_AND_TEAMMATE_OPERATIONS_MANUAL.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/DEMO_AND_TEAMMATE_OPERATIONS_MANUAL.md)
- 前期 SQLite vs PostgreSQL 7/7 對照結果：[pg_parity_result.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/pg_parity_result.json)
- 既有正式展示檢查基準：[VoCare-demo/docs/DEMO_CHECKLIST.md](file:///Users/tiffany/Projects/語音模型/VoCare-demo/docs/DEMO_CHECKLIST.md)

