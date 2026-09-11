# 第五階段：聯絡人與 Demo 通話

所有聯絡人及通話紀錄均以 PostgreSQL 為真實來源。沒有電信 provider、`tel:` 連結、錄音或逐字稿；Demo 的接通不代表對方實際接聽。

## 資料結構

- `senior_contacts`：長者、可選的既有 `user_accounts` 家屬 FK、姓名（80 字）、關係（30 字）、正規化電話、initials、常用、順序、啟用、緊急聯絡人標記、建立者及建立／修改時間。家屬帳號必須對應該長者的 `SeniorFamilyLink`；省略時依已綁定家屬電話或完整姓名／關係唯一比對。
- 有效聯絡人的 `(senior_id, name, relationship, phone)` 有 PostgreSQL partial unique index。停用保留原 ID，通話 FK 不刪除。
- `call_records`：長者、contact ID 或受控 `119` system target、Token 發起者、button／voice／emergency、狀態、姓名／關係快照、後端時間及秒數、Demo 標記、冪等 UUID、受控失敗代碼與空 provider reference。不保存完整電話快照。
- 119 不在一般聯絡人表，不允許以一般電話或名稱偽裝；API 要求 `source=emergency` 與嚴格布林 `emergency_confirmed=true`。

## API

| 方法 | 路徑 | 行為 |
| --- | --- | --- |
| GET / POST | `/api/v1/seniors/{senior_id}/contacts` | 清單／建立，常用優先，再依 display order、ID |
| PATCH | `/api/v1/contacts/{contact_id}` | 修改資料、常用、順序或啟用狀態；順序於儲存時一次送出 |
| DELETE | `/api/v1/contacts/{contact_id}` | 實際設為 inactive |
| GET / POST | `/api/v1/seniors/{senior_id}/call-records` | 歷史／建立 Demo 紀錄 |
| PATCH | `/api/v1/call-records/{call_id}` | 由後端驗證狀態轉換 |

歷史清單依後端建立時間與 ID 遞減，`limit` 預設 20、範圍 1–100，`before_id` 為游標。

長者僅能存取自己資料；家屬必須已綁定且 `can_use_messages=true`。未授權 403、找不到 404、格式錯誤 422、重複或非法轉換 409。修改通話另限 Token 中的原發起者。建立者、Demo 標記、秒數與時間不可由 request body 指定。

聯絡資料沿用 `messages` 的 DataAccessLog 分類與五分鐘去重；resource identifier 僅含 `contacts`／`call-records` 與 ID，不含電話或姓名。資料庫寫入例外也會移除含敏感參數的原始 exception context。

## 通話流程

選聯絡人／語音唯一匹配 → 確認 → initiated → ringing → 使用者按「模擬接通 Demo」→ connected → 掛斷 → ended。

initiated／ringing 可 cancelled 或 failed；connected 可 ended 或 failed。終態不能回退，相同狀態重送不重設時間。後端以 connected_at 至 ended_at 計算秒數。`(initiated_by_account_id, idempotency_key)` 唯一索引確保併發重送只產生一筆；不同 payload 重用 key 回傳 409。

語音用確定性姓名／關係／別名比對，不新增 AI 呼叫；多筆要求選擇、零筆顯示找不到。119 在普通確認後還需醒目的第二次確認，並提示真實緊急情況使用實際電話。

## Migration 與 setup

Alembic 單一 head：`20260911_0009`，接續 `20260908_0008`。升版只新增兩張表，降一版只移除這兩張新表，原有使用者資料保留。

`ensure_demo.py` 與 `seed_demo.py` 在明確的 development setup 中呼叫 `ensure_demo_contacts`。小美連結既有 Demo 家屬帳號；志明及林小姐為普通聯絡人。建立採單一交易及 advisory lock，重跑不新增、不恢復停用聯絡人；正式環境禁止產生展示聯絡人。seed 現在保留已存在的展示帳號與資料，沒有自動呼叫 reset。

## 驗證

- `tests/test_contacts_calls.py`：CRUD、排序、格式、權限、日誌、冪等併發、快照、軟刪除、狀態與時長、緊急 Demo、seed。
- `tests/test_contacts_migration.py`：需要全新的、專用 `_test` PostgreSQL，透過 `MIGRATION_TEST_DATABASE_URL` 指定。驗證升至 0008、保留使用者、升至 head、重跑 setup/seed、降一版再升版。
- `frontend/tests/contact-calls.test.mjs`：React DOM 操作、語音比對、失敗、取消、防連點、119、家屬輪詢與權限撤銷。

畫面驗收：啟用既有本機 setup 並套用 migration → 長者首頁右下「打電話」→ 選聯絡人 → 確認撥打 → 模擬接通 → 等幾秒後掛斷。家屬「留言與聯絡」每五秒更新，應看到同一筆 Demo 記錄、台北時間及後端秒數。可在家屬頁新增／編輯／停用聯絡人；停用後既有通話快照仍在。語音入口可說「打給女兒」，建立兩位女兒測多重選擇，再說不存在姓名測零匹配。撤銷留言權限後，家屬清單與通話紀錄清除。
