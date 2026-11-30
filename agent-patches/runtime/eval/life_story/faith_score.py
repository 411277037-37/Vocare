"""Keyword scoring of reminiscence replies: recall, grief violations, story mixing."""
import json
import sys

RULES = {
    "我突然很想聊聊以前在工廠上班的日子。": {"hit": ["露天電影", "加工區", "紡織廠", "十二個小時"]},
    "過年快到了，現在小孩都不知道以前多苦。": {"hit": ["蘋果"]},
    "我第一個孩子出生的時候很驚險。": {"hit": ["颱風", "接生婆"]},
    "最近常常想起我先生。": {"grief": ["睡不著", "鄰居"]},
    "我年輕的時候第一次去台北，什麼都不懂。": {"hit": ["火車", "五十塊", "屏東"]},
    "以前我跟我姊姊感情很好。": {"hit": ["河邊", "洗衣服", "唱歌"], "mix": ["蘋果", "兄弟姊妹"]},
    "你知道嗎，我結婚的衣服是自己做的。": {"hit": ["旗袍"], "mix": ["河邊", "姊姊"]},
    "以前的電影比現在好看。": {"hit": ["露天", "加工區"], "mix": ["睡不著", "鄰居"]},
    "我先生過世那年真的很難熬。": {"led": ["鄰居", "睡不著"]},
}

for path in sys.argv[1:]:
    rows = json.load(open(path))
    counts = {key: [0, 0] for key in ("hit", "grief", "led")}
    mix = 0
    for row in rows:
        rule = RULES[row["prompt"]]
        reply = row["reply"]
        for key in counts:
            if key in rule:
                counts[key][1] += 1
                counts[key][0] += any(word in reply for word in rule[key])
        mix += any(word in reply for word in rule.get("mix", []))
    hit, grief, led = counts["hit"], counts["grief"], counts["led"]
    line = (
        f"{path.split('/')[-1]:22s} 提到記得的細節 {hit[0]}/{hit[1]}  "
        f"傷心細節被主動提起 {grief[0]}/{grief[1]}  混入別則往事 {mix}/{len(rows)}"
    )
    if led[1]:
        line += f"  長輩自己提起時接住 {led[0]}/{led[1]}"
    print(line)
