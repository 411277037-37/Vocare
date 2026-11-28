# 第六階段：帳號與登入安全

## 結構與信任邊界

沿用 `user_accounts`、`seniors`、`family_members`、`senior_family_links`、`auth_sessions`、`family_invitations`，沒有第二套帳號系統。Sites 的 `frontend/app/chatgpt-auth.ts` 保留；平台身分不能取代後端 Bearer Token。

- 帳號：Email 經服務正規化，資料庫另以 `lower(btrim(email))` 唯一索引防止競態；既有 Argon2id 密碼套件；新密碼 10–128 字元。新增未驗證狀態、失敗計數與時間窗、鎖定時間、密碼修改及更新時間。
- Session：隨機 Refresh Token 只保存 SHA-256 hash，另記錄是否展示登入。`used_refresh_tokens` 保存已輪替 hash 與 session 外鍵；重用會撤銷該 session，包括它核發的 Access Token。例外：被換掉不到 `REFRESH_REUSE_GRACE_SECONDS`（預設 10 秒）的 token 視為分頁或重新整理的競態，改發新 token、不撤銷（2026-11-23 兩個分頁相隔 75 ms 續登後，1.7 秒後仍帶舊 Cookie 的請求讓使用者被登出）；秒數從該 token 被換掉時起算，重送不會延長。其他裝置獨立 session 不受影響。
- 邀請：沿用 hash、到期、單次使用限制，新增建立者與使用時間；新邀請預設一小時。接受後九類敏感權限全部關閉。舊紀錄無法還原精確使用時間，migration 以建立時間補歷史已使用紀錄。
- `auth_attempt_buckets`：以 HMAC 後的帳號／來源識別保存計數、時間窗與鎖定時間。PostgreSQL upsert 與 row lock 支援跨 service／worker 競態；不保存原始來源或密碼。帳號與來源 15 分鐘內五次失敗鎖定，成功重設；另限制來源登入與註冊總請求。

## API 與瀏覽器

| API | 行為 |
| --- | --- |
| POST `/api/v1/auth/register` | 白名單 senior/family 建立對應 profile；拒絕 admin 與多餘 actor 欄位 |
| POST `/api/v1/auth/login` | 統一錯誤「Email 或密碼錯誤」，包含不存在、停用、密碼錯誤、被限制 |
| POST `/api/v1/auth/refresh` | 無 JSON Refresh Token；讀取 Cookie、輪替後重設 Cookie |
| POST `/api/v1/auth/logout` | 撤銷目前 session，清 Cookie |
| POST `/api/v1/auth/logout-all` | 撤銷帳號所有 session，清 Cookie |
| GET `/api/v1/auth/me` | 傳回驗證後帳號、角色、profile、Email 未驗證與展示狀態 |
| GET `/api/v1/auth/config` | 僅回傳是否開啟展示入口 |
| POST `/api/v1/auth/demo` | 僅開發環境且 DEMO_MODE 開啟時可用；不接受前端密碼 |
| POST `/api/v1/seniors/{id}/family-invitations` | 長者本人建立邀請 |
| POST `/api/v1/family-invitations/redeem` | 登入家屬接受短效一次性邀請 |

既有角色專用註冊路由保留相同安全契約。Access Token 預設 15 分鐘，驗證 HS256 簽章、sub、role、profile_id、sid、jti、iat、exp、iss、aud、type=access，並逐次確認帳號與 DB session 有效。

Refresh Cookie `vocare_refresh`：HttpOnly、SameSite=Strict、Path=/api/v1/auth、預設七天；staging/production 強制 Secure。原始 Refresh Token 不在 JSON、localStorage、sessionStorage。Access Token 僅存在記憶體；reload 呼叫 refresh 再 me；同頁 refresh 合併、可用時使用 Web Locks 協調分頁。API 401 僅重試一次；失敗、登出或 BFCache 恢復會先清除敏感 React 畫面。

Cookie 登入／註冊／refresh／登出要求 `X-VoCare-CSRF: 1`，有 Origin 時必須精確符合設定。跨站自訂 header 需要 CORS preflight；不允許萬用 origin。登入回應與 API 客戶端禁止快取。前後端應使用同站部署或代理；SameSite=Strict 不支援任意第三方跨站 Cookie。

所有業務 API 繼續使用既有 Token 授權層。長者只能讀寫自己的資料；家屬必須有效綁定並逐項符合九類權限。聯絡人／通話仍使用 can_use_messages。未登入／失效為 401，權限不足為 403；前端角色選單無法覆寫 Token 身分。

## 手動設定與啟動

本次未讀取或改寫真實環境檔。既有 JWT_SECRET 設定沿用，但移除固定 fallback；沒有足夠長度的 secret 啟動會失敗。

請自行執行以下命令產生新的隨機值，再自行填入本機環境設定；不要貼到聊天或提交 Git：

```sh
python3 -c 'import secrets; print(secrets.token_urlsafe(64))'
```

必要：`JWT_SECRET`（至少 32 字元；以上產生 64 隨機 bytes）。本機展示另設 `DEMO_MODE=true`；一般帳號使用 `DEMO_MODE=false`（預設）。保留既有 DATABASE_URL、ALLOWED_HOSTS。

可選預設值：`ACCESS_TOKEN_EXPIRE_MINUTES=15`、`REFRESH_TOKEN_EXPIRE_DAYS=7`、`REFRESH_REUSE_GRACE_SECONDS=10`、`LOGIN_FAILURE_LIMIT=5`、`AUTH_WINDOW_MINUTES=15`、`LOGIN_REQUEST_LIMIT=60`、`REGISTRATION_LIMIT=20`、`ALLOWED_ORIGINS=http://localhost:5173`。後四項限流值可經後端環境設定覆寫。正式環境使用 `APP_ENV=production`、明確 HTTPS origin、DEMO_MODE=false；不得啟用 PASSWORD_RESET_EXPOSE_TOKEN。

Docker Compose 已傳遞 JWT_SECRET、DEMO_MODE 與 Token 有效期；連接埠未變。設定後沿用目前 `docker compose -f compose.local.yaml up --build -d` 與既有 setup。ensure_demo 在 DEMO_MODE=false 時跳過；true 時 idempotent 建立既有展示帳號與聯絡人。未執行 reset-demo.sh。

## Migration 與 CI

唯一 head：`20260913_0010`，接續 `20260911_0009`。測試由 0009 建立保留帳號，再 upgrade head、setup 兩次、seed、downgrade 一版、upgrade，確認既有 hash、聯絡人與帳號保留。測試資料庫名稱必須以 `_test` 結尾，migration 使用獨立全新 DB。

`.github/workflows/ci.yml` 在 main 的 push／PR 執行：隔離 PostgreSQL 17 service、Python 鎖定 requirements、migration 往返與完整回歸；Node 22、npm ci、TypeScript、ESLint、production build、前端測試及 Sites 產物驗證。JWT 測試 secret 每次隨機產生；AI 呼叫使用 mock；沒有部署步驟或正式 secret。

驗證結果：後端 82 passed、27 subtests passed（1 項既有 Starlette deprecation warning）；前端 53 passed；TypeScript 通過；ESLint 0 errors、4 項既有圖片警告；production build 與 Sites artifact 驗證通過。

本機驗證使用不包含環境檔的隔離原始碼副本、清空繼承環境及暫存 PostgreSQL。macOS 未安裝 GNU timeout，production build 直接執行與原 build script 相同的 vinext build，再執行 Sites artifact validator；CI Ubuntu 執行原 npm run build。遠端 Actions 需由使用者後續 push／PR 才會執行。

## 畫面驗證

1. 設定並啟動後，開啟 localhost:5173。DEMO_MODE=false 時應沒有展示入口。
2. 建立長者帳號，確認進入長者首頁且 Email 顯示尚未驗證；「帳號與登入」可建立一次性邀請碼。
3. 另一個瀏覽器設定檔建立家屬帳號。接受邀請前看不到長者資料；接受後仍需逐項授權。
4. 長者重新載入綁定家屬，到既有設定與隱私頁授權；家屬查看對應分類。撤銷後下一次 API 應 403，畫面清除該分類。
5. 重新整理應恢復同一帳號。開發者工具確認只有 HttpOnly refresh Cookie，storage 沒有 Token；refresh 回應不含 Refresh Token。
6. 登出後按瀏覽器上一頁應仍無敏感資料；登出所有裝置後，另一個設定檔下一次請求也需重新登入。
7. 同一帳號與來源連續五次錯誤密碼後，即使改正仍暫時限制；不存在帳號與密碼錯誤文字一致。
8. 本機設定 DEMO_MODE=true 並重啟／setup 後，使用獨立「進入展示模式」入口；切換展示身分會重新向後端登入。電話依然 Demo，不實際撥號。
9. 在手機窄視窗與桌面檢查登入表單、帳號選單與鍵盤焦點；此項仍需真人瀏覽器視覺驗收，DOM 測試不代表實機結果。

未串接 Email 驗證／寄信、SMS、外部身分服務或真實電話。Email 不會假裝已驗證；電話仍 Demo。尚未執行遠端 CI、真實瀏覽器視覺驗收、commit、push 或部署。

安全設計參考 [OWASP OAuth2](https://cheatsheetseries.owasp.org/cheatsheets/OAuth2_Cheat_Sheet.html) 與 [OWASP CSRF](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)。
