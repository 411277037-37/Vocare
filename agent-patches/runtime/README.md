# VoCare Agent 原始碼覆蓋快照

日期：2026-11-30。此目錄保存與 VoCare 網頁版本配套的語音專案原始碼，包含 `app/`、測試、評估與輔助程式，以及 `requirements*.txt`、`pytest.ini`、`.env.example`。

這份快照可以直接當成 Agent 執行（2026-12-01 起）：在 repo 根目錄執行 `bash setup-agent.sh`，會在這裡建立 `.venv-companion`、
安裝套件、寫入 `.env`（不進 git）並下載模型；正式版衛教語料 v7.1 與索引已包含在 `data/rag/`。`bash start-integration.sh` 找不到
原本的「語音模型」資料夾時就使用這裡。也可以照下方說明覆蓋到既有語音專案。

## 更新既有語音專案

先停止原本的本機服務，並備份語音專案的程式碼。將本目錄的 `app/`、`tests/`、`eval/`、`evaluation/`、`scripts/` 及依賴清單覆蓋至既有語音專案的相同位置。保留既有 `.env`、虛擬環境、資料、模型與索引；不刪除目標目錄內的其他檔案。

在語音專案內，依既有環境安裝或更新整合依賴：

```bash
.venv-companion/bin/python -m pip install -r requirements-companion.txt -r requirements-integration.txt
```

網頁端已包含對應的 Alembic migration，包含 `20261201_0026` 的記憶關懷追蹤欄位。從 VoCare repository 使用既有本機啟動器，它會依既有流程執行 migration：

```bash
bash start-integration.sh --voice-project /完整路徑/語音模型
```

請勿在套用此快照後重新套用同層舊的 Apple 健康補丁；相關內容已包含在快照內。

## 驗證

`source-manifest.json` 列出從語音專案擷取的檔案與雜湊（`python3 scripts/verify_agent_snapshot.py --agent <語音模型>` 可比對）；README、`.gitignore` 與 `.gitattributes` 為快照的交付設定，不列入來源清單。原始檔案的內容與結尾空行皆依來源保留。
在既有語音專案執行：

```bash
.venv-companion/bin/python -m pytest -q app tests
```

需要 PostgreSQL 的測試另依 `VOCARE_INTEGRATION_TEST_DATABASE_URL` 設定，以名稱結尾為 `_test` 的獨立資料庫執行。
測試資產與模型沿用既有語音專案；快照不攜帶個人紀錄、模型權重、照片或錄音。
