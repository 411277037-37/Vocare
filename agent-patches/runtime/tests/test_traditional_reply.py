"""Replies stay in Traditional Chinese without rewriting correct Traditional text (2026-12-01)."""
from app.agent.traditional import to_traditional


def test_simplified_slips_are_fixed_and_traditional_text_is_left_alone():
    assert to_traditional("好的，了解。有什么想聊的别的事吗？") == "好的，了解。有什麼想聊的別的事嗎？"
    assert to_traditional("这样说也没问题，我们下次再聊吧。") == "這樣說也沒問題，我們下次再聊吧。"
    for text in ("台北今天天氣不錯，走了三公里。", "我們一起聊聊你的里長和后院的花吧。", "你只要多休息，才會好得快。",
                 "你好呀！你前幾天說晚上睡不好，這兩天有睡得比較好嗎？", "已經幫你設定提醒：明天早上 8:00，吃藥。"):
        assert to_traditional(text) == text, text
