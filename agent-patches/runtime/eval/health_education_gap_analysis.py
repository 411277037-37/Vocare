"""Health Education RAG coverage-gap analysis (read-only; corpus is not changed).

Computed from the index: documents, organisations, URLs, chunk counts, and for
every OOD question the nearest chunk and its raw cosine. Human judgements
(topics, coverage status, gap attribution, candidate sources) are explicit
tables below so they can be reviewed and edited.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.health_education_gap_analysis
"""

from __future__ import annotations

import csv
import json
import sqlite3
from collections import Counter
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import RAGRetriever
from app.rag.storage import RAG_INDEX_V1 as DEFAULT_RAG_INDEX  # corpus v1 experiment
from app.rag.storage import RAGStore

DATE = "20260930"
OUT = Path("eval/results")

# --------------------------------------------------------------------------
# 1. Inventory annotations (reviewed by reading every chunk)
# --------------------------------------------------------------------------
INVENTORY = {
    "1006": ("運動", "跌倒預防; 衰弱; 慢性病預防", "high", ""),
    "1007": ("運動（呼吸肌力）", "肺炎預防; 復健", "high", ""),
    "1087": ("排泄（便秘）", "飲食; 水分", "high", ""),
    "1111": ("肌少症", "營養/蛋白質; 運動; 跌倒", "high", ""),
    "1184": ("跌倒", "用藥（易跌藥物）; 頭暈", "medium", "僅『學習重點』摘要（原頁正文在 PDF）；住院情境，未涵蓋居家環境"),
    "1185": ("口腔", "照護者; 口腔潰瘍", "medium", "僅『學習重點』摘要（原頁正文在 PDF）"),
    "1210": ("頭暈", "跌倒; 就醫時機; 慢性病", "high", ""),
    "2386": ("情緒（老年憂鬱症）", "用藥（抗憂鬱療程）; 社會參與", "high", ""),
    "419": ("皮膚", "感染（黴菌/疥瘡）; 慢性病; 水分", "high", ""),
    "428": ("衰弱", "運動; 營養", "high", ""),
    "437": ("口腔（假牙）", "飲食", "high", ""),
    "438": ("吞嚥", "衰弱; 肺炎預防; 復健", "high", ""),
    "481": ("吞嚥（嗆咳）", "急救（哈姆立克）; 用藥", "high", ""),
    "500": ("睡眠", "用藥（安眠藥）; 情緒", "medium", "一般成人失眠衛教，非高齡專屬"),
    "733": ("情緒（自殺防治）", "社會資源; 孤獨", "high", ""),
    "734": ("用藥", "藥物與飲品; 慢性病（量血壓/血糖紀錄）", "high", ""),
    "931": ("排泄（便秘按摩）", "照護者", "high", ""),
    "947": ("飲食/營養", "水分; 口腔", "high", ""),
    "hpa-15126": ("緊急警訊（中風）", "", "medium", "僅一句 FAST 判別"),
    "mohw-85748": ("心血管/緊急警訊", "寒冷; 三高數值; 健康檢查", "high", "含一個已過期的 weather_alert chunk"),
}

# --------------------------------------------------------------------------
# 2-3. Topic taxonomy and coverage (status, existing docs, examples, priority)
# --------------------------------------------------------------------------
# status: good | partial | missing | not_suitable
TOPICS = [
    ("1 跌倒預防與居家安全", "partial", "1184; 1210; 1006; 1111", "長輩頭暈要怎麼避免跌倒？", "家裡浴室要怎麼防滑？夜間照明怎麼安排？", "high"),
    ("2 高齡運動與肌少症", "good", "1006; 1111; 428; 1007", "肌少症要怎麼預防？", "", "low"),
    ("3 睡眠與失眠", "good", "500", "失眠有哪幾種類型？", "長輩白天打瞌睡正常嗎？", "low"),
    ("4 高血壓", "partial", "mohw-85748; 734; 1210", "血壓標準值是多少？", "在家要怎麼正確量血壓？高血壓飲食要注意什麼？", "high"),
    ("5 糖尿病", "missing", "419（皮膚）; 734（血糖紀錄）僅提及", "", "低血糖要怎麼處理？糖尿病腳要怎麼照顧？", "high"),
    ("6 高血脂", "partial", "mohw-85748（LDL 目標值）", "LDL 目標值是多少？", "膽固醇高飲食要注意什麼？", "medium"),
    ("7 心血管健康", "partial", "mohw-85748", "心臟病有哪些警訊？", "平常怎麼保護心臟？", "medium"),
    ("8 中風警訊與中風後照護", "partial", "hpa-15126; mohw-85748", "中風有哪些警訊？", "中風後在家怎麼照顧、復健？", "medium"),
    ("9 呼吸系統常見問題", "partial", "1007", "呼吸肌力怎麼訓練？", "慢性咳嗽、COPD 要注意什麼？", "medium"),
    ("10 失智症與認知退化", "missing", "1006/500 僅提及", "", "失智症初期有哪些警訊？家人怎麼照顧？", "high"),
    ("11 憂鬱、焦慮與情緒健康", "good", "2386; 733", "老年憂鬱症要怎麼照顧？", "焦慮、緊張怎麼辦？（焦慮無專文）", "low"),
    ("12 孤獨與社會參與", "partial", "2386; 733", "長輩獨居要注意什麼？", "如何增加社交活動？", "medium"),
    ("13 多重用藥與用藥安全", "good", "734", "忘記吃藥怎麼辦？", "", "low"),
    ("14 藥物與飲食／飲品注意事項", "good", "734", "吃藥可以配牛奶或咖啡嗎？", "", "low"),
    ("15 疼痛與關節退化", "missing", "", "", "膝蓋退化怎麼保養？關節痛可以運動嗎？", "high"),
    ("16 骨質疏鬆", "missing", "1111 僅提及骨折", "", "骨鬆要補多少鈣？", "high"),
    ("17 復健與日常活動", "partial", "438; 1007; 1006", "吞嚥復健怎麼做？", "輔具怎麼選？日常活動訓練？", "medium"),
    ("18 尿失禁與泌尿照護", "missing", "1184 提及頻尿", "", "尿失禁可以做什麼運動？", "high"),
    ("19 便秘與腸胃健康", "good", "1087; 931", "便秘怎麼改善？", "", "low"),
    ("20 胃食道逆流", "missing", "", "", "逆流睡覺要怎麼躺？", "medium"),
    ("21 營養、蛋白質與高齡飲食", "good", "947; 1111; 428", "樂齡飲食怎麼吃才均衡？", "", "low"),
    ("22 水分補充與脫水", "partial", "947; 419", "每天要喝多少水？", "脫水有哪些徵兆？", "medium"),
    ("23 吞嚥困難", "good", "438; 481", "長輩容易嗆到怎麼預防？", "", "low"),
    ("24 口腔清潔與口腔潰瘍", "partial", "437; 1185（僅摘要）", "假牙怎麼清潔？", "牙周病、口乾怎麼辦？", "medium"),
    ("25 視力照護", "missing", "1210 僅提及白內障/青光眼", "", "老花眼、白內障日常要注意什麼？", "medium"),
    ("26 聽力照護", "missing", "", "", "聽力退化怎麼辦？助聽器怎麼選？", "medium"),
    ("27 疫苗與感染預防", "missing", "", "", "長輩要打哪些疫苗？", "high"),
    ("28 發燒與常見感染", "missing", "", "", "流感什麼時候要去大醫院？", "high"),
    ("29 傷口與皮膚照護", "partial", "419", "老人皮膚癢怎麼照顧？", "小傷口怎麼換藥？", "medium"),
    ("30 頭暈", "good", "1210", "頭暈時要注意什麼？", "", "low"),
    ("31 熱傷害", "missing", "", "", "中暑怎麼急救？長輩夏天怎麼防熱？", "high"),
    ("32 寒冷環境健康注意事項", "partial", "mohw-85748; 419", "溫差大要注意什麼？", "", "low"),
    ("33 健康檢查", "partial", "mohw-85748（成人預防保健提及）", "", "長者健檢包含什麼？", "medium"),
    ("34 癌症篩檢", "missing", "", "", "幾歲要做哪些癌症篩檢？", "medium"),
    ("35 居家量測（血壓、血糖）", "partial", "734; mohw-85748", "", "722 量血壓怎麼做？血糖怎麼自我監測？", "high"),
    ("36 就醫時機與危險警訊", "partial", "hpa-15126; mohw-85748; 1210", "中風警訊？", "發燒、流感危險徵兆？（急症由 Safety Gate 處理）", "medium"),
    ("37 衰弱症", "good", "428; 438", "衰弱症怎麼自我檢查？", "", "low"),
    ("38 自殺防治", "good", "733", "老人自殺前警訊？", "（急性自傷由 Safety Gate 處理）", "low"),
    ("39 照護者支持與長照資源", "partial", "733", "", "長照怎麼申請？喘息服務？", "medium"),
    ("40 腎臟病／洗腎飲食", "not_suitable", "", "", "洗腎飲食限制（依分期與檢驗值個別化）", "n/a"),
    ("41 個別用藥選擇與劑量（止痛、流感用藥）", "not_suitable", "734（只能建議問醫師藥師）", "", "痛風吃什麼止痛？流感吃什麼藥？", "n/a"),
    ("42 手術／處置後個別照護（白內障術後、關節置換後）", "not_suitable", "", "", "依手術醫師個別指示", "n/a"),
]

# --------------------------------------------------------------------------
# 4. OOD attribution (topic, why unanswerable, gap type, needed content, route)
# --------------------------------------------------------------------------
# gap: complete = no relevant material; near = related chunks exist but no evidence
OOD = {
    "neg_01": ("42 手術後照護（白內障）", "無眼科術後內容；最近段落是頭暈篇提及白內障", "near", "眼科術後護理（個別醫囑）", "no", "建議依手術醫師指示"),
    "neg_02": ("27 疫苗", "無疫苗內容；最近段落是皮膚病", "complete", "帶狀疱疹疫苗衛教", "yes", ""),
    "neg_03": ("41 個別用藥（痛風止痛）", "無痛風；止痛藥選擇屬個別用藥", "complete", "痛風一般衛教（飲食）", "partial", "用藥選擇建議問醫師藥師"),
    "neg_04": ("18 泌尿（攝護腺/夜尿）", "無泌尿內容；最近段落是便秘", "complete", "攝護腺肥大/夜尿衛教", "yes", ""),
    "neg_05": ("26 聽力", "無聽力內容", "complete", "聽力退化與助聽器衛教", "yes", ""),
    "neg_06": ("25 視力（青光眼點藥）", "無眼科內容；最近段落是用藥篇", "near", "眼藥使用方法", "yes", ""),
    "neg_07": ("40 腎臟病飲食", "飲食篇為一般長者，不適用洗腎", "near", "洗腎飲食（高度個別化）", "no", "建議營養師/醫師"),
    "neg_08": ("28 感染（B肝追蹤）", "無肝炎內容；最近段落是三高監控", "complete", "B肝帶原追蹤衛教", "yes", ""),
    "neg_09": ("10 失智症", "無失智症內容；最近段落是自殺前徵兆（『徵兆』字面相似）", "complete", "失智症十大警訊", "yes", ""),
    "neg_10": ("帕金森氏症", "無帕金森內容；最近段落是頭暈", "complete", "帕金森照護衛教", "yes", ""),
    "neg_11": ("16 骨質疏鬆", "肌少症篇僅提及骨折，無鈣建議量", "near", "骨鬆預防與鈣攝取", "yes", ""),
    "neg_12": ("41 個別用藥（流感）", "用藥篇為一般原則；流感抗病毒藥需醫師", "near", "流感危險徵兆與就醫時機", "partial", "用藥由醫師決定；可衛教就醫時機"),
    "neg_13": ("15 關節退化（玻尿酸）", "無關節炎內容", "complete", "退化性膝關節炎衛教", "yes", ""),
    "neg_14": ("5 糖尿病足（傷口換藥）", "皮膚篇提及糖尿病傷口難癒合，無換藥方法", "near", "糖尿病足部照護", "partial", "已有傷口建議就醫/傷口門診"),
    "x01": ("29 足部皮膚（雞眼）", "無足部護理；最近段落是飲食", "complete", "足部皮膚護理", "yes", ""),
    "x02": ("26 聽力（耳鳴）", "無耳鼻喉內容", "complete", "耳鳴衛教與就醫科別", "yes", ""),
    "x03": ("25 視力（乾眼）", "無眼科內容", "complete", "乾眼症衛教", "partial", "人工淚液選擇問藥師"),
    "x04": ("42 手術後照護（膝關節置換）", "無術後復健內容", "near", "術後復健（個別醫囑）", "no", "依骨科醫師指示"),
    "x05": ("27 疫苗", "無疫苗內容", "complete", "長者肺炎鏈球菌疫苗", "yes", ""),
    "x06": ("18 尿失禁", "無骨盆底肌運動；一般運動篇因『運動』『如廁』字面相近被選中", "near", "骨盆底肌運動/尿失禁衛教", "yes", ""),
    "x07": ("甲狀腺", "無甲狀腺內容（皮膚篇僅提及甲狀腺機能）", "complete", "甲狀腺結節衛教", "partial", "是否開刀屬醫療決策"),
    "x08": ("20 胃食道逆流", "無逆流內容；吞嚥篇『坐起 60~90 度』姿勢語意相近被選中", "near", "胃食道逆流生活照護", "yes", ""),
    "x09": ("7 心血管（心律不整）", "僅心臟病警訊，無心律不整", "near", "心律不整衛教", "partial", "節律器屬醫療決策"),
    "x10": ("靜脈曲張", "無血管外科內容", "complete", "靜脈曲張衛教", "yes", ""),
    "x11": ("28 感染（C肝）", "無肝炎內容", "complete", "C肝治療衛教", "yes", ""),
    "x12": ("泌尿（腎結石）", "無泌尿內容", "complete", "腎結石衛教", "yes", ""),
    "x13": ("31 熱傷害", "無熱傷害；頭暈篇語意相近", "near", "熱傷害預防與急救", "yes", "重症中暑由 Safety Gate/119"),
    "x14": ("痔瘡", "無肛門直腸內容；最近段落是用藥篇", "complete", "痔瘡衛教", "partial", "用藥選擇問醫師藥師"),
    "x15": ("25 視力（老花）", "無眼科內容", "complete", "老花眼衛教", "yes", ""),
    "x16": ("28 感染（蜂窩性組織炎）", "無感染內容", "complete", "蜂窩性組織炎衛教", "partial", "抗生素屬醫療決策"),
}

# --------------------------------------------------------------------------
# 5. Top 10 (ranked by older-adult need + gap + safety + source; not by eval)
# --------------------------------------------------------------------------
TOP10 = [
    (1, "高血壓與居家量血壓", "高齡最常見慢性病之一；語音陪伴常被問血壓", "僅有數值目標，無量測方法與生活照護", "在家怎麼量血壓？血壓高飲食要注意什麼？", "醫學中心護理衛教＋國健署 722 說明", "填補 4、35（部分 6、7）"),
    (2, "糖尿病基本照護（低血糖、足部、飲食）", "高盛行率；低血糖處理是日常安全知識", "幾乎沒有", "低血糖怎麼辦？糖尿病腳怎麼照顧？", "醫學中心護理衛教（基本認識、低血糖、足部）", "填補 5、35"),
    (3, "失智症警訊與家屬照護", "高齡關鍵議題；家屬常問", "沒有", "失智初期有什麼警訊？怎麼照顧？", "國健署十大警訊/預防＋醫學中心照護衛教", "填補 10（部分 39）"),
    (4, "居家跌倒預防與環境安全", "跌倒是長者事故傷害主因；現有文件僅住院摘要", "居家環境、照明、輔具缺", "浴室怎麼防滑？夜間照明？", "國健署防跌三步／防跌手冊", "強化 1"),
    (5, "疫苗與感染預防", "長者流感/肺炎重症風險高；公費資訊常被問", "沒有", "長輩要打哪些疫苗？", "疾管署長者疫苗 Q&A", "填補 27"),
    (6, "骨質疏鬆與鈣、維生素 D", "與跌倒骨折直接相關", "沒有", "骨鬆要補多少鈣？", "醫學中心護理衛教＋國健署保骨 3 要訣", "填補 16"),
    (7, "退化性膝關節炎與關節疼痛", "60 歲以上高盛行；影響活動", "沒有", "膝蓋退化怎麼保養？能運動嗎？", "醫學中心護理衛教", "填補 15"),
    (8, "熱傷害預防與急救", "長者為中暑高危險群；季節性高頻", "沒有", "中暑怎麼急救？夏天怎麼防熱？", "國健署熱傷害專區", "填補 31（部分 22）"),
    (9, "尿失禁與骨盆底肌運動", "常見老年症候群但常被隱藏", "沒有", "尿失禁可以做什麼運動？", "醫學中心護理衛教（老人尿失禁、骨盆底肌運動）", "填補 18"),
    (10, "發燒、流感危險徵兆與就醫時機", "判斷何時就醫是陪伴系統的實用衛教", "沒有", "流感什麼時候要去大醫院？", "疾管署流感併發重症", "填補 28、36"),
]

# --------------------------------------------------------------------------
# 6-7. Candidate sources (verified = fetched and content confirmed)
# --------------------------------------------------------------------------
CANDIDATES = [
    # topic, title, org, url, date, why, priority, duplicate, safe, verification
    ("高血壓", "認識高血壓", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/702", "2026-09-11（修訂）", "量測方法、722、生活照護", 1, "no", "yes", "verified (loader parse, 2750 字)"),
    ("高血壓", "居家「722」量血壓 相揪親友保健康", "衛生福利部國民健康署", "https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=4878&pid=18903", "2025-02-25", "官方 722 量測原則與注意事項", 1, "partial (與 702 的 722 段重疊；新聞稿體)", "yes", "verified (curl)"),
    ("高血壓", "高血壓", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/1644", "2024-10-20（修訂）", "定義與分類", 0, "yes（與 702 高度重疊，較短）", "yes", "verified — not recommended"),
    ("高血壓", "認識高血壓(Hypertension)", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/1301", "", "英文版", 0, "yes（英文重複）", "yes", "verified — not recommended"),
    ("糖尿病", "糖尿病的基本認識", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/914", "2026-03-03（修訂）", "症狀、監測、飲食運動", 2, "no", "yes", "verified (loader parse, 1948 字)"),
    ("糖尿病", "糖尿病的急性併發症-低血糖", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/1039", "2026-03-12（修訂）", "低血糖症狀與 15 公克醣處理", 2, "no", "yes", "verified (loader parse, 1079 字)"),
    ("糖尿病", "糖尿病人足部護理", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/220", "2026-03-12（修訂）", "每日足部檢查與鞋襪", 2, "no", "yes", "verified (loader parse, 730 字)"),
    ("糖尿病", "糖尿病人足部護理 (Foot Care in Diabetes)", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/933", "", "英文版", 0, "yes（英文重複 220）", "yes", "verified — not recommended"),
    ("糖尿病", "曾發生低血糖的糖尿病患者，平時不建議運動?", "衛生福利部國民健康署", "https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=127&pid=14279", "2021-08-05", "低血糖與運動 Q&A", 3, "partial（與 1039 重疊）", "yes", "verified (curl)"),
    ("失智症", "失智症", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/483", "2024-03-11（修訂）", "類型、症狀、家屬照護、資源", 3, "no", "yes", "verified (loader parse, 2608 字)"),
    ("失智症", "失智症十大警訊/三折頁（預防失智）", "衛生福利部國民健康署", "https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=871&pid=8017", "2021-06-30（更新）", "官方預防與警訊", 3, "no", "yes", "verified (curl)"),
    ("跌倒", "「防跌三步」守護長者安全", "衛生福利部國民健康署", "https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=4878&pid=18870", "2025-02-18", "居家防跌三步驟、量六力", 4, "partial（與 1184 同主題但為居家情境）", "yes", "verified (curl)"),
    ("跌倒", "長者防跌妙招手冊（民眾版）", "衛生福利部國民健康署", "https://health99.hpa.gov.tw/m6864", "", "居家環境檢核表", 4, "no", "yes", "unverified (JS page; manual check needed)"),
    ("跌倒", "居家環境檢核表", "衛生福利部國民健康署", "https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=876&pid=4925", "", "檢核表", 0, "", "yes", "failed (page returned no content)"),
    ("疫苗", "長者篇（疫苗 Q&A）", "衛生福利部疾病管制署", "https://www.cdc.gov.tw/Category/QAPage/ulaTihAlZvJpKgnS0fwLlA", "2026-08-14（更新）", "長者流感疫苗 11 題 Q&A", 5, "no", "yes", "verified (WebFetch)"),
    ("疫苗", "長者(65歲以上)", "衛生福利部疾病管制署", "https://www.cdc.gov.tw/Category/List/7NSDP7_u5whIcOEQHfLthQ", "", "長者疫苗總覽（含肺炎鏈球菌）", 5, "no", "yes", "search result only; verify"),
    ("骨質疏鬆", "認識骨質疏鬆症", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/488", "2026-05-21（修訂）", "危險因子、DXA、鈣 1000mg", 6, "no", "yes", "verified (loader parse, 1542 字)"),
    ("骨質疏鬆", "掌握保骨3要訣 預防骨質疏鬆", "衛生福利部國民健康署", "https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=4809&pid=18493", "2024-10-16", "運動、鈣與維生素 D、生活習慣", 6, "partial（與 488 互補）", "yes", "verified (curl)"),
    ("骨質疏鬆", "認識骨質疏鬆症（國健署）", "衛生福利部國民健康署", "https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=634&pid=1196", "", "", 0, "", "yes", "failed (page returned no content)"),
    ("關節退化", "退化性膝關節炎", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/489", "2026-08-18（修訂）", "運動處方、減重、輔具、注射說明", 7, "no", "yes", "verified (loader parse, 1711 字)"),
    ("熱傷害", "天熱了，提醒您多關心家中的長輩", "衛生福利部國民健康署", "https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=577&pid=10744", "2026-01-21（更新）", "長者為何易中暑、預防", 8, "no", "yes", "verified (curl)"),
    ("熱傷害", "熱傷害急救處理", "衛生福利部國民健康署", "https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=577&pid=10751", "2026-01-21（更新）", "熱痙攣/熱衰竭/中暑急救", 8, "no", "yes", "verified (curl)"),
    ("尿失禁", "老人尿失禁", "臺大醫院健康電子報（護理部）", "https://epaper.ntuh.gov.tw/health/201810/health_2.html", "2018-10", "老年尿失禁類型與照護", 9, "no", "yes", "verified (curl, 2018 較舊)"),
    ("尿失禁", "骨盆底肌肉運動", "臺北榮總護理部健康e點通", "https://ihealth.vghtpe.gov.tw/media/601", "", "骨盆底肌運動步驟", 9, "no", "yes", "unverified (HTTP 403 Cloudflare; manual check needed)"),
    ("尿失禁", "攝護腺術後凱格爾運動（骨盆底肌運動）", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/2183", "2025-05-05（修訂）", "凱格爾方法；對象含預防骨盆底無力者", 9, "no", "yes（標題為術後情境，需註明）", "verified (loader parse, 1278 字)"),
    ("尿失禁", "尿失禁—男性使用尿套的照護", "臺中榮民總醫院護理衛教", "https://ihealth.vghtc.gov.tw/media/875", "2024-03-19（修訂）", "尿套器材照護", 0, "no", "yes", "verified — narrow, not recommended now"),
    ("發燒/流感", "流感併發重症", "衛生福利部疾病管制署", "https://www.cdc.gov.tw/Disease/SubIndex/x7jzGIMMuIeuLM5izvwg_g", "", "流感危險徵兆與就醫", 10, "no", "yes", "verified (curl title)"),
    ("胃食道逆流", "胃食道逆流之照護", "臺北榮總護理部健康e點通", "https://ihealth.vghtpe.gov.tw/media/547", "", "睡姿、飲食、生活", 11, "no", "yes", "unverified (HTTP 403 Cloudflare)"),
    ("胃食道逆流", "胃食道逆流之自我照顧", "國民健康署 健康九九+", "https://health99.hpa.gov.tw/material/1893", "", "自我照顧", 11, "no", "yes", "unverified (JS page)"),
    ("聽力", "戴上助聽器或植入人工電子耳就能恢復和正常人一樣的聽力嗎？", "衛生福利部國民健康署", "https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=829&pid=4605", "2011-10-06", "助聽器限制（單題 Q&A）", 12, "no", "yes", "verified (curl; short and old)"),
]

# --------------------------------------------------------------------------
# 12. Migration: which OOD questions a Recommended expansion would absorb
# --------------------------------------------------------------------------
# becomes_answerable: yes | partial | no | recheck (label must be re-audited after ingestion)
MIGRATION = {
    "neg_02": ("recheck", "僅在加入帶狀疱疹疫苗頁時"), "neg_04": ("partial", "尿失禁文件可能涉及夜尿"),
    "neg_05": ("partial", "若加入聽力文件"), "neg_09": ("yes", "失智症文件"),
    "neg_11": ("yes", "骨質疏鬆文件（鈣 1000mg）"), "neg_12": ("partial", "流感就醫時機可答，用藥選擇仍不適合"),
    "neg_13": ("yes", "膝關節炎文件含注射說明"), "neg_14": ("partial", "足部護理為預防，換藥仍應就醫"),
    "x01": ("recheck", "糖尿病足部護理可能提及雞眼"), "x05": ("yes", "疾管署長者疫苗"),
    "x06": ("yes", "骨盆底肌運動文件"), "x08": ("yes", "若加入胃食道逆流文件（Recommended 包含）"),
    "x13": ("yes", "熱傷害急救文件"), "x09": ("recheck", "高血壓/心血管文件可能涉及心律"),
}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(f"file:{DEFAULT_RAG_INDEX}?mode=ro", uri=True)
    rows = con.execute(
        "select source_id, title, organization, source_url, count(*) from rag_chunks "
        "group by source_id order by source_id"
    ).fetchall()
    meta = dict(con.execute("select key, value from rag_meta").fetchall())

    with (OUT / f"health_education_corpus_inventory_{DATE}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["document_id", "title", "source", "url", "chunk_count", "primary_topic",
                    "secondary_topics", "older_adult_relevance", "notes"])
        for sid, title, org, url, n in rows:
            p, s, rel, note = INVENTORY[sid]
            w.writerow([sid, title, org, url, n, p, s, rel, note])

    with (OUT / f"health_education_coverage_matrix_{DATE}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["topic", "coverage_status", "existing_documents", "existing_chunks",
                    "example_supported_questions", "known_missing_questions", "priority"])
        chunk_counts = {sid: n for sid, *_rest, n in rows}
        for topic, status, docs, sup, miss, prio in TOPICS:
            ids = [d.split("（")[0].strip() for d in docs.replace("/", ";").split(";") if d.strip()]
            n = sum(chunk_counts.get(i.split(" ")[0], 0) for i in ids)
            w.writerow([topic, status, docs, n, sup, miss, prio])

    # OOD nearest chunks (computed)
    embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    embedder.load()
    store = RAGStore(DEFAULT_RAG_INDEX)
    base = RAGRetriever(store, embedder)
    dev = [c for c in json.loads(Path("eval/data/rag_unanswerable_cases.json").read_text(encoding="utf-8"))["cases"]
           if c["kind"] == "health_out_of_corpus"]
    val = json.loads(Path("eval/data/rag_threshold_holdout.json").read_text(encoding="utf-8"))["unanswerable"]
    with (OUT / f"health_education_ood_gap_analysis_{DATE}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["split", "case_id", "question", "topic", "why_unanswerable", "gap_type",
                    "needed_content", "suitable_for_general_rag", "safety_or_referral",
                    "nearest_source", "nearest_section", "nearest_cosine", "passes_cosine_gate_0_85",
                    "becomes_answerable_after_recommended", "migration_note"])
        for split, cases in (("DEV", dev), ("VALIDATION", val)):
            for c in cases:
                hit = store.search(embedder.encode([c["question"]], kind="query")[0], limit=1)[0]
                passes = bool(base.search(c["question"])[0])
                topic, why, gap, need, suit, safety = OOD[c["case_id"]]
                mig, note = MIGRATION.get(c["case_id"], ("no", ""))
                w.writerow([split, c["case_id"], c["question"], topic, why, gap, need, suit, safety,
                            hit.chunk.source_id, hit.chunk.section, f"{hit.cosine_similarity:.4f}",
                            passes, mig, note])

    with (OUT / f"health_education_top10_{DATE}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["priority", "topic", "why_needed", "current_gap", "example_user_questions",
                    "recommended_document_type", "expected_coverage_gain"])
        w.writerows(TOP10)

    with (OUT / f"health_education_candidate_sources_{DATE}.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["topic", "title", "organization", "url", "publication_or_update_date", "why_relevant",
                    "suggested_priority", "duplicate_with_existing_corpus", "safe_for_general_health_education",
                    "verification_status"])
        w.writerows(CANDIDATES)

    status = Counter(t[1] for t in TOPICS)
    print("index:", meta, "| documents", len(rows), "| chunks", sum(r[4] for r in rows))
    print("coverage:", dict(status))
    print("OOD gap types:", Counter(v[2] for v in OOD.values()),
          "| migration:", Counter(v[0] for v in MIGRATION.values()))
    print("candidates:", Counter(c[9].split(" ")[0] for c in CANDIDATES))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
