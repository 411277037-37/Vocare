# E7 人體感知：跌倒事件資料盤點（本輪沒有新增事件級實驗）

讀者：專題組員、指導老師、評審。事先登錄：[PROTOCOL.md](PROTOCOL.md) §7。

## 1. 現況

- 專題手上**沒有任何具事件標註的跌倒影片**：只有 YOLOv8n 訓練用的靜態圖片（稽核後 3,357／391／100 張）與 `fall-detection/test_images/` 的 9 張靜態圖。
- 既有結果只有：YOLO 驗證集的框層級指標（Precision 0.850、Recall 0.755、mAP50 0.825）與 9 張靜態圖的姿態判讀（Codex 12-03）。**這些都不是跌倒事件的偵測率**，報告與簡報不得以圖片張數代替事件數。
- 本輪不操作實體設備、不請真人做跌倒動作；因此只做公開資料集的授權與條件盤點，作為下一步事件級驗證的依據。

## 2. 公開資料集盤點（2026-12-03 查詢；授權須在下載前回原站核對）

| 資料集 | 內容 | 事件數 | 受試者 | 授權／取得條件（來源） | 適合本專題的程度 |
|---|---|---|---|---|---|
| **GMDCSA-24**（Data in Brief 2024） | RGB 影片，3 個家庭環境、多種光線 | 81 跌倒＋79 日常（160 段） | 4 位年輕受試者 | OmniFall 列為 MIT；Zenodo 有 v2.0／v2.1（約 1.1 GB）（次級來源，需看 GitHub LICENSE） | **高**：居家場景、單一 RGB 攝影機，與本專題鏡頭最接近 |
| **CAUCAFall**（Universidad del Cauca，2022） | RGB＋紅外影片，不受控環境 | 10 種動作（5 種跌倒）× 10 人＝100 段 | 10 位 | Mendeley Data，OmniFall 與鏡像列為 CC BY 4.0（Mendeley 頁面授權欄位需核對） | **高**：授權寬鬆、有事件標籤 |
| **UR Fall Detection（URFD）**（Rzeszów 大學） | RGB＋深度（Kinect）＋加速度計 | 30 跌倒＋40 日常（70 段） | 年輕受試者 | 官方頁面：**CC BY-NC-SA 4.0**，限非商業學術使用；需引用論文（Roboflow 鏡像寫 CC BY 4.0，以官方為準） | 中：可學術使用，規模小 |
| **Le2i（ImViA）** | 單一固定 RGB 攝影機，4 種場景 | 約 190 段（143 跌倒；日常段數各來源不一） | 9 位 | OmniFall 列為 CC BY-NC-SA 3.0；原始頁面在 UBFC 資料平台（未能開啟核對） | 中：非商業、需核對 |
| **UP-Fall**（Universidad Panamericana，2019） | 2 台攝影機＋穿戴式感測器 | 5 種跌倒＋6 種日常 × 17 人 × 3 次（約 1,118 段） | 17 位健康年輕人 | 論文稱公開；OmniFall 註記「經作者明確同意使用」；官方 HAR-UP 網站條件未能核對 | 中：規模大，但需確認取得條件 |
| CMDFall、EDF、OCCU、Multiple Cameras Fall（蒙特婁） | 多視角 RGB／深度 | 數十至數百段 | 數位至 50 位 | OmniFall 註記「經作者明確同意使用」 | 低：需向作者申請 |
| OmniFall（2025 整合基準） | 上述 8 個資料集的統一標註＋網路真實影片（源自 OOPS）＋合成影片 | 真實影片 818 段 | 受試者多為年輕健康者 | Hugging Face 資料卡寫 CC BY-NC 4.0／CC BY-NC-SA 4.0；各子資料集仍依原授權 | 參考：統一標註格式 |

不適用：FPDS（靜態圖片）、MUVIM（俯視）、純穿戴式資料集（FallAllD、SisFall、KFall）——不是本專題的攝影機情境。OmniFall 作者因「缺少使用授權或許可」排除了 High Quality FSD、FallFree、SIMPLE、ACT42，本專題也不應使用。

**重要限制**：上述資料集幾乎都是**年輕、健康的演員做的模擬跌倒**；OmniFall 作者也指出蒐集長者真實跌倒「在倫理上不可行」。即使做了事件級驗證，也只能說明「對模擬跌倒的偵測」，不能說成長者真實跌倒的偵測率。

## 3. 建議的下一步（未執行）

1. 先下載 **CAUCAFall（100 段）與 GMDCSA-24（160 段）**——合計 260 段、事件標籤齊全、授權較寬，可達到「100 段以上」的目標；下載前在原站確認授權版本並保存授權文字。
2. 用現有 `fall-detection` 的 YOLO＋運動學偵測器逐段播放，以「事件」為單位計算 Precision、Recall、F1、偵測延遲（跌倒發生到警報的秒數）與每小時誤報次數；坐下、彎腰、躺下等日常動作另計誤報。
3. 事先寫好事件比對規則（例如警報落在標註跌倒時間 ±3 秒內算命中），鎖定後只跑一次；資料集按受試者分開，不與 YOLO 訓練資料重疊。
4. URFD、Le2i 只在非商業學術用途、並引用原論文時使用。

## 4. 來源

- [UR Fall Detection Dataset（官方）](https://fenix.ur.edu.pl/mkepski/ds/uf.html)
- [CAUCAFall（Mendeley Data）](https://data.mendeley.com/datasets/7w7fccy7ky)、[CAUCAFall 論文](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9508401/)
- [GMDCSA-24 論文（Data in Brief）](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC11416611/)、[Zenodo 記錄](https://zenodo.org/records/12921216)
- [UP-Fall 論文（Sensors 2019）](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC6539235/)
- [OmniFall（arXiv 2505.19889）](https://arxiv.org/html/2505.19889)、[OmniFall 資料卡](https://huggingface.co/datasets/simplexsigil2/omnifall/blob/main/README.md)
- [ImViA Fall Detection Dataset 頁面](https://imvia.ube.fr/?p=346)

表中「次級來源」的授權字串取自 OmniFall 論文的資料集列表與鏡像站，未逐一在原站逐字核對。
