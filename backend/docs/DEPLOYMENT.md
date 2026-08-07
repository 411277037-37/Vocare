# VoCare Backend v1.0.0 正式部署與備份

v1.0.0 的請求大小限制會核對實際接收的位元組數；即使客戶端省略或偽造 `Content-Length`，超過 `MAX_REQUEST_BODY_BYTES` 仍會回傳 HTTP 413。

## 部署前必要條件

- Docker Engine 與 Docker Compose
- 對外 HTTPS 反向代理；應用容器只綁定主機 `127.0.0.1:8000`
- 正式網域、允許的前端 HTTPS 網址與至少 32 字元的隨機 JWT Secret
- PostgreSQL 密碼與 URL 編碼後的 `DATABASE_URL`

可用 Python 產生 JWT Secret：

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

正式環境變數範例：

```env
POSTGRES_PASSWORD=請使用獨立強密碼
DATABASE_URL=postgresql+psycopg://vocare_user:URL_ENCODED_PASSWORD@postgres:5432/vocare
JWT_SECRET=至少32字元的隨機值
ALLOWED_ORIGINS=https://vocare.example.com
ALLOWED_HOSTS=api.vocare.example.com
FORWARDED_ALLOW_IPS=127.0.0.1
BACKUP_RETENTION_COUNT=14
```

`ALLOWED_ORIGINS` 必須填完整 HTTPS origin，不可填路徑或 `*`。`ALLOWED_HOSTS` 只填對外主機名稱；正式 Compose 會另外加入容器健康檢查需要的 `localhost` 與 `127.0.0.1`。若反向代理不是同一個容器，`FORWARDED_ALLOW_IPS` 應改成代理的固定 IP 或可信任網段，不要直接使用 `*`。

## 啟動與更新

```bash
docker compose -f compose.production.yaml up -d --build
docker compose -f compose.production.yaml ps
```

應用容器啟動時會先執行 `alembic upgrade head`，成功後才啟動 Uvicorn。更新前仍應先備份，且一次只部署一個應用版本。

確認健康狀態：

```bash
curl --fail http://127.0.0.1:8000/health/live
curl --fail http://127.0.0.1:8000/health/ready
```

- `live` 只確認應用程序仍在運作。
- `ready` 會執行 PostgreSQL `SELECT 1`；失敗時回傳 `503`。

正式環境預設關閉 `/docs`、`/redoc` 與 `/openapi.json`。對外 TLS 由反向代理終止，HTTPS 回應會加入 HSTS；代理也應設定連線與 request body timeout。

## 日誌與錯誤追蹤

預設輸出一行一筆 JSON 日誌，包含 UTC 時間、方法、路徑、HTTP 狀態、處理時間與 `request_id`，不記錄 request body、密碼、JWT 或健康資料。

```bash
docker compose -f compose.production.yaml logs -f app
```

前端或反向代理可以傳入 `X-Request-ID`，後端會在回應與日誌保留相同值；不符合格式時會改用新 UUID。

## 建立備份

手動建立一份 PostgreSQL custom-format 備份：

```bash
docker compose -f compose.production.yaml --profile backup run --rm backup
```

工具會依序：

1. 用 `pg_dump --format=custom` 寫入暫存檔。
2. 用 `pg_restore --list` 驗證備份可讀。
3. 設定檔案權限為 `0600` 後才正式命名。
4. 只保留 `BACKUP_RETENTION_COUNT` 指定的最近成功備份。

排程可由主機 cron 或部署平台每天執行同一條命令。Docker volume 不是異地備份；成功後還應由基礎設施把備份複製到加密、版本化且權限分離的儲存空間，並設定保存週期與存取稽核。

## 還原演練

不要直接在正式資料庫測試還原。先建立獨立測試資料庫，取得一份備份後執行：

```bash
pg_restore --list vocare-YYYYMMDDTHHMMSSZ.dump
createdb vocare_restore_test
pg_restore --no-owner --no-privileges --dbname vocare_restore_test vocare-YYYYMMDDTHHMMSSZ.dump
```

還原後至少核對 Alembic revision、16 張業務資料表、主要資料筆數，以及登入與 `/health/ready`。建議每月演練一次，記錄備份時間、還原時間與驗證結果。

## 正式上線檢查表

- `APP_ENV=production`
- JWT Secret 不是範例值且至少 32 字元
- `PASSWORD_RESET_EXPOSE_TOKEN=false`
- CORS 只列出真正前端的 HTTPS origin
- `ALLOWED_HOSTS` 只列出正式 API 網域
- Swagger／ReDoc／OpenAPI URL 已關閉
- PostgreSQL 不對外發布連接埠
- 反向代理已啟用 TLS，且只信任指定 proxy headers
- `/health/live` 與 `/health/ready` 都通過
- 備份工作成功、異地複製成功，且完成獨立資料庫還原演練
- `python -m unittest discover -s tests -v` 全部通過
