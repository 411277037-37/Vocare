"""Fresh probe sentences that do not appear in any prompt example."""
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
import probe

PROBES = [
    ("C01", "keep", "我以前在銀行當出納。"),
    ("C02", "keep", "我是在宜蘭長大的。"),
    ("C03", "keep", "我年輕時當過護士。"),
    ("C04", "keep", "我以前很愛打麻將。"),
    ("C05", "keep", "我以前每天早上都去市場買菜。"),
    ("C06", "keep", "我前天去診所拿藥了。"),
    ("C07", "keep", "上禮拜我兒子帶我去吃飯。"),
    ("C08", "keep", "我三年前膝蓋開過刀，現在還是會痛。"),
    ("C09", "keep", "我有高血壓，吃藥吃了十幾年。"),
    ("C10", "keep", "我兒子在台中當工程師。"),
    ("D01", "story", "我二十歲那年從屏東坐了一整天的火車到台北找工作，下車的時候口袋只剩五十塊。"),
    ("D02", "story", "我小時候家裡窮，過年才吃得到一顆蘋果，我們五個兄弟姊妹分著吃。"),
    ("D03", "story", "民國六十幾年我在加工區上班，下班大家會一起去看露天電影。"),
    ("D04", "story", "我第一個孩子出生那天颱風，接生婆是冒著雨走路來的。"),
    ("D05", "story", "我年輕時當兵在金門，晚上站哨都可以聽到對岸的廣播。"),
    ("D06", "story", "我四十歲那年開刀拿掉膽囊，住院的時候我太太天天煮魚湯給我喝。"),
]
probe.PROBES = PROBES
sys.argv = [sys.argv[0], sys.argv[1]]
probe.main()
