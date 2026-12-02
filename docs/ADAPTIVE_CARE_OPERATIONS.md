# 記憶驅動關懷：部署、備份與回復（2026-12-01）

> 這份文件和開發機「語音模型/docs」同一份。文中的程式路徑（`app/…`、`scripts/…`、`tests/…`）指 Agent 資料夾：開發機的「語音模型」或本 repo 的 `agent-patches/runtime`；`evaluation/results/…` 只保存在開發機。

讀者：維護整合版的人（使用者本人、組員）。所有指令都已在拋棄式資料庫上演練過；正式資料庫的操作前請先備份。

## 1. 現有備份

位置：`VoCare-integration/.integration/backups/`（不在 git 裡）。

| 檔案 | 時間 | 資料庫版本 | 用途 |
|---|---|---|---|
| `before-adaptive-care-20261130_232710.dump` | 11/30 23:27 | 0026 | 部署關懷功能前 |
| `before-adaptive-0027-20261201_000020.dump` | 12/01 00:00 | 0026 | 套用 0027 前；已在副本上驗證 0027 不改變任何既有資料 |
| `before-lifetime-preview-20261201_004338.dump` | 12/01 00:43 | 0027 | 期限遷移預覽前 |
| `before-lifetime-plan-a-20261201_111909.dump` | 12/01 11:19 | 0027 | 套用記憶期限方案 A 前（已確認含 49 個資料表的資料） |

建立新備份（擁有者帳號，經本機 socket）：

```bash
cd VoCare-integration
pg_dump -h "$PWD/.integration/sockets" -p 55432 -U vocare_owner -d vocare_integration -Fc \
  -f ".integration/backups/manual-$(date +%Y%m%d_%H%M%S).dump"
```

（`vocare_runtime` 受 RLS 限制，不能用來做完整備份。）

## 2. 不要直接還原整份舊備份

整份 `pg_restore` 會把資料庫倒回備份那一刻：之後的對話、記憶、提醒、Apple 健康同步、LinUCB 學習、DecisionTrace 都會消失。
除非資料庫損毀，否則依下面的順序，由輕到重處理。

## 3. 回復方式（由輕到重）

1. **只關掉主動關懷，不改程式、不動資料**：啟動整合版前設定 `VOCARE_MEMORY_CARE=off`。記憶、LinUCB、安全規則照常；
   重新設回 `on`（或不設）即恢復。
2. **只回退程式**：migration 0026、0027 都只新增欄位與表，舊版程式會忽略它們，所以回退程式不需要回退資料庫。
   VoCare-integration 依 commit 回退；語音專案（沒有 git）用 `VoCare-integration/agent-patches/runtime/` 的快照比對與覆蓋。
   注意：資料庫已經在 0027，**網頁後端的 alembic 版本目錄必須包含 0027**，否則啟動時會找不到版本而失敗。
3. **只還原特定資料、保留之後的新資料**（已演練，見 `scripts/selective_restore_drill.sh`）：
   1. 把備份還原成另一個資料庫（例如 `restore_side`）。
   2. 從那裡匯出要還原的那一小部分（例如某位長者的 LinUCB arms，或某些記憶的期限）。
   3. 在正式資料庫用一個交易，只更新那些列。
   演練結果：LinUCB 參數回到備份時的值（已學次數 101 → 1），備份之後新增的記憶與互動（177 筆、48 筆）都保留。

   ```bash
   # 2) 從還原出的備份資料庫匯出某位長者的 arms
   psql -h <sock> -p 55432 -U vocare_owner -d restore_side -c "\copy (SELECT senior_id, user_id, action, a_matrix_json, b_vector_json, pull_count, reward_sum, updated_at FROM vocare_agent.linucb_arms WHERE senior_id = 1) TO 'arms.csv' CSV HEADER"
   # 3) 只把這些列寫回正式資料庫
   psql -h <sock> -p 55432 -U vocare_owner -d vocare_integration <<'SQL'
   BEGIN;
   CREATE TEMP TABLE restored_arms ON COMMIT DROP AS SELECT senior_id, user_id, action, a_matrix_json, b_vector_json, pull_count, reward_sum, updated_at FROM vocare_agent.linucb_arms WITH NO DATA;
   \copy restored_arms FROM 'arms.csv' CSV HEADER
   UPDATE vocare_agent.linucb_arms a SET a_matrix_json = r.a_matrix_json, b_vector_json = r.b_vector_json,
          pull_count = r.pull_count, reward_sum = r.reward_sum, updated_at = r.updated_at
     FROM restored_arms r WHERE a.senior_id = r.senior_id AND a.user_id = r.user_id AND a.action = r.action;
   COMMIT;
   SQL
   ```

   同樣的方法可用在 `vocare_agent.memory_care_state`（例如 demo 演練後想讓關懷事項回到演練前的狀態）。
   記憶期限的遷移另有逐筆備份：`scripts/memory_lifetime_migration.py --apply` 會先寫 `applied_backup.json`。
   12/01 方案 A 的逐筆備份在 `evaluation/results/memory_lifetime_review_20261201/plan_a/applied/applied_backup.json`（33 筆的原期限與原狀態），
   套用前後的 `senior1_before.csv`／`senior1_after.csv` 也在同一個資料夾；要退回其中某幾筆，用第 3 點的方法只 UPDATE 那幾筆。
4. **整份還原**：只在資料庫損毀時。還原前先另外備份一次目前的資料庫，以便事後補回新資料。

## 4. 重新啟動整合版

**2026-12-01 起 demo 從獨立 worktree 執行**：`語音模型/VoCare-demo`（分支 `demo/vocare-final`）。原本的 `VoCare-integration`
工作目錄留給其他工具使用，不要在那裡切換分支或啟動 demo。`VoCare-demo/.integration` 是指向 `VoCare-integration/.integration`
的捷徑，所以資料庫、金鑰與備份還是同一份；兩邊不能同時啟動（PostgreSQL 會拒絕第二次啟動）。

```bash
cd <語音模型資料夾>/VoCare-demo
bash start-integration.sh --check          # 確認環境與連接埠
bash start-integration.sh --frontend-port 5173 --backend-port 8000 --agent-port 5187 --database-port 55432
bash check-avatar.sh                       # 另開終端機
```

停止：在啟動的終端機按 Ctrl+C（資料保留）。若是由 Claude 在背景啟動的，對 launcher（`scripts/start_integration.py`）送
`kill -TERM`，用 `--check` 確認連接埠都釋放後再重新啟動。啟動程式會先執行 `alembic upgrade head`；目前版本是 `20261202_0028`
（2026-12-02 新增 `vocare_agent.safety_states`，升級前的備份是 `.integration/backups/before-care-safety-0028-20261202_212858.dump`）。
剛停止後 `--check` 可能因 5173 的舊連線還在 TIME_WAIT 而回報「找不到可用的本機連接埠」，等十幾秒再試即可。

### 短期安全狀態（2026-12-02）

急症、用藥錯誤或自傷被 Safety Gate 攔下後，這位長者會進入安全狀態，直到明確退出：專業人員已處理（「救護人員到了」「醫生看過說沒事」
「跟 1925 談過了」）、長者更正聽錯（「你聽錯了」），或身體症狀明確消失（只限身體不適；用藥錯誤與自傷不適用）。時間經過不會自動解除。
展示急症情境後，請說上述其中一句結束；或由負責人確認長者安全後，用同一個 DATABASE_URL 執行：

```bash
cd <語音模型資料夾>
DATABASE_URL=<Agent 使用的連線字串> .venv-companion/bin/python scripts/safety_state_admin.py --senior-id <長者 id> --show
DATABASE_URL=<Agent 使用的連線字串> .venv-companion/bin/python scripts/safety_state_admin.py --senior-id <長者 id> --clear
```

狀態只存類別、嚴重度、階段、時間與退出原因，不存原話。狀態期間的回合不寫入長期記憶，也不做陪伴推薦或 LinUCB 學習。

## 5. 隱私與資料治理

- 長者刪除 Apple 健康資料（`delete_data=true`）時，同一個交易裡也刪除影子模型由它衍生的資料：v3 arms、每筆決策的影子情境向量、
  DecisionTrace 裡的健康特徵值。正式模型 v2 從未使用這些數字，不受影響。只撤銷連結、不刪資料時保留（不參與任何決策）。
- 備份檔含有個人資料（記憶、健康紀錄），只放在本機 `.integration/backups/`，不要上傳或分享。
