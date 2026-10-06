# 第九階段：Production Readiness、Secrets、Release 與回滾

本階段只準備與驗證，沒有部署、push image、發布 Sites 或建立雲端資源。起始 main／origin/main／GitHub main 已確認一致：`7b1381f78baf698ab51aa914dd21ad76b9746ad1`。Alembic 維持唯一 head `20260913_0011`，沒有改動既有 migration。

## 拓撲與責任

瀏覽器 → Sites HTTPS 前端（現有 Vinext ESM Worker 與 `.openai/hosting.json`）→ HTTPS API reverse proxy → Backend 非 root 容器 → 外部 TLS PostgreSQL。Backend 另外連線正式 STARTTLS SMTP 與 AI provider；選用 Prometheus／錯誤 collector 只處理既有安全 telemetry。

正式 Compose 不承載第二套前端，也不建立另一個 PostgreSQL 或 Mailpit。資料持久化／備援由外部資料庫平台管理；備份 volume 明確命名為 `vocare-production-backups`。既有 `compose.local.yaml`、5433／8000／5173／8025 流程完全保留。

團隊 `APP_ENV=shared-dev` 是另一個明確環境，不是 production 的替代名稱，必須使用不同 database、role、JWT 與其他 Secret。shared-dev 禁止 Demo seed/reset；production policy、備份與發布流程不會因 shared-dev 支援而放寬。

API 容器只綁主機 loopback 8000；TLS proxy 是平台責任。防火牆禁止外部直連該 port。不要把 proxy 放到未限制來源的公開網路，也不要信任 `*` 或 `0.0.0.0/0`。確認實際 proxy peer IP，填入 `FORWARDED_ALLOW_IPS`；Uvicorn 只接受指定 IP／CIDR 的 forwarded headers。TLS 終結、憑證更新、DNS、出口限制與監控告警仍由管理者配置。

## 設定與 Secret

[空白 production 範例](../../.env.production.example) 只列名稱與說明；不是可直接啟動的設定。不得在版本控制中填值。Production 不載入 `.env`，test 也不載入；維護驗證可用 `VOCARE_SKIP_DOTENV=1` 明確禁用。開發環境仍沿用既有讀取方式。

集中式 policy 在設定載入後、建立 DB engine 之前檢查，Web lifespan 亦驗證。錯誤只列欄位名稱，沒有設定值。整數解析失敗亦不輸出輸入值。

| 設定 | Production 規則 |
| --- | --- |
| JWT_SECRET | 至少 32 字元、至少 10 種字元；拒絕 changeme／secret／development／password／example 等常見範例 |
| DATABASE_URL | PostgreSQL、非 loopback、非 test／ci／demo／template DB；密碼至少 20 字元且非弱範例；必須 require／verify-ca／verify-full TLS |
| PUBLIC_APP_URL／PUBLIC_API_URL | 必填 HTTPS origin，不含 userinfo、query、fragment；前者沿用 PUBLIC_FRONTEND_URL 相容名稱 |
| ALLOWED_ORIGINS | 明確 HTTPS origins，不能有任何 wildcard；必須包含 PUBLIC_APP_URL |
| TRUSTED_HOSTS | 明確 host，包含 API host；沿用 ALLOWED_HOSTS 相容名稱；Compose 額外容許本機 healthcheck host |
| FORWARDED_ALLOW_IPS | 必填明確 IP／CIDR，不接受 wildcard 或全網段 |
| DEMO_MODE／PASSWORD_RESET_EXPOSE_TOKEN | 必須停用 |
| SMTP | 必填 host、username、password、from；STARTTLS，587 或 2525；拒絕 Mailpit、loopback、測試寄件者 |
| OPENAI_API_KEY | 必填後端 Secret，不測試或呼叫實際 provider |
| METRICS_TOKEN | 啟用 metrics 時必須是至少 32 字元的独立強憑證；未啟用仍 404 |
| REFRESH_COOKIE_SECURE | 必須 true；HttpOnly 永遠啟用 |
| HSTS_ENABLED | 必須 true；production JSON log 與泛化錯誤保留 |
| API_DOCS_ENABLED | production 預設 false，Compose 固定 false |
| SENTRY_DSN／ERROR_TRACKING_DSN | 選用；HTTPS，從環境或 *_FILE 讀取；不加入瀏覽器設定 |

Secret 欄位支援直接環境變數或相同名稱加 `_FILE` 的絕對檔案路徑，二者不可同時設定。Compose 使用 environment-backed Docker secrets 將 DB URL、JWT、SMTP password、AI key、metrics token 掛到 `/run/secrets`；不使用 build args。Secret manager／平台注入的值不得使用 `VITE_` 或 `NEXT_PUBLIC_` 前綴。不要使用會印出完整設定的 `docker compose config`；改用 `config --quiet`。環境／容器檢視權限仍應限定管理者。

下列指令僅供管理者在安全終端產生新值；不要把輸出貼進聊天、Git、CI log 或文件：

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(48))'
```

每個用途各產生一次，不共用 JWT／Metrics／DB 密碼。直接將結果存入 secret manager；若需暫存檔，先設定 `umask 077` 並存於專案之外。`.gitignore`／Docker ignore 排除 production env、secrets、私鑰、憑證、備份、release manifests。Docker 只 COPY 必需的 Python runtime 模組／migration／maintenance scripts；沒有複製整個工作區或掛載開發原始碼。Python runtime 模組本身是必要程式內容，不以隱藏程式碼取代 Secret 管理。

JWT 輪替會使既有 Access Token 失效，需依 refresh/session 政策評估並安排重新登入；本階段不新增 keyring。Metrics token 輪替需同步更新 scraper。DB／SMTP／AI key 先確認替代憑證可用，再更新 runtime、重啟並撤銷舊值；不要以 log 驗證 Secret。保留既有 Session 與 DataAccessLog。

## Cookie、CORS、CSRF 與帳號連結

Cookie 預設 host-only、path `/api/v1/auth`，可選 `/api/v1`；不允許 `/`。若設定 domain，只接受 API 的完整 host，禁止上層 `.example.com`。登出使用完全相同的 path／domain／Secure／SameSite 清除。

若前端与 API 使用同一 site，可用 strict 或 lax。若 Sites 與 API 位於不同 site，設定 `REFRESH_COOKIE_SAMESITE=none`，並保持 Secure、HttpOnly；瀏覽器第三方 Cookie 限制仍可能阻擋登入，建議採用同 site 的自訂前端與 API 子網域。這項瀏覽器限制必須在平台驗收，不能靠 CORS 繞過。

既有 mutation／refresh／logout 保留 `X-VoCare-CSRF: 1` 與 Origin 白名單；credentials 只對允許 Origin 回應。陌生 Origin 或缺少 header 回 403；preflight 不寫資料。Access Token 僅在記憶體，不存 localStorage／sessionStorage。Email 驗證與重設連結沿用 mailer，但正式來源使用 HTTPS PUBLIC_APP_URL。Cookie、token、連結、任意 exception／body 不進 log。

## Database、migration 與 Docker

外部 PostgreSQL 需獨立 production DB 與強憑證，使用 `sslmode=verify-full` 加受信 CA 是建議設定；最低允許 `require`。不允許以 URL query 覆寫已驗證 host。連線 pool size、max overflow、pool timeout、connect timeout 分別由同名設定控制；總連線预算須乘以 worker 數，再預留 migration／backup 連線。

Runtime 一律使用 `DATABASE_URL`；Alembic 與 release migration runner 若收到 `MIGRATION_DATABASE_URL` 則優先使用，否則回退 `DATABASE_URL`。兩個 production URL 都必須由同一個受控 secret manager 注入，不可沿用 shared-dev 憑證。分離 role 時，runtime 使用最低必要權限，migration owner 只提供給單一 release runner。

Web entrypoint 不執行 `alembic upgrade`；只驗證設定與 schema 已到唯一 head，再啟動 Uvicorn。Web lifespan 再檢查 schema；ready 仍檢查 DB、revision、必要資料表，503 不洩漏連線字串。

`release` service 執行 `scripts/migrate_release.py`，使用 PostgreSQL advisory lock `80401003`，同時只容許一個 release runner。app 依賴 release 成功後啟動。不要平行啟動兩個 release pipeline；lock busy 會失敗，不假裝成功。production release 完成後先確認 schema，再啟動 app；正常 app restart 不改 schema。

映像使用 Python slim bookworm、PGDG PostgreSQL 17 client、非 root vocare、healthcheck；Compose 加上唯讀 filesystem、受限 tmpfs、cap_drop、no-new-privileges、init、45 秒 stop grace、30 秒 graceful shutdown、restart policy 與 10 MB × 3 log rotation。預設 2 workers，可調 WEB_CONCURRENCY。没有 privileged、host network 或 Docker socket mount。備份容器使用相同映像，app 對備份 volume 只讀。

## 前端正式建置

沿用 Sites 封裝 metadata／worker／assets；`.openai/hosting.json` 與 Worker entry 未重建。建置必須顯式提供公開的 `VITE_API_BASE_URL`，格式為 HTTPS API origin 加 `/api/v1`；缺值、HTTP、loopback、userinfo／query／fragment 均失敗。production Vite 不載入 `.env` 檔；local serve 保留原 proxy 與開發讀取行為。

```sh
# 由管理者透過公開設定注入 VITE_API_BASE_URL 後，在 frontend 執行：
npm run build
npm run validate:artifact
```

macOS 沒有 GNU timeout 時，直接執行 `./node_modules/.bin/vinext build`，再執行相同 `bash scripts/validate-artifact.sh`，不可略過 validator。驗證同時检查 Worker default.fetch、Sites manifest、完整 dist 內的 localhost／127.0.0.1／Secret 名稱與已提供的 Secret 值，以及正式 API URL 是否確實包含於產物。

Vinext 0.0.50 內部含有 URL parsing／cache key 的虛擬 localhost 基底與開發 host 白名單。production plugin 僅處理 Vinext dependency／virtual modules，不處理應用程式模組，並移除輸出 Wrangler 的 dev 區塊；只替換這些已知雙引號常數為不解析的 `.invalid` 基底，清空開發 host 白名單；不是任意替換使用者 API URL。依賴升級後若出現未知 loopback 字串，artifact checker 會失敗，必須重新檢視。Local serve 不套用此 production plugin。

## Release：先計畫，再由管理者操作

`scripts/release_plan.py` **只有離線 plan／manifest 寫入功能，没有部署 executor**，`--dry-run` 是預設。此工具不執行網路請求、docker up、migration、資料庫刪除或還原。以下計畫使用目前 SHA；image 可以是完整 SHA tag 或 sha256 digest，拒絕 latest。

```sh
release_sha=$(git rev-parse HEAD)
python backend/scripts/release_plan.py release --image "vocare:${release_sha}" --dry-run
python backend/scripts/release_plan.py rollback --image "vocare:${release_sha}" \
  --previous-revision 20260913_0011 --dry-run
```

實際部署由管理者另行授權；本次沒有執行以下 production 操作。每次發布要使用乾淨已審核 commit 與不可變 registry digest，不能把未提交工作區當成該 SHA 的正式映像。

1. 在安全環境注入設定與 Secret，先執行 `release_plan.py ... --validate-config`；需 APP_ENV=production。
2. 確認 Git SHA、工作區乾淨、不可變 image tag／digest 與 release notes。
3. `docker build -t "$BACKEND_IMAGE" backend`，前端執行相同 production build／artifact checks；不把 Secret 傳給 build。
4. 利用既有 backup CLI 建立備份、驗證 manifest／checksum。確認備份已複製到隔離儲存並完成還原演練，再開始 schema 變更。
5. 單獨執行 release job；失敗立即停止，不啟動新 application。
6. 選擇新 immutable application image，啟動 app，等待 `/health/ready` 成功；不得用 liveness 取代 readiness。
7. 執行 read-only smoke，另由平台依既有 Sites 流程切換已驗證前端版本。
8. 記錄 release manifest 與平台事件。具體主機／registry／DNS／Sites 權限與切換方式仍需管理者提供。

Compose 指令必須明確禁用預設環境檔載入，例如 `docker compose --env-file /dev/null -f backend/compose.production.yaml config --quiet`，Secret 由環境／secret manager 供應。手動 release 使用 `run --rm release`；啟動 app 時使用已完成的 release 流程，避免再次並行 migration。不要執行 `down -v`。

`--record /private/path/manifest.json` 必須同時提供 `--validate-config --backup-manifest ... --smoke-report ...`，會重新驗證備份且要求 smoke 全通過。新 manifest 以 0600、exclusive create 寫入，不覆蓋舊檔；僅含 SHA、image、UTC 時間、revision、backup manifest basename／checksum 與健康檢查結果，不包含 URL 或 Secret。它是管理者提供證據的紀錄，不代表本工具已部署。

## Rollback

先確認上一版 image 的 immutable digest 及其所需 schema revision。計畫中 revision 不同時預設失敗，只有經人工完成相容性評估並提供 `--ack-compatible-schema` 才列出 application rollback 計畫。這個確認不會執行任何 migration。

回滾只切換 application image／對應 Sites 版本，再等 ready 與 smoke。**不自動 downgrade migration、不自動還原或刪除 production DB。** 不相容 schema 必須停止，由管理者判斷 forward fix 或離線復原。資料庫復原依第八階段先驗 checksum、明確目標，再到新的隔離 DB 演練與驗收，由平台決定切換；現有 restore 工具仍只接受安全 `_test` 目標，不能用來覆蓋 production。

## Smoke 與 CI

`production_smoke.py --api ... --frontend ... --report ...` 只允許 HTTPS origins，不跟隨 redirect、不使用環境 proxy、不帶 Secret。只發出 GET／OPTIONS：live、ready、首頁 HTML、允許及拒絕 CORS、未登入 me=401、metrics 拒絕、docs／redoc／openapi=404。沒有照護資料寫入或登入。報告只包含布林結果。

CI 保留 PostgreSQL 17 官方 PGDG 安裝與前八階段完整測試，新增 production policy／CSRF／Host／Proxy／smoke 合約測試、以生成的短效假 Secret 執行 compose config --quiet、production image build、禁網路 image 設定驗證，以及 release／rollback plans。前端使用 reserved example domain 的公開假 API 設定做 build／掃描；不連外部 API。

本機／CI smoke 用實際 API 路由與 middleware 的 TestClient，加上無副作用的 HTTP transport；前端 Worker 渲染由既有完整前端測試驗證。這不等於已驗證真實 DNS、TLS proxy、SMTP 投遞、瀏覽器跨 site Cookie 或平台網路；正式發布前要在已授權 staging 執行相同 CLI 與人工登入驗收。

## 發布前與發布後 Checklist

發布前：確認網域／TLS、反向代理來源 IP、CORS／cookie topology、PostgreSQL TLS／pool quota、SMTP sender domain／SPF／DKIM／DMARC、Secret manager 注入／輪替、已審核 immutable image、單一 migration runner、最新備份及隔離還原、前後端全部測試與 artifact scan、rollback schema 相容性、監控 alert threshold。

發布後：確認 ready／smoke、Request ID 與泛化錯誤、無敏感 log、metrics 保護與備份成功時間、正式 Email 投遞、Cookie refresh／logout／CSRF、前端／API 版本對應、release manifest、保留上一版 image 與備份。需要寫入測試資料的帳號驗收應使用另行授權的 staging，不能擅自在正式照護資料庫測試。

常見失敗：設定驗證只列 key，從 secret manager 檢查來源，不貼值；ready revision 不符則確認 release job，勿手改 alembic_version；跨站登入失敗先檢查 Cookie／瀏覽器第三方政策；CORS 403 檢查精確 origin／header；artifact scan 失敗檢查公開 API 與依賴，不關閉掃描；migration lock busy 等候／確認既有 runner；image 不相容停止回滾並由管理者決定。

參考：[Docker Compose secrets](https://docs.docker.com/compose/how-tos/use-secrets/)、[Uvicorn proxy／graceful shutdown](https://uvicorn.dev/settings/)、[PostgreSQL PGDG](https://www.postgresql.org/download/linux/ubuntu/)。


## 最終恢復驗收紀錄

恢復時先完成唯讀 git status／完整 diff／全部未追蹤檔案檢查：18 個已追蹤修改、14 個新增檔，沒有刪除、衝突標記、TODO／FIXME、截斷檔或 Python AST 錯誤。程式與中斷前隔離測試副本一致。原先 116／63 的結果之後，啟動安全與框架範圍防護已補上；取回最後測試程序結果為後端 **118 passed、63 subtests passed**，沒有 skip。恢復後沒有修改應用核心邏輯，只補正 Docker 包裝排除規則、擴充既有 CI 映像驗證工具與此驗收紀錄。

| 驗證 | 最終結果 |
| --- | --- |
| 完整後端 pytest（隔離 PostgreSQL 17） | 118 passed、63 subtests passed；1 項既有 Starlette／AnyIO 棄用警告 |
| Production config／Cookie／Proxy／smoke／migration lock 補跑 | 13 passed、36 subtests passed |
| Python compileall | 通過 |
| Alembic heads | 唯一 `20260913_0011`，未新增 migration |
| Docker production image build | 成功，使用排除環境檔的隔離 source context |
| 容器使用者／權限 | vocare，UID/GID 999；/app、/backups 為 755 且屬於 vocare；entrypoint 755、root-owned |
| 備份工具 | pg_dump 與 pg_restore 均 17.11 |
| 映像衛生 | /app 沒有 env、Git、測試／Python 快取、node_modules、備份或私鑰檔；沒有 world-writable runtime 檔案 |
| Production 啟動失敗防洩漏 | 11 種不安全設定均拒絕，stdout／stderr 僅預期的固定欄位提示；無 Secret 值、Cookie、Token 或 traceback |
| 有效 production 設定／compose config | 使用即時生成的假憑證通過；沒有載入 .env |
| Local compose config | 原有 5433／8000／5173／8025、Mailpit、proxy、setup 依賴皆保留；未啟動或重設本機 stack |
| Release／Rollback dry-run | 通過，只列 plan，沒有 deployment executor |
| TypeScript／ESLint | 通過；0 errors、4 項既有 img 警告 |
| 完整前端測試 | 最後版本 64 passed，無 skip；包含不可隱藏應用 localhost 的回歸 |
| Production build／Sites artifact／Secret scan | 通過；無 localhost、127.0.0.1 或受保護 Secret 名称／提供的假值 |
| 缺少 production API URL 的實際 build | 正確失敗 |
| CI YAML／shell | YAML 解析與 18 個 run 區塊 bash -n 通過，PGDG 17 安裝步驟原樣保留 |
| git diff --check | 通過 |

驗收結束後已停止並移除本次專用 PostgreSQL 17 測試容器；未停止或清理既有 VoCare stack。測試 source／artifact 位於系統暫存目錄，未加入 Git。

實際映像檢查發現隔離測試產生的巢狀 Python 快取未被 Docker 原有 basename ignore 排除；已加入 `**/__pycache__` 等遞迴排除，重建後確認無殘留。這些檢查已加入 `verify_production_ci.py --image`，後續 CI 可攔下相同問題。所有驗證容器使用 network=none（專用 PostgreSQL 測試容器除外）、非 privileged、無 host network／Docker socket mount；沒有連接正式 DB／SMTP／AI／Sentry。

本機驗證映像標籤 `vocare-stage9:7b1381f78baf698ab51aa914dd21ad76b9746ad1` 只標示本次工作起點，包含尚未提交的修改，**不是該 Git SHA 的正式發布映像**。不推送此測試 image。正式 release 必須於審核後由乾淨版本重新建置，使用 registry digest。

仍需平台／人工提供並驗收：正式前端與 API 網域、DNS／HTTPS certificate、Sites／Backend host／registry、反向代理 peer IP、外部 PostgreSQL TLS／CA／權限／連線配額、SMTP sender domain 與投遞、所有 runtime Secret、真實瀏覽器跨 site Cookie 政策、備份離站保存與告警。Sentry／SMTP／AI 對外連線僅以安全 mock 驗證，未測試真實服務；遠端 GitHub Actions 尚未執行這一版。Smoke 為唯讀合約與前端 Worker 渲染測試，真正平台的 DNS／TLS／網路 smoke 須於授權 staging／發布時另行執行。

### 修改與新增檔案清單

已修改：

- `.github/workflows/ci.yml`
- `.gitignore`
- `README.md`
- `backend/.dockerignore`
- `backend/Dockerfile`
- `backend/README.md`
- `backend/app/auth_http.py`
- `backend/app/config.py`
- `backend/app/database.py`
- `backend/app/http_controls.py`
- `backend/app/main.py`
- `backend/app/observability.py`
- `backend/app/security.py`
- `backend/compose.production.yaml`
- `backend/docker/entrypoint.sh`
- `backend/tests/test_runtime.py`
- `frontend/scripts/validate-artifact.sh`
- `frontend/vite.config.ts`

新增（未追蹤）：

- `.env.production.example`
- `backend/app/production.py`
- `backend/docs/PRODUCTION_READINESS.md`
- `backend/scripts/check_startup.py`
- `backend/scripts/migrate_release.py`
- `backend/scripts/production_smoke.py`
- `backend/scripts/release_plan.py`
- `backend/scripts/verify_production_ci.py`
- `backend/tests/production_fixtures.py`
- `backend/tests/test_production.py`
- `frontend/build/production-policy.d.mts`
- `frontend/build/production-policy.mjs`
- `frontend/scripts/check-production-artifact.mjs`
- `frontend/tests/production.test.mjs`
