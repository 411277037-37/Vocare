# 第八階段：營運可靠性、備份還原與可觀測性

## 範圍

沿用 FastAPI、PostgreSQL、Alembic、既有背景提醒掃描與 DataAccessLog。沒有新增資料表或 migration；唯一 head 仍為 `20260913_0011`。維運 telemetry 是無個資的數量／時間，不是第二套業務稽核系統。

## 本機手動備份、列出及驗證

先沿用現有方式啟動本機 stack。backup service 使用 opt-in profile，不影響正常的 frontend、backend、postgres、setup、mailpit 啟動。

```sh
# 從專案根目錄執行。備份保存在獨立 vocare_backups volume。
docker compose -f compose.local.yaml run --rm backup backup
docker compose -f compose.local.yaml run --rm backup list

# 將 ARCHIVE_NAME 換成 list 所列出的實際檔名。
docker compose -f compose.local.yaml run --rm backup verify --archive /backups/ARCHIVE_NAME.dump
```

直接使用主機上的 PostgreSQL client 也可以；先依目前部署方式提供後端 DATABASE_URL，從根目錄執行：

```sh
backend/.venv/bin/python backend/scripts/backup_database.py backup --output-directory /absolute/private/vocare-backups
backend/.venv/bin/python backend/scripts/backup_database.py list --output-directory /absolute/private/vocare-backups
backend/.venv/bin/python backend/scripts/backup_database.py verify --archive /absolute/private/vocare-backups/ARCHIVE_NAME.dump
```

腳本支援任意工作目錄；不要把連線密碼放在 CLI 引數。pg_dump/pg_restore 只經必要 PG 環境變數取得連線設定，不繼承其他應用金鑰；不輸出工具 stderr。備份目錄 0700、完成的 archive/manifest 0600，檔案受到 Git ignore 保護。

格式為 `pg_dump --format=custom`，UTC 檔名含微秒與隨機尾碼，例如 `vocare-YYYYMMDDTHHMMSSffffffZ-xxxxxxxx.dump`，不覆蓋舊檔。每份相鄰 `.manifest.json` 包含：UTC 建立時間、資料庫名稱、PostgreSQL 版本、Alembic revision、檔案大小、SHA-256、應用版本及 21 個主要資料表的 row counts。

透過 PostgreSQL exported snapshot，pg_dump 與 manifest 的 revision／row counts 使用同一個一致性快照。先產生暫存檔，確認非空、pg_restore --list 可解析、checksum 正確後，才原子改名；manifest 發布後再驗證一次。正常失敗會移除該次暫存與未完成檔；突發斷電留下缺少 manifest 的 archive 不會被列為有效備份。

## 隔離還原演練

```sh
docker compose -f compose.local.yaml run --rm backup drill \
  --archive /backups/ARCHIVE_NAME.dump \
  --target-test-db vocare_restore_manual_test
```

演練會建立新測試資料庫、還原、驗證，再移除自己建立的測試資料庫。目標名稱只接受安全的 `_test` 名稱，不能與來源或 manifest 的資料庫同名；預設不允許任何既有目標。checksum 或 custom-format 驗證失敗時，在建立／刪除資料庫之前就停止。

還原使用 `--single-transaction --exit-on-error --no-owner --no-privileges`。完成後檢查可連線、revision 完全相同、所有主要資料表存在、row counts 相同、外鍵已完成驗證。

若要保留還原結果供檢查：

```sh
docker compose -f compose.local.yaml run --rm backup restore \
  --archive /backups/ARCHIVE_NAME.dump \
  --target-test-db vocare_restore_manual_test
```

只有明確再提供 `--confirm-replace-test-db vocare_restore_manual_test`，才允許替換這個同名測試資料庫。此參數仍不能繞過來源資料庫與 `_test` 限制。正式災難復原先在隔離環境完成演練，再由管理者規劃切換連線；本工具不提供覆蓋使用中 VoCare 資料庫的捷徑。

## 自動備份與保留政策

Production backup service 使用既有 backup profile，預設未啟動；啟用後執行同一個備份命令的定期模式，沒有第二套應用排程資料。

```sh
docker compose -f backend/compose.production.yaml --profile backup up -d backup
```

設定：

| 變數 | 預設／用途 |
| --- | --- |
| BACKUP_DIRECTORY | 主機腳本 `backups`；Docker 固定持久 volume `/backups` |
| BACKUP_INTERVAL_SECONDS | 86400，最小 60 |
| BACKUP_RETENTION_DAYS | 30 |
| BACKUP_RETENTION_COUNT | 14 |
| SECURITY_RETENTION_DAYS | 30，獨立於備份保留政策 |

每次成功備份後套用保留政策：超過天數，或不屬於最新最大份數，即列為可清理。只處理指定目錄中符合 VoCare 名稱、具有有效 manifest/checksum 的 archive 配對。未知檔案、缺少 manifest、symbolic link 及舊格式檔案不會被當成有效配對刪除。

```sh
# 先預覽；預設也是 dry-run。
docker compose -f compose.local.yaml run --rm backup retention --dry-run \
  --retention-days 30 --retention-count 14
# 確認後才實際清理備份配對。
docker compose -f compose.local.yaml run --rm backup retention --apply \
  --retention-days 30 --retention-count 14
```

備份與備份保留清理共用 PostgreSQL advisory lock，跨 process／worker 同一時間只有一個工作。失敗回傳非零狀態、JSON 結構化失敗紀錄；production service 採 on-failure restart。不會刪除 PostgreSQL 使用者資料。清理路徑拒絕 `/`、家目錄、專案／backend 根目錄、未展開的 `$...`／`~` 與目錄 symbolic link。

## Request ID 與 log

Production 強制 JSON；local 可用 `LOG_FORMAT=text`。HTTP 欄位：`timestamp`（UTC）、`level`、`logger`、`message`、`request_id`、`method`、`route`（route template）、`status_code`、`duration_ms`。未知路徑使用固定 `__unmatched__`，不記錄使用者原始路徑。

安全的 X-Request-ID（8–64 個英數、點、底線、連字號）會沿用，否則產生 UUID；response header 與錯誤 JSON 回傳同一個 ID。向使用者取得這個 ID 後搜尋後端 log 即可串起請求，不需要對方提供密碼、Cookie 或完整 URL。

提醒、Email、備份、還原、清理的工作紀錄包含 `operation_id`、固定的 `operation`、`result` 與執行時間。清理只記錄四種安全分類與數量。CLI 失敗有安全的 `failure_code`，如 `invalid_backup`、`target_exists`、`backup_busy`、`postgres_operation_failed`。

不記錄 body、query string、Cookie、Authorization、Email、電話、驗證／重設連結、任意 exception message 或 Python traceback。Uvicorn access log 與 httpx/httpcore request log 已停用，避免繞過過濾輸出完整 URL；未知 runtime 訊息改為安全事件名稱。正式錯誤回應仍為泛化內容與 request_id。

## live、ready 與 metrics

- `/health/live`：只確認程序存在，不連線外部服務。
- `/health/ready`：PostgreSQL 可連線、Alembic 符合唯一 head、主要資料表存在才 200。
- DB 不可用：503 `database_unavailable`。
- migration／必要資料表不符：503 `migration_not_current`，不公開內部連線資訊。
- `/metrics`：預設 404；不使用 DataAccessLog。health 同樣不寫入業務稽核。

啟用 metrics 需 `METRICS_ENABLED=true` 與獨立 `METRICS_TOKEN`（至少 32 字元）。即使啟用，沒有正確 `Authorization: Bearer ...` 一律 403；一般 VoCare Access Token 不能取代這個運維憑證。Token 只存在後端設定，請由管理者自行產生、保存在 secret manager／環境，不要提交。

Prometheus 設定可使用私有網路與 credentials_file：

```yaml
scrape_configs:
  - job_name: vocare
    metrics_path: /metrics
    authorization:
      credentials_file: /run/secrets/vocare_metrics_token
    static_configs:
      - targets: [backend:8000]
```

HTTP 指標：`vocare_http_requests_total{method,route,status_code}`、`vocare_http_request_duration_seconds{method,route}`、`vocare_http_requests_in_progress`。
背景指標：`vocare_jobs_total{operation,result}`，operation 僅固定的 reminder_scan、email、backup、cleanup、backup_retention、restore。
持久備份指標：`vocare_backups_total{result}`、`vocare_backup_last_success_timestamp_seconds`，由備份服務寫入共享 volume 的無個資統計檔，backend 只讀掛載，不需讀取備份內容。

Docker entrypoint 在每次 master 啟動前以 mktemp 建立全新 `PROMETHEUS_MULTIPROC_DIR`，沿用官方 Prometheus client 多 worker 聚合；正常 worker 結束清除其 live gauge。非 Docker 的多 worker 啟動也必須在啟動 Python 前配置全新的私有目錄，不能共用上一輪檔案。沒有這個設定時是單 process 指標。HTTP、提醒與 Email 計數在服務重啟後重新累計；備份成功／失敗與最近成功時間由共享統計檔保留。

## 選用錯誤追蹤

`ERROR_TRACKING_DSN` 預設空白，完全不連外、不影響啟動。本階段提供明確的 HTTPS JSON webhook 抽象，**不是 Sentry SDK／Sentry DSN 協定**。已有 Sentry 的環境可在受控 collector adapter 將此安全事件轉送 Sentry；不要直接填 Sentry ingestion DSN。

事件白名單只有 `event=operation_failed`、固定 operation、operation_id、timestamp。沒有 request body、headers、Cookie、URL、stack trace、帳號、Email、電話或健康資料。逾時兩秒、不跟隨 redirect，collector 失敗不影響主流程。未設定 DSN 的本機與 CI 不會傳送事件。

## 暫存安全資料清理

```sh
docker compose -f compose.local.yaml run --rm backup cleanup --dry-run \
  --security-retention-days 30
docker compose -f compose.local.yaml run --rm backup cleanup --apply \
  --security-retention-days 30
```

清理在單一 transaction 與專屬 advisory lock 下執行：

1. 過期時間與 used_at 都超過保留期的帳號驗證／密碼重設 Token。
2. revoked_at 與 expires_at 都超過保留期的 Session，以及其舊 Refresh hash。
3. 超過保留期且沒有未到期鎖定的 rate limit bucket。

過期但未使用的 action Token、未撤銷的 Session 不在這次刪除範圍。沒有自動啟動安全資料清理排程；管理者明確執行 `--apply` 才刪除這些暫存紀錄。

**永不自動清理**：users/profiles、medications、medication_records、reminders、life_statuses、check_ins、alerts、messages、call_records、senior_contacts、family links、DataAccessLog，以及其他照護／業務資料。

## CI、測試與常見失敗

GitHub Actions 保留既有前後端與 migration 測試，新增 PostgreSQL 17 client，以及 `vocare_operations_test` → archive/checksum → `vocare_restore_test` → 資料驗證的獨立步驟。來源／還原／其他 CI DB 都是固定 CI 名稱。`always()` 清理測試 DB 與指定 runner temporary 子目錄內的已知檔案；某個 DB 清理失敗也會繼續清理其他 DB 與備份。不會上傳備份 artifact，也沒有部署。

| 狀況 | 處理 |
| --- | --- |
| checksum 不符／manifest 缺失 | 停止還原；改用另一份驗證通過的備份，不手動改 checksum |
| 目標已存在 | 改用新 `_test` 名稱；只有確認可丟棄該測試 DB 時才提供完整確認參數 |
| 備份 lock busy | 前一個工作結束後重試；不能移除別人的 lock |
| pg_dump／restore 失敗 | 確認 client 版本、DB 可用性、目錄空間與權限；密碼不放進命令列 |
| ready 503 migration_not_current | 依正常維運程序升級 migration；不要透過修改 alembic_version 假裝就緒 |
| metrics 403 | 檢查是否啟用、獨立 Token 長度與 collector Bearer 設定 |
| 沒有外部錯誤追蹤事件 | DSN 空白代表停用；確認 collector 支援此安全 JSON 協定 |

### 2026-09-14 中斷續作檢查與驗收

續作起點為 `feature/operations-observability`／`ddd2242`，18 個修改檔與 7 個未追蹤檔全部保留並檢查。原始需求全文未留在目前可用紀錄；本次以本文既有第八階段範圍與使用者驗收清單為準。中斷時備份、隔離還原、排程、保留政策、HTTP／背景工作 telemetry、ready、metrics、安全資料清理、Compose 與 CI 已有實作，未發現截斷檔案或衝突標記。原文件記載先前測試通過，但沒有逐次執行紀錄可供確認，因此本次全部重新執行。

補完的失敗處理與回歸案例：保留政策失敗仍保留剛驗證成功的備份；備份前先驗證保留參數；非 ASCII metrics 憑證回傳 403；不合法的 error collector URL 不干擾主流程。新增測試也統一解析 macOS `/tmp` 路徑別名。

驗證使用排除所有環境檔的隔離原始碼副本與全新暫存 PostgreSQL 18.4（UTC），未讀取真實 `.env`。首輪因測試叢集預設台北時區與測試路徑別名共失敗 5 項，調整環境及路徑後，完整重跑 **105 項測試、27 項子測試全部通過、無 skip**；剩餘 1 項 Starlette／AnyIO 棄用警告。包含 migration 往返、跨 process metrics、備份 checksum、隔離還原與資料驗證、保留政策失敗保護。Python `compileall` 通過，Alembic 唯一 head 為 `20260913_0011`。

前端沒有改動；TypeScript、ESLint（0 errors、4 項既有圖片警告）、61 項測試、production build、Sites artifact 均通過。macOS 無 GNU timeout，因此直接執行相同 `vinext build` 與 validator。CI YAML 結構解析、所有 `run` 區塊的 `bash -n`、CI 備份清理保留未知檔案／symlink 的演練及 `git diff --check` 通過。此處是本機 YAML／shell 驗證，並非遠端 Actions 執行；CI 仍指定 PostgreSQL 17。

未執行 commit、push、PR 或部署；尚未在遠端執行這版 Actions，未啟用實際 Prometheus／外部 collector，也未對現有 VoCare／Demo 資料庫備份或還原。管理者可依上面的 Docker 指令進行實際環境驗收。

參考：[PostgreSQL pg_restore](https://www.postgresql.org/docs/17/app-pgrestore.html)、[官方 Prometheus multiprocess 模式](https://github.com/prometheus/client_python/blob/master/docs/content/multiprocess/_index.md)。
