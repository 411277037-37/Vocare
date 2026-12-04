# 授權實拍 OCR 驗收（小規模）

這裡的工具只用經授權的實拍照片評估 VoCare 文件辨識：藥名、劑量等欄位、漏列，以及個資遮蔽。合成圖片不能代替實拍準確率；`evaluate.py` 只接受標記為 `real_photo`、已授權並封存的樣本，分數只描述這批照片。

## 範圍

| 文件類型 | 建議張數 | 重點 |
|---|---|---|
| 藥袋 `medication_bag` | 至少 10 | 藥名、規格、每次劑量、頻率；病人姓名、身分證、電話是否遮蔽 |
| 藥單 `medication_list` | 至少 10 | 多列藥物是否漏列或錯列；同名不同規格 |
| 處方箋 `prescription` | 至少 10 | 藥名、劑量、總量；開立日期、處方類型、可領藥次數；姓名、身分證、病歷號、醫師是否遮蔽 |
| 非目標 `non_target` | 至少 5 | 收據等不應被當成用藥文件 |

拍攝條件（`conditions`）至少涵蓋清晰、斜拍、反光、低解析度。同一張文件的多次拍攝放在同一個 `document_group`，避免同源照片灌高分數。

## 授權與資料保護

- 每張照片都要有授權紀錄（`authorization_ref`），用途限本機 OCR 驗收（`local_ocr_acceptance`）。
- 照片、標註、OCR 結果與分數都放在 Git 工作區外，例如 `~/vocare-ocr-acceptance/`；工具會拒絕工作區內的路徑，輸出檔權限為 600。
- `deidentified: true` 表示照片上沒有未經同意的第三方真實個資：可用本人同意的文件，或把姓名、證號等用貼紙換成替代文字後再拍。
- `personal_data` 列出照片上印的每一項個資文字與類別（`name`、`id_number`、`phone`、`address`、`chart_number`、`birth_date`、`prescriber`、`other`），用來量測遮蔽；這些文字只存在資料集目錄。
- `run` 會把 OCR 結果套用正式環境的遮蔽規則（`app.ocr_privacy`）後才寫檔，未遮蔽文字只在記憶體中比對，輸出只有計數與類別。
- 驗收結束後依授權條件刪除照片與標註；不要提交、上傳或分享。

## 步驟

以下指令在 `vocare-medication-ocr-audit:local`（含 PaddleOCR 的映像）內執行，模型以唯讀掛載。`D` 為資料集目錄。

```bash
R=/Users/xx30/Downloads/Vocare-latest-20261203.BYcTHH
D=~/vocare-ocr-acceptance
run() { docker run --rm -v "$R":/repo:ro -v "$D":/data -w /repo -e PYTHONDONTWRITEBYTECODE=1 \
  --entrypoint /opt/vocare-ocr/venv/bin/python vocare-medication-ocr-audit:local \
  backend/experiments/medication_ocr/real_acceptance/evaluate.py "$@"; }

run freeze --output /data/lock.json                  # 1. 凍結模型、程式與套件版本
run inventory --output /data/excluded.json           # 2. 已用過的圖片雜湊，避免重複使用
run template --kind medication_bag --output /data/template-bag.json   # 3. 取得標註樣板
# 4. 兩位標註者各自依照片填寫 manifest.json（rows、pickup、personal_data），核對一致後 truth_reviewed=true
run seal --manifest /data/manifest.json --excluded /data/excluded.json --lock /data/lock.json --output /data/seal.json
run run  --manifest /data/manifest.json --excluded /data/excluded.json --lock /data/lock.json --seal /data/seal.json --output /data/runs.json
run map-template --manifest /data/manifest.json --excluded /data/excluded.json --lock /data/lock.json --seal /data/seal.json --runs /data/runs.json --output /data/mapping-template.json
# 5. 人工把每個 OCR 列對到標準列 ID（多出的列填 null），存成 mapping.json
run score --manifest /data/manifest.json --excluded /data/excluded.json --lock /data/lock.json --seal /data/seal.json --runs /data/runs.json --mapping /data/mapping.json --output /data/score.json
```

## 指標

- **文件分類：** `classification_accuracy`、混淆矩陣、`non_target_routed_as_medical`。
- **欄位：** 每類文件每個欄位的 `field_accuracy`（已輸出且正確／已輸出）、`coverage`（已輸出／應有）、`wrong_fill_rate`、`cross_row_rate`（填成別列的值）。
- **漏列：** `missing_rows`、`missing_row_rate`（標準列未對到任何 OCR 列）；多出的列 `extra_rows`。
- **個資遮蔽：** `personal_read_by_ocr`（OCR 讀到的個資項）、`personal_leaked` 與 `personal_leak_rate`（遮蔽後仍可見）、`leaked/<類別>`；`drug_names_masked`（OCR 讀到的藥名被遮蔽，且不在任何欄位候選中，即誤遮）。
- **人工拒判：** `human_reject_rate`。

通過門檻須由團隊在看到結果前先訂定，例如個資外洩為 0、藥名誤遮為 0；藥名與劑量的準確率門檻依臨床風險決定。樣本少時分數的不確定性很大，回報時請同時列出張數。

## 程式檢查

`test_evaluate.py` 只檢查評分程式本身（不代表準確率）：

```bash
docker run --rm -v "$R":/repo:ro -w /repo/backend/experiments/medication_ocr/real_acceptance \
  --entrypoint /opt/vocare-ocr/venv/bin/python vocare-medication-ocr-audit:local -m unittest test_evaluate
```
