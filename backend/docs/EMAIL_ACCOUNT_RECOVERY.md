# 第七階段：Email 驗證與帳號復原

## 資料與流程

沿用既有 UserAccount、AuthSession、FamilyInvitation、SeniorFamilyLink 與 PostgreSQL auth_attempt_buckets。沒有第二套帳號或 Session，也沒有新增 Token 資料表。

既有 password_reset_tokens 增加 purpose，允許 verify_email／reset_password。每筆仍有唯一 hash、account_id、expires_at、used_at、created_at。Token 由 secrets.token_urlsafe(48) 產生；資料庫僅保存 SHA-256 hash，原始值只在寄信函式的記憶體與使用者收到的信件中。

新註冊：建立 Email 未驗證帳號 → SMTP 寄出驗證信 → 回傳寄信提示，不核發 Access Token／Session → 使用者點連結並確認 → 同一交易內更新 email_verified 與 used_at → 正式登入。

Email 尚未驗證的新帳號不能正式登入，也不能透過舊註冊路由取得 Session。新欄位 email_verification_required 對新帳號預設 true；migration 之前的帳號為 false，保留登入資格但不假裝 Email 已驗證。Demo 登入仍由 DEMO_MODE 控制。

忘記密碼：輸入 Email → 後端寄出短效連結 → 新密碼符合 10–128 字元 → 鎖定帳號及 Token → 寫入 Argon2id hash、更新 password_changed_at、消耗同用途未使用 Token、撤銷帳號全部 AuthSession，並重設帳號失敗／鎖定狀態。舊 Access Token 下一次 API 即無效，舊 Refresh Token 無法續期。密碼重設不會偷偷改變 Email 驗證狀態。

同一帳號先鎖帳號再讀 Token；寄送與確認使用相同鎖定順序。重寄只保留最新同用途連結，驗證與重設用途互不混用。SMTP 失敗會回滾新 Token，舊連結仍可用；新註冊帳號若已建立但寄送失敗，可用登入畫面的「寄送 Email 驗證信」重試，不必重新建立帳號。

## API

| API | 輸入／結果 |
| --- | --- |
| POST /api/v1/auth/register | 白名單角色與既有註冊欄位；201 message，無登入 Token |
| POST /api/v1/auth/email-verification/request | email；202 泛化 message |
| POST /api/v1/auth/email-verification/confirm | token；204 |
| POST /api/v1/auth/password-reset/request | email；202 泛化 message |
| POST /api/v1/auth/password-reset/confirm | reset_token、new_password；204 |

舊 register/senior、register/family 路由同樣須驗證；forgot-password、reset-password 相容路由沿用相同服務，不再於 API 回傳原始 Token。request／confirm 都要求現有 X-VoCare-CSRF: 1 與既有 Origin 檢查。帳號由一次性 Token 對應，不接受 actor ID；錯誤／過期／重用 Token 為 401，輸入格式錯誤為 422，SMTP 未設定或寄送失敗為 503。

有效及不存在 Email 的正常申請回應相同。寄信依 Email 與來源分別使用既有 DB 限流，預設每個 Email 15 分鐘三次、每個來源 15 分鐘二十次；確認端沿用來源登入請求上限，防止暴力嘗試。SMTP 成功表示 SMTP server 接受郵件，不代表外部信箱已投遞成功。

家屬先註冊、驗證、登入，再接受既有短效一次性邀請。沒有新增綁定路由；九類權限仍預設關閉，由長者逐項授權。前六階段 API 與業務邏輯保留。

## SMTP 與本機 Mailpit

已更新根目錄與 backend 的 .env.example，未讀取或修改真實環境檔。

| 變數 | 本機 Compose | 正式環境 |
| --- | --- | --- |
| SMTP_HOST | mailpit | SMTP 供應者主機 |
| SMTP_PORT | 1025 | 通常 587，STARTTLS |
| SMTP_USERNAME | 空白 | 供應者帳號 |
| SMTP_PASSWORD | 空白 | 僅後端環境變數提供 |
| SMTP_FROM | noreply@vocare.local | 已授權寄件地址 |
| SMTP_TLS | false | true，驗證伺服器 TLS 憑證 |
| PUBLIC_FRONTEND_URL | http://localhost:5173 | 明確 HTTPS 前端網址，不能帶 query／fragment |
| EMAIL_VERIFICATION_EXPIRE_MINUTES | 60 | 可調整 |
| PASSWORD_RESET_TOKEN_EXPIRE_MINUTES | 既有預設 30 | 可調整 |
| ACCOUNT_EMAIL_LIMIT | 3 | 每個 Email／既有 15 分鐘窗口 |
| ACCOUNT_EMAIL_SOURCE_LIMIT | 20 | 每個來源／既有窗口 |

Mailpit 僅加入 compose.local.yaml，port 綁定 127.0.0.1:1025 與 127.0.0.1:8025。原有 5433、8000、5173 保持不變。沿用既有本機啟動命令：

```sh
docker compose -f compose.local.yaml up --build -d
```

本機信件在 http://localhost:8025 查看，不寄到真實信箱。若後端直接在主機執行，SMTP_HOST 改為 localhost。未執行 Docker Compose 啟動或讀取其真實環境檔；上述命令由使用者驗收時執行。

production compose 沒有 Mailpit；明確傳遞 SMTP 變數，app 增加寄信出口網路，PostgreSQL 仍在 internal 網路。SMTP 支援 STARTTLS（587），不是 implicit TLS 的 465。未設定寄信服務會明確回報錯誤；Compose 的必要參數也會阻止缺設定的啟動。郵件為繁體中文純文字與 HTML，包含用途及到期分鐘數。

SMTP/debug log 不輸出 Token 或連結。前端 Referrer Policy 為 no-referrer。部署反向代理／外部分析服務時，也請避免保存帶 Token 的完整 query URL；此專案不會替外部基礎設施變更 log 設定。

## Migration 與驗證結果

新增單一 migration 20260913_0011，接續 20260913_0010；既有 migration 未修改。唯一 Alembic head：20260913_0011。

隔離 PostgreSQL 的 base 升級、保留帳號後升級 head、downgrade 一版、重新 upgrade 均通過；驗證既有帳號 hash、未驗證狀態、聯絡人與重複 seed 保留。降版時先消耗未使用的驗證 Token，避免移除 purpose 後把它當成密碼重設 Token。

- 完整後端 pytest：94 passed、27 subtests passed；1 項既有 Starlette deprecation warning。
- Python compileall：通過。
- 前端完整測試：61 passed。
- TypeScript：通過。
- ESLint：0 errors、4 項既有圖片警告。
- Production build：通過。macOS 無 GNU timeout，直接執行既有 vinext build。
- Sites artifact validation：通過；保留原 hosting 設定。
- git diff --check：通過。

所有測試在排除環境檔的隔離副本、清空繼承環境及隔離 PostgreSQL 執行；SMTP 使用 mock，沒有連線到真實 SMTP，也沒有寄送真實 Email。前端使用 happy-dom；這不代表已完成真人瀏覽器視覺驗收。既有 CI 會自動收集新增 pytest 與前端測試，本階段未 push，因此沒有新的遠端 CI 結果。

## 瀏覽器驗證步驟

1. 啟動本機 stack，開啟 localhost:5173 與 Mailpit localhost:8025。
2. 註冊新長者，應顯示「驗證信已寄出」且尚未登入。直接用帳密登入應被拒絕。
3. 在 Mailpit 開啟最新驗證信，點連結，再按「確認」。成功後網址 Token 應移除；現在可登入。
4. 重開已使用連結应顯示失效。重寄後舊信連結也不能再用；短時間過量申請應受到限制。
5. 登入頁按「忘記密碼」，分別輸入已存在及不存在的 Email，正常申請提示應相同。
6. 使用最新重設信連結輸入新密碼；成功後網址 Token 移除、回登入頁。舊密碼失效，新密碼可登入；另一瀏覽器原有 Session 下次 API 需重新登入。
7. 開發者工具確認 localStorage、sessionStorage 與 Cookie 沒有驗證／重設 Token；Token 僅在當次確認 request body。
8. 新家屬完成 Email 驗證後接受長者邀請，仍需長者逐項授權；回歸飲水、摘要、聯絡人、Demo 通話與撤權畫面。
9. 測試 SMTP 暫時停止時，申請不得先顯示成功；恢復後可重試。手機窄視窗與桌面檢查 label、鍵盤焦點、送出中停用及錯誤訊息。

## 修改範圍與未執行事項

新增：backend/app/account_recovery.py、backend/app/mailer.py、backend/alembic/versions/20260913_0011_account_recovery.py、backend/tests/test_account_recovery.py、frontend/app/account-recovery.tsx、本文件。

更新：兩份 .env.example；compose.local.yaml、backend/compose.production.yaml；backend/app/{auth_sessions,config,main,models,schemas,services}.py；backend/tests/{conftest,http_client,test_api,test_auth_migration,test_auth_security,test_runtime}.py；frontend/app/{auth-gate,auth-session}.tsx/ts、layout.tsx、frontend/tests/auth-security.test.mjs。

沒有 commit、push、PR、部署、reset-demo 或清除既有資料。沒有更動首頁眼睛／嘴巴、電話 Demo 安全界線與其他業務邏輯。真實 SMTP 投遞、Mailpit 實機操作與真人瀏覽器畫面仍待使用者驗收；電話仍是 Demo，Email 流程本身已使用 SMTP。

參考：[OWASP 忘記密碼指引](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html)、[Mailpit Docker 文件](https://mailpit.axllent.org/docs/install/docker/)。
