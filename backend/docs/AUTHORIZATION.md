# VoCare 身分與權限

## 登入流程

1. 長者或家屬呼叫對應的註冊 API。
2. 後端將密碼轉成 Argon2 雜湊後寫入 PostgreSQL。
3. 登入成功後回傳 JWT Access Token 與只能使用一次的 Refresh Token。
4. 前端在受保護請求加入 `Authorization: Bearer <token>`。
5. 後端驗證簽章、到期時間、簽發者、受眾、帳號狀態、角色與工作階段。
6. Refresh Token 每次使用後都會輪替；登出、改密碼或成功重設密碼後舊 Token 立即失效。

JWT 內容可被讀取但不能被竄改，因此 Token 不會放密碼、電話或健康資料。

## 權限矩陣

| 操作 | 長者 | 家屬 |
|---|---|---|
| 查看長者資料 | 僅本人 | 僅已綁定長者 |
| 修改基本個人資料 | 僅本人 | 僅家屬本人資料 |
| 新增、修改或解除家屬綁定 | 僅本人 | 不可 |
| 建立、查看或撤銷家屬邀請 | 僅本人 | 不可 |
| 使用邀請碼完成綁定 | 不可 | 僅目前登入家屬本人 |
| 查看或修改長者設定 | 僅本人 | 不可 |
| 查看健康資料存取紀錄 | 僅本人 | 不可 |
| 查看／建立／修改用藥 | 本人 | 已綁定且 `can_view_health=true` |
| 服藥回報 | 本人 | 已綁定且可看健康資料 |
| 產生服藥排程、稍後提醒或完成 | 本人 | 已綁定且 `can_view_health=true` |
| 建立／查看／更新行程與生活提醒 | 本人 | 已綁定且 `can_view_health=true` |
| 新增生活狀態 | 僅本人 | 不可代填 |
| 查詢生活狀態 | 本人 | 已綁定且 `can_view_health=true` |
| 查詢服藥與平安回報紀錄 | 本人 | 已綁定且 `can_view_health=true` |
| 平安回報 | 僅本人 | 不可代填 |
| 查看／建立警報 | 本人 | 已綁定且 `can_receive_alerts=true` |
| 處理警報 | 不可 | 本人且已獲警報權限 |
| 收發留言 | 本人 | 本人，且雙方已綁定 |
| 留言標為已讀 | 僅該留言收件者 | 僅該留言收件者 |
| 查看每日摘要 | 本人 | 已綁定且 `can_view_health=true` |
| 查看七日趨勢 | 本人 | 已綁定且 `can_view_health=true` |

所有 ID 都會與 Token 中的身分再次比對。只修改 JSON 中的 `senior_id`、`family_member_id` 或 `sender_role`，無法冒用他人身分。

忘記密碼端點不需登入，且無論 Email 是否存在都回傳相同訊息。密碼重設 Token 只保存雜湊、限時且只能使用一次；正式環境不得直接在 API 回傳 Token。

## HTTP 狀態

- `401 Unauthorized`：未登入、Token 無效／過期、工作階段已登出、帳號停用。
- `403 Forbidden`：已登入，但角色、本人身分、綁定或授權不符合。
- `409 Conflict`：Email 重複、重複綁定或資料狀態衝突。
- `413 Payload Too Large`：HTTP 請求內容超過後端設定上限。
- `422 Unprocessable Entity`：欄位缺少、格式錯誤或欄位組合不合法。
- `500 Internal Server Error`：未預期錯誤；API 不回傳內部例外或資料庫細節。
- `503 Service Unavailable`：就緒檢查無法連上 PostgreSQL。

所有錯誤都使用相同的 `detail`、`error.code`、`error.message` 與 `request_id` 格式；回應 header 也會包含相同的 `X-Request-ID`。
