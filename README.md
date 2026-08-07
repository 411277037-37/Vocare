# VoCare 本機整合版 v1.2.0

本版僅移除「完整功能模組」說明頁及其導覽入口；老人端、家屬端、資料同步與各項實際功能均保留。

這個資料夾包含已串接的 VoCare 前端、FastAPI 後端與 PostgreSQL。本版只在自己的電腦執行，不會把後端或資料庫公開到網路，也不會更新原本的 ChatGPT Sites 公開網址。

## 需要先安裝

- Docker Desktop
- macOS、Linux，或可執行 Docker Compose 的環境

## 啟動

在終端機進入此資料夾後執行：

```bash
chmod +x start-local.sh stop-local.sh verify-local.sh reset-demo.sh
./start-local.sh
```

第一次啟動需要下載映像與安裝前端套件，會比之後久。看到前端與後端都完成啟動後，開啟：

- VoCare 本機前端：http://localhost:5173
- FastAPI 文件：http://localhost:8000/docs
- 後端就緒檢查：http://localhost:8000/health/ready

畫面進入「更多功能」後會顯示「本機後端已連線・兩端資料已同步」。

## 展示帳號

前端會自動使用展示帳號登入：

| 身分 | Email | 密碼 |
|---|---|---|
| 長者 | `senior@vocare.demo` | `SeniorDemo123!` |
| 家屬 | `family@vocare.demo` | `FamilyDemo123!` |

## 已串接的操作

- 讀取、新增與完成提醒
- 讀取今日用藥，確認服用、稍後提醒與略過
- 儲存喝水、吃飯、睡眠與身體狀態
- 儲存平安回報
- 家屬端讀取今日摘要
- 老人端新增提醒後，照顧端立即讀取並顯示待完成行程
- 老人端的提醒完成、用藥、生活回報和平安回報同步到照顧端
- 照顧端開啟期間每 5 秒自動同步，切回分頁或進入照顧端時也會立即更新
- 老人端與照顧端留言寫入後端並雙向同步
- 重新整理頁面後從 PostgreSQL 重新讀取資料

## 驗證真的有連接

系統啟動後，另外開一個終端機執行：

```bash
./verify-local.sh
```

驗證會實際登入長者與家屬帳號，由老人端新增提醒，再以照顧端帳號立即讀取；同時更新服藥、生活狀態及平安回報，重啟測試用 FastAPI 後再讀回同一筆資料。看到 `"status": "passed"` 代表兩端同步、HTTP 與 PostgreSQL 持久化都成功。

## 停止與資料保存

```bash
./stop-local.sh
```

停止後 PostgreSQL 資料仍保留在 Docker volume，下次啟動不會清空。若只想把展示資料重設成初始狀態，可在系統啟動期間執行：

```bash
./reset-demo.sh
```

不要使用 `docker compose down -v`，除非確定要刪除整個本機資料庫。
