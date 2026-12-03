# VoCare 最終封版候選判定報告（RELEASE_CANDIDATE_VERDICT）

- **判定日期**：2026-12-03
- **唯一最終封版候選分支**：`release/vocare-final-candidate`（commit **`b9b0cb0`**，工作區 `/Users/tiffany/Projects/語音模型/VoCare-release`）
- **保留之 WIP 前端分支**：`wip/demo-medication-draft-editor`（commit **`95adce6`**，完整保存 `VoCare-demo` 4 個未提交前端檔案原貌）
- **原正式展示凍結版**：`demo/vocare-final`（commit **`20115bf`**，工作區 `/Users/tiffany/Projects/語音模型/VoCare-demo`，**全程零更動、4 個未提交檔完整原樣保留**）
- **操作邊界遵守**：未操作實體自走車、未購買額外 API 額度、未更換 RAG（維持 `v8-limited`）或 LinUCB、未污染正式資料庫（`55432`）、未開 PR、未自動合併或部署。

---

## 一、最終封版判定：✅ GO（符合全數 8 項封版條件）

> **結論：✅ GO — 核准 `release/vocare-final-candidate`（`b9b0cb0`）為唯一最終封版候選版本。**
>
> 原本阻斷 `fix/convergence-p0-p1`（`281ae0a`）的 **6 項記憶退化** 與 **7 檔 Manifest 雜湊不符** 已全數根除，且不曾修改任何既有測試預期結果或硬編碼測試字串；同時妥善隔離會破壞 3 項 Playwright E2E 的未完成用藥表單重構（保留於 `wip/demo-medication-draft-editor` 及原工作區），僅納入 3 項經 E2E 驗證通過之安全前端體驗改善。

| # | 封版條件 | 判定 | 實測證據 |
|---:|---|---|---|
| 1 | 無新增實質功能退化 | ✅ 符合 | Agent **3,957 通過、75 略過、0 實質退化**（49 項既有乾淨 clone 缺檔獨立揭露，不計入通過）；Backend **400/400**；Frontend **413/413** |
| 2 | 六項已知記憶退化已處理 | ✅ 符合 | 原 6 項失敗＋相關 8 項回歸＋2 項獨立泛化測試＋安全／提醒／記憶共 **994/994 通過（3.90 s）** |
| 3 | Manifest 全部一致 | ✅ 符合 | `python3 scripts/verify_agent_snapshot.py` → **`557 files, 0 differ from the manifest`**（rc=0），並於乾淨 `git clone` 實測 Agent `/health` 啟動成功（`v8-limited`＋PostgreSQL） |
| 4 | Playwright 44 項通過 | ✅ 符合 | **44/44 通過**（100.2 s，retries=0，隔離 PG 17 UTC＋Mailpit），產物白名單與敏資掃描通過 |
| 5 | 正式資料庫未受污染 | ✅ 符合 | 全程使用拋棄式臨時 PG 17 實例，零觸碰埠 `55432` |
| 6 | 未提交前端修改完整保留 | ✅ 符合 | `VoCare-demo` 原 4 檔毫髮無傷；另備份至 `scratch/demo-frontend-backup/` 並保存完整 WIP 分支 `wip/demo-medication-draft-editor`（`95adce6`） |
| 7 | 已知安全限制清楚記錄 | ✅ 符合 | Stage 2 E4 基準 Recall 81.0%（255 案例）、AI 輔助邊界與 P0 修正範圍均如實揭露 |
| 8 | 可依操作手冊完成展示 | ✅ 符合 | `v8-limited`、PG `20261202_0028`、語音 429 備援與 Anam Avatar 皆已實測驗證，手冊備齊 |

---

## 二、三分支差異、共同修正與獨有修正對照

| 比較面向 | `demo/vocare-final` (`20115bf`) | `fix/final-research-defects` (`b264033`) | `fix/convergence-p0-p1` (`281ae0a`) | **`release/vocare-final-candidate` (`b9b0cb0`)** |
|---|---|---|---|---|
| **共同基底（`f5fff56` 含以下）** | 無（早 5 commit） | ✅ 含 RAG 來源去重 (`5f7ab10`)、記憶/RAG (`2425f48`)、關懷規則 (`be82c91`)、第一批 P0 安全 (`f5fff56`) | ✅ 同左 | ✅ **完整繼承** |
| **`order_for_context` + `pinned_for_context`（過敏／72h 事件置頂、避免檢索記憶被擠出）** | ❌ | ✅ 獨有 (`b264033`) | ❌ | ✅ **完整保留** |
| **P0 安全邊界補齊（親屬難喚醒、重複服藥 `吃下去了/掉了`、消極輕生）** | ❌ | 部分 (`f5fff56`) | ✅ 獨有補齊 (`281ae0a`) | ✅ **完整納入 (`97e4798`)** |
| **P1 偏好衝突 DB 取代（`_supersede_contradicted`）** | ❌ | ❌ | ✅ 獨有 (`281ae0a`) | ✅ **完整納入 (`97e4798`)** |
| **P1 提醒口語清洗、雙時間子句、防重複、更新雙字匹配、口語取消確認** | ❌ | ❌ | ✅ 獨有 (`281ae0a`) | ✅ **完整納入 (`97e4798`)** |
| **P1 CareScore 禮讓明確活動請求＋壞天氣口語** | ❌ | ❌ | ✅ 獨有 (`281ae0a`) | ✅ **完整納入 (`97e4798`)** |
| **記憶上下文：核心事實＋人生故事共存＋暫態雜訊過濾** | ✅ 8/8（但易被核心排序擠出相關記憶） | ✅ 8/8 | ❌ 6/8 失敗（誤刪核心記憶） | ✅ **8/8＋獨立測試全過（無退化）** |
| **`source-manifest.json` 完整性** | ✅ 556/556 | ✅ 556/556 | ❌ 7 檔雜湊不符 | ✅ **557/557 全數一致** |
| **安全前端體驗改善（換頁回頂、家屬帳號入口、無效欄位聚焦）** | 僅未提交 | ❌ | ❌ | ✅ **納入 (`b9b0cb0`)，44/44 E2E 全過** |

---

## 三、`app/memory/context.py` 記憶退化根因修正與設計取捨

### 3.1 根因分析
原 `281ae0a` 在 `select_context_memories()` 有兩個結構性衝突：
1. **生命故事分數污染一般記憶門檻**：`executor._load_memory()` 呼叫 `retriever.search([user_text])` 時會連同 `life_story` 一併計分；當使用者聊人生故事時，`semantic_scores` 內 `life_story` 分數高達 `1.0`，導致 `max_sem >= 0.86` 被觸發，進而將所有一般核心生活記憶（`sem_val < 0.835`）全數過濾掉。
2. **核心常規記憶與暫態雜訊未分級**：直接過濾非安全約束的所有低分記憶，導致與人生故事共存之核心日常習慣（如「每天晚上散步」）消失。

### 3.2 結構性修正（無硬編碼、未修改既有測試預期）
- **語意統計隔離**：`general_sem` 僅針對 `memories` 內非 `life_story` 的有效記憶計算，確保人生故事命中絕不干擾一般記憶選取。
- **核心與固定記憶保護＋暫態雜訊濾除**：當一般記憶確實命中明確主題（`max_general_sem >= 0.86`）時，僅過濾**非核心（`persistence < 2`）且非固定（非過敏／禁忌、非未來 72 小時事件）且無詞彙重疊**的低分暫態雜訊（`sem_val < 0.835`）；同時結合 `b264033` 的 `order_for_context()`（相關命中優先 → 過敏／72h 事件次之 → 核心常規記憶殿後）與 `build_combined_memory_context()` 嚴格遵守 Token 預算。
- **既有防線完整保留**：過期記憶（`expires_at <= current`）、財務敏感、未信任來源、跨帳號隔離（RLS）與禁止保存規則完全不受影響。

### 3.3 研究與功能取捨記錄（必讀）
- **保留之優勢**：人生故事與核心生活事實可穩定共存；在有明確個人記憶命中時，低相關暫態雜訊會被過濾且相關舊記憶不會被不相關核心記憶擠出。
- **明確取捨**：對於**完全沒有任何一般記憶高分命中（`max_general_sem < 0.86`）**的漫談或範圍外輸入，`select_context_memories()` 不會硬性清空核心記憶（避免傷害 `TopicEmbedder` 與人生故事場景），而是依靠路由層（`unified_planner`／`is_code_only_request`）、`order_for_context()` 排序與 Prompt 接地指示（`MEMORY_USAGE_INSTRUCTIONS`）防止無關提及。

---

## 四、4 個未提交前端檔案處置紀錄

所有 4 檔均已先行完整備份至 `/Users/tiffany/.gemini/antigravity/brain/d4001ea6-4d57-40cc-88a2-3deeda7320e6/scratch/demo-frontend-backup/`，且 **`VoCare-demo` 原工作樹內檔案完全未覆蓋、未刪除**：

1. **測試結果**：直接將 4 檔全數納入 `release/vocare-final-candidate`（臨時提交 `95adce6`）跑 Playwright 44 E2E 時，**3 項用藥表單 E2E 失敗**（`accessibility: core care screens`、`medication plans: authorized family edits`、`medication scan: mobile review corrects synthetic AI output`），原因為 `medication-draft-editor.tsx` 尚未完成與 E2E 同步（將單一 `提醒時間` 欄改為多格 `maxLength=5` 晶片輸入，並於 `注意事項` 標籤加入 `（選填）`）。
2. **最終處置**：
   - 完整 4 檔原貌永久保存於本地分支 **`wip/demo-medication-draft-editor`（`95adce6`）**，待展示後補齊 E2E 再繼續開發；
   - 從 `page.tsx` 與 `medication-management.test.mjs` 精準抽離 **3 項安全且 E2E 100% 相容之修正**（換頁自動捲動回頂端、家屬側邊欄「帳號與身分」入口、用藥無效欄位自動聚焦＋3 項單元測試）提交於 `release/vocare-final-candidate`（**`b9b0cb0`**）。

---

## 五、完整最終回歸測試結果（於 `release/vocare-final-candidate` `b9b0cb0`）

| 測試項目 | 結果 | 備註（區分真正退化 vs 已知環境缺檔） |
|---|---|---|
| **Manifest 完整性驗證** | ✅ **557/557 一致（rc=0）** | `python3 scripts/verify_agent_snapshot.py` 0 差異 |
| **乾淨 Clone 啟動驗證** | ✅ **通過** | `git clone` 獨立啟動 Agent `/health` → `status: ok`, `storage: postgresql`, `rag: v8-limited`（284 chunks, 42 docs） |
| **記憶／人生故事／P0 安全／提醒／偏好更新回歸** | ✅ **994/994 通過（3.90 s）** | 含原 6 項退化、8 項回歸、全部 Safety Gate／Reminder／Memory 與 2 項新增獨立測試 |
| **Agent 完整回歸（4,081 項）** | ✅ **0 實質退化**（3,957 通過、75 略過、49 環境缺檔失敗） | **嚴格不將 49 項算成通過**：32 項舊版 5186 `/icons/*.svg`＋1 項舊備份說明＋16 項未隨 repo 附帶之研究結果／舊語料；已由乾淨 clone 啟動實測確認**完全不影響組員乾淨安裝與 Agent 運行** |
| **PostgreSQL 17 整合驗證** | ✅ **21/21 通過（1.89 s）** | 拋棄式 PG 17、`alembic upgrade head` (`20261202_0028`)、非超級使用者 `vocare_runtime`＋FORCE RLS |
| **前端 CI（TypeScript / ESLint / Build / 單元測試 / 產物驗證）** | ✅ **全數通過** | `tsc` 0 錯、ESLint 0 錯（313 既有警告）、`build` 通過、單元測試 **413/413 通過**、`validate:artifact` 通過 |
| **Playwright 44 項 E2E** | ✅ **44/44 通過（100.2 s）** | 隔離 PG 17（UTC）＋Mailpit、retries=0、產物白名單與敏資掃描通過 |
| **直接於 `b9b0cb0` 實測 Gemini 429 語音備援＋真人 Avatar＋主要展示流程**（獨立重測，未沿用舊候選） | ✅ **全數通過（HTTP 200）** | 隔離啟動 `b9b0cb0` 完整 Frontend＋Backend＋Agent（`GEMINI_API_KEY=invalid` 零額度消耗）：`check-avatar.sh` **9/9 通過**（0 Anam 分鐘）；本機 Whisper STT 轉寫成功（3.16 s 冷啟動）；本機 Kokoro TTS WAV（304 KB，valid RIFF）；Avatar 16 kHz 嘴型音檔（134.7 ms，2.88 s）；Barge-in 撤回 200；提醒建立（「明天早上 8:00，吃藥」）、醫療問句不誤建（轉介醫師／藥師）、P0 重複服藥緊急攔截、胸痛跨輪升級 119、AI 決策分析 8 欄位與家屬登入全數 200（[release_b9b0cb0_voice_avatar_demo_e2e.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/release_b9b0cb0_voice_avatar_demo_e2e.json)） |
| **直接於 `b9b0cb0` 驗證後端遷移／備份還原／正式合約** | ✅ **通過** | `backend/` 與 `20115bf` 零差異；`test_contacts_migration`＋`test_auth_migration` **2/2**、`test_operations_backup` **1/1**、`test_production` **14/14** |
| **49 項既有缺檔失敗留存與 4 檔前端 SHA256 稽核** | ✅ **完整留存** | 49 筆失敗逐條留存於 [release_b9b0cb0_agent_49_missing_artifacts.json](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/convergence/results/release_b9b0cb0_agent_49_missing_artifacts.json)（絕不計為通過）；`VoCare-demo` 原 4 個前端檔與備份及 `wip/demo-medication-draft-editor` SHA256 100% 相同 |

---

## 六、未解決／須留意項目（明確區分：0 阻斷項／已知限制／待人工驗證）

- **部署阻斷項（Blockers）**：**0 項**。
- **已知研究與工程限制**：
  1. Stage 2 E4 安全基準 Recall 81.0%（255 案例）— AI 輔助守門不可取代專業醫療與 119；
  2. 本機 Whisper 對老年合成語音 CER 約 23–24%；CareScore AI 第二標註者 $\kappa=0.18$；RAG `v8-limited` 新題庫 Hit@3 為 6/20；無真人長者長期試用；實體自走車未連線實測；
  3. `scripts/setup_agent.py` 第 33 行舊版檢查路徑（遺留自 `20115bf`，檢查 `v7_1` 而實際執行期已正確載入出貨之 `v8-limited`）；
  4. 未完成之 WIP 用藥編輯器重構已完整保留於 `wip/demo-medication-draft-editor`（`95adce6`）與 `VoCare-demo`，待展示後補齊 E2E 再合併。
- **待人工／組員實機驗證項目**：組員第二台 Mac 實機安裝與展示場地網路／真人語音嘴型同步／Barge-in 實測（詳見操作手冊 T1–T8）。
- **開發機啟動提醒**：開發機啟動候選版時務必帶 `--voice-project agent-patches/runtime`，避免載入外層 `語音模型` 資料夾。

---

## 七、正式展示分支整合指令、組員更新指令與回復方式（Rollback）

> 本次不自動合併或部署；原 `demo/vocare-final`（`20115bf`）完整保留作為可回復版本。

### 7.1 正式展示分支整合指令（由負責人人工執行）
```bash
# 1. 先替原研究與展示基線 demo/vocare-final (20115bf) 建立永久回復標籤（不觸碰 VoCare-demo 未提交檔）
git -C /Users/tiffany/Projects/語音模型/VoCare-release tag -a backup/demo-vocare-final-20115bf 20115bf -m "Preserve original study & demo baseline 20115bf"
git -C /Users/tiffany/Projects/語音模型/VoCare-release push origin backup/demo-vocare-final-20115bf

# 2. 推送唯一封版候選分支至遠端
git -C /Users/tiffany/Projects/語音模型/VoCare-release push -u origin release/vocare-final-candidate

# 3.（選擇性）確認已備份 VoCare-demo 的 4 個未提交前端檔與正式資料庫後，推進 demo/vocare-final（fast-forward）：
#    git checkout demo/vocare-final
#    git merge --ff-only release/vocare-final-candidate
#    git push origin demo/vocare-final
```

### 7.2 組員更新指令
```bash
cd Vocare
git fetch origin
git checkout release/vocare-final-candidate   # 若已推進 demo/vocare-final 則改用 demo/vocare-final && git pull --ff-only
python3 scripts/verify_agent_snapshot.py      # 預期：snapshot: 557 files, 0 differ from the manifest
bash start-integration.sh
# 另開終端機檢查真人陪伴：
bash check-avatar.sh
```

### 7.3 獨立 Worktree 直接展示與一鍵回復（Rollback）
1. **零風險直接以候選版展示（完全不覆蓋 `VoCare-demo`）**：
   - 先停原展示服務並備份資料庫（`pg_dump`），於 `/Users/tiffany/Projects/語音模型/VoCare-release` 執行 `bash start-integration.sh --voice-project agent-patches/runtime` 與 `bash check-avatar.sh`。
2. **一鍵回復至原 `demo/vocare-final`（`20115bf`）**：
   - 停止 `VoCare-release` 服務，切回 `/Users/tiffany/Projects/語音模型/VoCare-demo` 啟動 `bash start-integration.sh`；若已合併遠端 `demo/vocare-final`，可用 `git checkout backup/demo-vocare-final-20115bf` 秒級回滾（資料庫 `20261202_0028` 原本即存在於 `20115bf`，雙向完全相容）。
