# VoCare Android：前景位置／手機狀態回報

沿用 Kotlin DSL、Jetpack Compose 與模板工具鏈；minSdk 26。只提供長者登入與前景回報，沒有背景服務、WorkManager、AlarmManager 或背景位置權限。未連接 Gemini 分支。

## 本機執行

1. Android Studio 開啟此目錄，使用既有 SDK／Gradle 設定。
2. local.properties 由本機 Android Studio 管理並受 ignore 保護。可參考 local.properties.example 加入 `vocare.apiBaseUrl`；預設 Android Emulator 使用 `http://10.0.2.2:8000`。
3. 模板維持 targetSdk 37；Android 17 Debug 會先請求本機網路權限（ACCESS_LOCAL_NETWORK），拒絕時不登入。Release 不宣告此開發用權限。
4. 實體手機與 Mac 使用同一可信任 Wi-Fi，在未追蹤的 local.properties 填入 Mac 的私有 LAN origin（不含 path、query、帳密）。確保 backend 對該本機網路可達；本 App 不變更 backend 監聽／防火牆設定。Debug HTTP 沒有加密，只使用專用測試帳號，不要用真人帳號或醫療資料。
5. 專用測試長者需預先使用既有帳號流程建立／驗證。App 不建立帳號、修改家庭綁定或改變分享權限。
6. 只在操作者明確登入並按「上報一次」或「開始定期上報」後送出。定期每輪結束後等待 60 秒；任何待重送事件會停下排程，請按「重試尚未成功的回報」。

Release 的 API origin 透過 Gradle property `vocare.releaseApiBaseUrl` 設定；例如使用保留的 `https://api.example.invalid` 說明用途。預設空白、不指向正式服務；未設定或非 HTTPS 時拒絕登入。主 Manifest 禁止 cleartext；只有 debug overlay 允許 cleartext，程式更限制 HTTP 為 loopback／私有 IPv4 origin。沒有憑證 pinning 覆寫、信任所有憑證、redirect 或自動 HTTP retry。

## 契約與資料流

- POST `/api/v1/auth/login` → 記憶體 access_token → GET `/api/v1/auth/me`。只有 active senior 可用；路徑 ID 只從 me.profile_id 取得。登入回應其他身分欄位不採信。
- Bearer 與 `X-VoCare-CSRF: 1` 沿用原有契約。Refresh Cookie 不接收、不持久化；Access Token 到期須重新登入，不另造 refresh 流程。
- FusedLocationProviderClient 使用官方 coarse/fine permission 流程，接受概略位置，要求目前位置而非預設重用 lastLocation；無權限／定位不可用時仍可回報裝置。
- 正式 schema **沒有 android source 值**：Android provider 為 gps/network 時映射相同值，fused 或其他來源用 unknown。不得自行宣稱 GPS 精準度。
- BatteryManager sticky broadcast、ConnectivityManager capabilities、BuildConfig.VERSION_NAME 提供真實手機資訊。network_type 為 wifi/cellular/offline/unknown；不推測伺服器可達性。
- POST `/api/v1/seniors/{me.profile_id}/locations` 與 `/device-status`；UTC Instant 時間、兩筆獨立 UUID。body 不含 senior_id 或其他額外欄位。
- 每輪事件先放記憶體佇列。重送沿用原封不動的 UUID／時間／JSON；成功的那一類即移出佇列，不會因另一類失敗重送。若回應遺失，手動重送仍使用同事件 ID，依既有後端冪等約束處理。
- 409／422 不偷偷修正 payload 或换 UUID；需操作者停止並重新登入／確認手機設定。登入、401／403、登出與 ViewModel 清除均清除身分／Token／佇列；舊登入回應不能恢復已登出身分。
- Activity onPause 即取消定位與 HTTP、停止排程；返回、旋轉後不自動開始。尚未成功的同 Session 事件在記憶體保留以供手動重送。程序死亡／ViewModel 清除後不恢復 Session 或事件。

## 安全／隱私

不使用 SharedPreferences、DataStore、資料庫、檔案或 SavedStateHandle 保存密碼、Token、位置或 payload。密碼欄遮蔽，送出／離開畫面立即清空；UI 不顯示 Token 或精確座標。啟用 FLAG_SECURE，避免系統截圖與近期畫面暴露。錯誤只用固定繁體中文訊息，不保存／輸出 exception、response body、headers 或感測原始值。HTTP 回應有限制大小、連線 10 秒／讀取 15 秒／整體 20 秒 timeout。

登出會立刻清除本機 Session；本階段不呼叫後端 logout 撤銷伺服器 Session（已發出的 token 仍依原有效期過期）。取消已送出的 HTTP 無法撤銷伺服器可能已保存的事件；不自動還原／刪除後端資料。

## 驗證

```sh
./gradlew testDebugUnitTest
./gradlew lintDebug
./gradlew assembleDebug
```

所有 HTTP 單元測試用 MockWebServer 的 loopback 臨時服務，感測與計時使用記憶體 fake／虛擬時間，不連接 VoCare、外部服務或資料庫。測試座標在記憶體合成，不使用私人位置或保存測試 payload。Gradle／Android 本機產物與 APK 均不加入 Git；Gradle wrapper、設定、src 與測試必須保留。

實機待驗收：專用測試帳號登入、只允許概略／精確／拒絕權限、關閉定位、Wi-Fi／行動網路切換、充電變化、背景／鎖屏／返回停止、旋轉、大字與 TalkBack、離線手動重試及伺服器確認兩類獨立冪等。真實位置測試須另獲操作者同意並使用隔離測試資料，這次開發不執行。

## 本次實際結果

- `testDebugUnitTest`：21 項通過（20 項遙測／生命週期／HTTP／安全測試，1 項保留模板測試），0 failure、0 error、0 skip。
- `lintDebug`：通過，0 error、23 warnings，為版本更新提示、模板重複 label／未使用資源；依要求不升級工具鏈或移除模板。
- `assembleDebug`：成功；第三方 `libandroidx.graphics.path.so` 無法 strip 而以原樣打包，未造成建置失敗。
- 未執行 instrumentation／模擬器／實機操作、真實帳號登入、實際定位上報或任何後端回歸。
