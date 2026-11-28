# Raspberry Pi ROS 2 即時資料

現有前端為 React 19／TypeScript，使用 Vite 8、Vinext（Next App Router 相容），頁面原始碼位於 `app/`，不是 Vue。長者端入口仍為 `app/page.tsx` 的「機器人與裝置」，沿用 `app/device-management.css`。既有 AI API client 為 `app/vocare-api.ts`，開發代理為 `/api/v1`、`/health`。

## 本機啟動

Node.js 需符合 `package.json` 的版本要求。保留原本 VoCare 後端啟動方式。於 `frontend/.env.local` 加入下列**伺服器端**設定；不要加上 `VITE_` 或 `NEXT_PUBLIC_` 前綴：

```dotenv
ROBOT_API_BASE_URL=http://100.64.58.56:8000
# 必填：與這台 Pi 綁定的正式長者 profile_id（不是 account_id，也不是家屬 ID）。
# 下例 3 僅為格式示例，請改為登入帳號 /api/v1/auth/me 的 profile_id。
ROBOT_API_SENIOR_ID=3
```

`ROBOT_API_BASE_URL` 只接受沒有路徑、查詢參數或帳密的 HTTP(S) origin；只在 Vite 開發模式啟用。既有 `VOCARE_BACKEND_PROXY_TARGET` 設定照常使用（由原啟動指令或 shell 傳入）；預設為 Mac 上的 `http://127.0.0.1:8000`，與 Pi 的位址不同。若開發時已有 `VITE_API_BASE_URL`，應沿用專案原本的本機 `/api/v1` 設定，且代理驗證使用的 VoCare 後端須與登入來源相同。

```bash
cd VoCare-integration/frontend
npm run dev -- --host 127.0.0.1
```

修改環境變數後重新啟動 Vite。以 `http://127.0.0.1:5173`（或終端顯示的連接埠）登入綁定的正式長者帳號，開啟「更多功能 → 機器人與裝置」。Mac 須連上同一 Tailscale 網路。沒有設定綁定、登入失效、家屬／展示帳號、其他長者或非 loopback 來源皆無法透過此開發代理讀取住宅資料。

本機代理先向 VoCare `/api/v1/auth/me` 驗證登入與綁定，再轉送四個允許的 GET 端點；不轉送 VoCare Authorization、Cookie 與帳號標頭至 Pi，回應禁止快取。前端沿用既有的登入 token、refresh、登出及角色生命週期，不新增家屬存取路徑，也不儲存住宅地圖至 localStorage 或資料庫。

## 顯示與失效規則

- `/api/status`：2 秒；`/api/map`：5 秒；`/api/pose`：500 毫秒；`/api/scan`：200 毫秒，僅雷達模式啟用。
- 每個端點最多一個進行中的請求，回應慢時不堆疊。逾時分別為 2.5／4／1／1 秒；離頁、切換雷達、瀏覽器離線或分頁隱藏時取消對應輪詢，恢復後立即重新讀取。
- status 超過 5 秒、pose 超過 1.5 秒、scan 超過 1 秒不再視為即時資料；任何 pose 請求失敗或 `ready:false` 都立即移除位置箭頭。status 的 `localization:false`、裝置離線與 frame 不一致同樣禁止顯示即時位置。
- 地圖請求失敗或 `ready:false` 時，可保留本頁期間上次取得的地圖，明確標為「上次取得的資料・非即時地圖」，不保留位置箭頭。map age 超過 15 秒、時間未提供或 status 表示地圖未更新時也標為舊資料。403／401 不保留可見地圖。
- 最後更新時間由取得時間減去 `age_seconds` 計算，並另外列出最後取得時間，使用台北時間。沒有提供 age 時不捏造更新時間。
- 電池 `null`、馬達 `not_connected` 顯示「尚未串接」。Android 手機回報仍留在原設備詳細資訊中，與 Pi 的電池和連線分開。

## Canvas 與座標

`app/robot/geometry.ts` 將 ROS row-major 資料的低 Y 列翻轉至 Canvas 底部，0 為白色、100 為深灰、-1 為淺灰，其他數值依佔據程度內插。地圖以網格自身軸向等比例呈現；世界座標先減去 origin，再旋轉 `-origin.yaw`，除以 resolution 後套用同一縮放、平移及 Y 反轉。箭頭方向為 `-(pose.yaw - origin.yaw)`，不使用固定中央圖示。可按鈕縮放、重新置中，亦可拖曳。

參考 ROS 官方 [OccupancyGrid](https://docs.ros.org/en/jazzy/p/nav_msgs/msg/OccupancyGrid.html) 與 [MapMetaData](https://docs.ros.org/en/jazzy/p/nav_msgs/msg/MapMetaData.html) 訊息定義。雷達使用 `angle_min + 原始索引 × angle_increment`；前方朝上、左方朝左。先保留索引再略過 null、非有限或超量測範圍值，不產生隨機掃描點。

## 驗證

```bash
npm run typecheck
# 需提供真正的正式 AI API URL，沿用既有 production policy：
VITE_API_BASE_URL=https://your-vocare-api.example.com/api/v1 npm run build
node --experimental-strip-types --test tests/*.test.mjs
npm run test:robot
npm run test:robot:browser
# 選用：只讀真機資料；VoCare 身分由隔離測試服務提供，不讀取正式資料庫：
ROBOT_API_BASE_URL=http://100.64.58.56:8000 npm run test:robot:browser -- --live
```

代理測試與瀏覽器測試須允許本機 loopback listener；瀏覽器驗證使用已安裝的 Playwright Chromium，若無則使用系統 Google Chrome。預設瀏覽器驗證使用獨立測試資料，截圖寫入被 Git 忽略的 `outputs/robot-verification/`；`--live` 不儲存真實住宅地圖截圖。現有 `settings-stabilization` 真實服務 E2E 仍透過 `python3 ../scripts/run_e2e.py --repeat 1 --grep 'settings stabilization'` 執行，需要 Docker／PostgreSQL／Mailpit。

2026-11-22 驗證結果：TypeScript 與新增模組 ESLint 通過；Build／artifact 驗證通過，完整前端測試 342 項全部通過（含 12 項機器人測試及既有 family-permissions、daily-checkin）。Build 使用 `https://api.example.com/api/v1` 作驗證用的正式設定，並未設定或部署真正的正式 VoCare API；部署時必須改成實際服務位址。產物另外確認未內嵌私人 Robot API 位址或其伺服器環境變數。

隔離與真機瀏覽器驗證皆通過：地圖／箭頭與雷達像素、控制、網路中斷恢復、390px／200% 字級、嚴重無障礙問題檢查及既有設定頁導覽。真機四個 GET 均成功，地圖當時為 238×220／約 0.05 公尺一格，scan 有 1080 筆，pose frame 為 map。未寫入 Pi，也未儲存真實地圖截圖。

既有 `settings-stabilization` 真實服務 E2E 已嘗試執行，但這台 Mac 未安裝 Docker，測試服務無法啟動；這項仍未完成，不能以隔離瀏覽器驗證取代其完整驗收。

## 正式部署界線

**這次不新增正式環境的機器人 gateway。** Vite proxy 不會隨 build 部署；正式站點須由具有 VoCare 身分驗證與伺服器端裝置授權的後端代理提供同源 `/robot-api/api/{status,map,scan,pose}`。後端必須以已驗證身分查出該帳號獲授權的裝置，再透過私人網路存取 Pi；不能信任瀏覽器傳入的長者 ID，也不能將此開發用單一 ID 綁定當成正式裝置管理。

正式 gateway 應使用 no-store、限制四個 GET 端點，且不得把家庭地圖、位置或掃描轉為公開網址。家屬若未來需要讀取，須另外實作裝置及位置授權檢查。目前前端只在長者裝置頁掛載輪詢；所有移動、馬達、Nav2 與方向控制保持停用，未更動 Pi 上的 ROS 2 或 FastAPI。

## 本次檔案清單

| 檔案 | 用途 |
| --- | --- |
| `app/page.tsx` | 原裝置頁掛載即時資料與六項狀態，保留其餘卡片 |
| `app/device-management.css` | 原卡片內的模式、Canvas 與響應式樣式 |
| `app/robot/types.ts` | 四個 Robot API 的資料型別 |
| `app/robot/client.ts` | 同源請求、資料驗證與既有登入更新 |
| `app/robot/polling.ts` | 非重疊、逾時與可取消輪詢 |
| `app/robot/use-robot-telemetry.ts` | 各頻率輪詢、時效、離線及授權失效處理 |
| `app/robot/geometry.ts` | 地圖與位置座標轉換、網格顏色、雷達投影 |
| `app/robot/canvas-size.ts` | 響應式尺寸與像素密度 |
| `app/robot/map-canvas.tsx` | 地圖、位置箭頭、縮放與置中 |
| `app/robot/radar-canvas.tsx` | 雷達點、原背景與公尺刻度 |
| `app/robot/device-telemetry.tsx` | 模式選擇、狀態、資料來源與身分隔離 |
| `build/robot-proxy.ts` | 開發代理的登入、裝置綁定與憑證隔離 |
| `vite.config.ts` | 合併 `/robot-api`，保留 `/api/v1` 與 `/health` |
| `package.json` | 型別檢查與機器人驗證指令 |
| `tests/robot-telemetry.test.mjs` | 座標、無效距離、輪詢、離線、定位及資料失效 |
| `tests/robot-proxy.test.mjs` | 真實 HTTP 代理的角色、綁定、端點與隱私檢查 |
| `tests/robot-auth.test.mjs` | 共用登入更新與取消請求 |
| `scripts/verify-robot-browser.mjs` | 隔離／真機 Canvas、響應式與無障礙驗證 |
| `README.md`、`docs/ROBOT_TELEMETRY.md` | 文件入口、啟動與部署界線 |
