# N-1／N-2 修正交接（給 `release/vocare-final-candidate` 的整合者）

讀者：負責整合與驗收的 Codex 與專題負責人。分支 `fix/n1-n2-memory`（從 release 的 b9b0cb0 開出，未推送）。完整證據在研究分支 `eval/final-remediation-claude` 的 `docs/final-research/release-candidate/README.md`。

## 要合併的 3 個 commit（只動 Agent 快照）

| commit | 內容 | 驗證狀態 |
|---|---|---|
| 56a2ac4 | N-1 第一版＋回覆規則「記憶中沒有就說不清楚，不要猜」；N-2 已發生的人生事件不過期 | 獨立題目驗證（N-2 長期 47/52 → 51/52） |
| 0eb92df | N-1 第二版：「我＋疑問詞」的子句查記憶（排除求建議、怎麼／為什麼、代問一般知識） | 全新獨立題目：個人題答對 28/56 → 39/56（p＝0.001），一般題誤查不變 |
| 48ce717 | N-1：被分到衛教路線、沒有健康字詞的「問自己的事」導回聊天 | **未經獨立驗證**；回歸檢查：119 題衛教問題沒有任何一題受影響 |

改動檔案：`app/agent/decision.py`、`app/agent/unified_planner.py`、`app/agent/prompts.py`（加 2 行）、`app/memory/temporal.py`、`tests/test_n1_n2_memory.py`、`source-manifest.json`。`git cherry-pick 56a2ac4 0eb92df 48ce717` 或直接合併這個分支；release 若在 b9b0cb0 之後又改了 `source-manifest.json`，衝突時重跑 `python3 scripts/verify_agent_snapshot.py --refresh <上述檔案>`。

## 測試

- `tests/test_n1_n2_memory.py`：77 項；PostgreSQL 版要用非超級使用者擁有的拋棄式資料庫（以超級使用者連線時，跨帳號隔離測試會因略過資料列安全規則而失敗）：
  `createdb` 由 `vocare_runtime`（NOSUPERUSER）擁有 → 以它跑 `alembic upgrade head` → `VOCARE_INTEGRATION_TEST_DATABASE_URL=postgresql://vocare_runtime@127.0.0.1:<port>/<名稱>_test`。
- 完整 Agent 測試：4,033 通過；失敗項與 b9b0cb0 相同（49 項乾淨 clone 缺研究資料／舊圖示，加偶發的 `test_echo_gate`）。

## 部署到正式 Agent 資料夾（語音專案）時

| 檔案 | 正式版與快照 | 做法 |
|---|---|---|
| `app/agent/decision.py` | 與快照相同 | 可整檔複製 |
| `app/memory/temporal.py` | 與快照相同 | 可整檔複製 |
| `app/agent/unified_planner.py` | 與 Demo 20115bf 快照相同（release 另有 f5fff56 的改動） | 隨 release 一起整檔複製 |
| `app/agent/prompts.py` | **正式版有自己的聊天語氣修改** | **不可整檔覆蓋**；只在「只在確實相關時使用長期記憶…」之後補上這兩行 |

```
- 使用者問自己的事（住處、喜好、習慣、家人、經歷）時，只能根據列出的長期記憶回答；
  記憶中沒有答案時，直接說你還不清楚或沒聽他說過，可以請他告訴你，不要猜測或編造。
```

N-2 只影響之後新存的記憶；Demo 帳號已經過期的人生事件不會恢復（若要處理，需另做遷移預覽並由負責人決定）。

## 給整合者的其他發現

1. **記憶排序：建議保留 release 的合併版**（97e4798）。在第三階段記憶保留集上它的目標記憶進入上下文最多（121／113／104），過敏資訊 362/362 全部保留；281ae0a 原版在 5,000 筆時只保留 48%。延遲 P95 是 Demo 的 1.28 倍（多 10–47 ms）。**現行 Demo 在記憶塞滿時幾乎都會丟掉過敏資訊**（362 次只保留 4–16 次）。
2. **Safety**：281ae0a 新增的說法在第三階段兩份題組上沒有改變任何一句；整合版 Safety 數字與第三階段相同（獨立保留：重複服藥 6/14、安全退出 9/21，未達標準），對外不可說已解決。
3. **用藥前端修改**：負責人 17:2x 回覆「保留在候選版本」；b9b0cb0 的訊息寫「preserve WIP editor separately」，用藥草稿編輯器已不在 release 中，請與負責人確認。
4. 既有問題（未修）：規劃器偶爾把「我明天要去拿慢性病的藥」當成設提醒，提醒工具回「這句話聽起來是在問問題」；要求確認的問法（「我二姑以前…對吧」）回覆會直接附和。
5. 展示腳本的「跨 Session 記憶回想」建議用「我平常早上喝什麼？」「我女兒住在哪裡？」這類說法；「我為什麼…」問句目前多半不查記憶。
