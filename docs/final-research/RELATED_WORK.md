# 相關研究與比較

讀者：專題組員、指導老師、評審。以下每一筆都在 2026-12-03 以網路查證過書目資料（作者、年份、出處、DOI 或正式頁面）。專題 repo 內沒有既有的參考文獻清單可沿用；若論文另有清單，請以兩者合併後再核對一次。
**只比較設計上的差異**，不聲稱 VoCare 優於這些研究——它們解決的問題、規模與評估方式都不同，VoCare 也沒有在相同資料上比較過。競品產品的功能沒有查證，所以不列入。

## 1. AI Agent 長期記憶與遺忘

| 文獻 | 核心方法 | 與 VoCare 的關係 | 可合理比較的差異 |
|---|---|---|---|
| Packer, C. et al. (2023). *MemGPT: Towards LLMs as Operating Systems*. arXiv:2310.08560. | 仿作業系統的分層記憶，模型自己用函式在上下文與外部儲存間搬移資料 | 同樣把「當下上下文」與「長期儲存」分開 | MemGPT 由 LLM 自行管理記憶；VoCare 由規則決定保存、分層與期限，LLM 只負責抽取與判斷關聯，使用者可在記憶中心刪除與禁止再存 |
| Park, J. S. et al. (2023). *Generative Agents: Interactive Simulacra of Human Behavior*. UIST '23. https://doi.org/10.1145/3586183.3606763 | 記憶流（memory stream）、以新近度＋重要性＋相關度檢索、反思與規劃 | VoCare 的 CareScore 也組合相關度、重要性、新近度 | Generative Agents 是模擬社會中的代理人；VoCare 的分數用在「是否主動關心長者」，並加上冷卻、每日上限、拒絕與結案等照護規則 |
| Zhong, W. et al. (2024). *MemoryBank: Enhancing Large Language Models with Long-Term Memory*. AAAI-24, 38(17), 19724–19731. https://doi.org/10.1609/aaai.v38i17.29946 | 依 Ebbinghaus 遺忘曲線，隨時間與重要性強化或遺忘記憶；以陪伴聊天機器人 SiliconFriend 示範 | 同樣處理「記憶會過時」與陪伴情境 | MemoryBank 是連續的遺忘曲線；VoCare 是依記憶類型設固定期限（核心不到期、近期症狀 14 天、事件後 7 天、當天狀態到當天結束），過期後完全不取用，且使用者可明確刪除 |

## 2. Contextual Bandit 與 LinUCB

| 文獻 | 核心方法 | 與 VoCare 的關係 | 差異 |
|---|---|---|---|
| Li, L., Chu, W., Langford, J., & Schapire, R. E. (2010). *A Contextual-Bandit Approach to Personalized News Article Recommendation*. WWW '10, 661–670. https://doi.org/10.1145/1772690.1772758 | 提出 LinUCB：每個選項一個線性模型，加上信賴上界的探索項 | VoCare **直接使用**這個演算法（disjoint 版本） | 原文在數千萬筆新聞點擊上評估；VoCare 只有 4 個陪伴策略、回饋稀少且只用明確回饋，並在 LinUCB 外加防護規則；評估只有合成長者模擬 |
| Chu, W., Li, L., Reyzin, L., & Schapire, R. (2011). *Contextual Bandits with Linear Payoff Functions*. AISTATS 2011, PMLR 15:208–214. https://proceedings.mlr.press/v15/chu11a.html | 線性回報情境 bandit 的遺憾上下界 | LinUCB 的理論背景 | VoCare 沒有做理論分析，只做模擬比較 |
| Auer, P., Cesa-Bianchi, N., & Fischer, P. (2002). *Finite-time Analysis of the Multiarmed Bandit Problem*. Machine Learning, 47, 235–256. https://doi.org/10.1023/A:1013689704352 | UCB1 等指標策略、對數遺憾 | VoCare 比較實驗中的 UCB1 基準 | — |

## 3. 健康衛教 RAG

| 文獻 | 核心方法 | 與 VoCare 的關係 | 差異 |
|---|---|---|---|
| Lewis, P. et al. (2020). *Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks*. NeurIPS 2020（Advances in NeurIPS 33）. https://papers.nips.cc/paper/2020/hash/6b493230205f780e1bc26945df7481e5-Abstract.html | 以檢索到的文件作為生成模型的外部知識 | VoCare 衛教問答的基本架構 | VoCare 不訓練模型，只用檢索＋重排序＋提示；另加「沒有證據就不答」與回答檢查 |
| Xiong, G., Jin, Q., Lu, Z., & Zhang, A. (2024). *Benchmarking Retrieval-Augmented Generation for Medicine*. Findings of ACL 2024, 6233–6251. https://doi.org/10.18653/v1/2024.findings-acl.372 | MIRAGE 醫學 RAG 基準（7,663 題）與 MedRAG 工具 | 醫療 RAG 評估的參考 | MIRAGE 是英文醫學考題；VoCare 是 42 篇台灣政府衛教文章、長者口語問題，評估規模小且多為 LLM 評審 |
| Wang, L. et al. (2024). *Multilingual E5 Text Embeddings: A Technical Report*. arXiv:2402.05672. | 多語向量模型（small／base／large） | VoCare 記憶與衛教檢索使用 `multilingual-e5-small` | 第三方模型，VoCare 只使用 |
| Chen, J. et al. (2024). *M3-Embedding: Multi-Linguality, Multi-Functionality, Multi-Granularity Text Embeddings Through Self-Knowledge Distillation*. Findings of ACL 2024, 2318–2335. https://doi.org/10.18653/v1/2024.findings-acl.137 | BGE-M3 多語檢索模型 | VoCare 使用的 `bge-reranker-v2-m3` 以此系列為基礎 | 重排序模型本身沒有獨立論文可引用時，引用 BGE-M3 並註明「重排序器為同系列模型」 |

## 4. 高齡智慧陪伴與照護機器人

| 文獻 | 核心內容 | 與 VoCare 的關係 |
|---|---|---|
| Pu, L., Moyle, W., Jones, C., & Todorovic, M. (2019). *The Effectiveness of Social Robots for Older Adults: A Systematic Review and Meta-Analysis of Randomized Controlled Studies*. The Gerontologist, 59(1), e37–e51. https://doi.org/10.1093/geront/gny046 | 11 個 RCT；社交機器人對躁動、焦慮、生活品質有正向趨勢，但統合分析未達統計顯著 | 說明「陪伴機器人的成效」需要嚴謹的使用者研究；VoCare 尚未做真人研究，因此**不宣稱**改善孤獨或照護成效 |

## 5. 跌倒偵測與人體姿態（供人體感知章節使用）

| 文獻 | 核心內容 | 與 VoCare 的關係 |
|---|---|---|
| Mubashir, M., Shao, L., & Seed, L. (2013). *A survey on fall detection: Principles and approaches*. Neurocomputing, 100, 144–152. https://doi.org/10.1016/j.neucom.2011.09.037 | 跌倒偵測分類：穿戴式、環境感測、視覺 | VoCare 屬於視覺式（攝影機） |
| Bazarevsky, V. et al. (2020). *BlazePose: On-device Real-time Body Pose tracking*. arXiv:2006.10204（CVPR 2020 Workshop）. | 33 個身體關鍵點、行動裝置即時 | VoCare 使用 MediaPipe Pose（BlazePose）取得關鍵點 |
| Redmon, J., Divvala, S., Girshick, R., & Farhadi, A. (2016). *You Only Look Once: Unified, Real-Time Object Detection*. CVPR 2016, 779–788. IEEE Xplore 文件 7780460；https://openaccess.thecvf.com/content_cvpr_2016/html/Redmon_You_Only_Look_CVPR_2016_paper.html | 單階段即時物件偵測 | VoCare 以 YOLO 系列偵測人物（實際版本與權重見人體感知章節） |

> YOLO 原始論文的 DOI 在本次查證中沒有找到確定值，因此改列 IEEE Xplore 文件編號與 CVF 正式頁面。

## 6. VoCare 的定位（設計差異整理）

| 面向 | 常見做法 | VoCare 的做法 | 屬於 |
|---|---|---|---|
| 記憶時效 | 連續遺忘曲線或不處理時效 | 依記憶類型的固定期限、事件「結果未確認」狀態、過期全面排除 | 自行設計（規則） |
| 主動關懷 | 依排程推播或每次都問 | 由長者開口時才評估、CareScore＋冷卻＋上限＋送達確認＋使用者控制 | 自行設計（規則、固定權重） |
| 個人化 | 直接用 bandit 決定 | 防護規則先限縮候選，再用 LinUCB 排序；只學明確回饋 | 既有演算法應用＋自行設計的防護與歸因 |
| 安全 | 由 LLM 判斷或只做關鍵字 | 規則先、模型後、跨輪合併、短期安全狀態與明確退出條件 | 自行設計（工程） |
| 健康問答 | 一般 RAG | 授權審查語料、事先鎖定切換規則、沒有證據就不答 | 既有方法應用＋工程與評估流程 |

## 參考網址

- https://www.doi.org/10.1145/1772690.1772758
- https://arxiv.org/abs/2310.08560v2
- https://research.google/pubs/generative-agents-interactive-simulacra-of-human-behavior/
- https://ojs.aaai.org/index.php/AAAI/article/view/29946
- https://papers.nips.cc/paper/2020/hash/6b493230205f780e1bc26945df7481e5-Abstract.html
- https://aclanthology.org/2024.findings-acl.372
- https://proceedings.mlr.press/v15/chu11a.html
- https://www.doi.org/10.1023/A:1013689704352
- https://arxiv.org/abs/2402.05672
- https://aclanthology.org/2024.findings-acl.137
- https://pubmed.ncbi.nlm.nih.gov/29897445/
- https://researchportal.northumbria.ac.uk/en/publications/a-survey-on-fall-detection-principles-and-approaches/
- https://arxiv.org/abs/2006.10204v1
- https://ieeexplore.ieee.org/document/7780460
