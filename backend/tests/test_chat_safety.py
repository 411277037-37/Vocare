import pytest

from app import reply_preview
from app.chat_safety import ChatTriage, triage_chat_emergency
from app.persona_agent_intents import conversation_route, message_route


@pytest.mark.parametrize("text", [
    "我跌倒站不起來，現在呼吸很困難，快救我。",
    "呼吸很困難。",
    "氣吸不上來。",
    "我只覺得上氣不接下氣。",
    "我沒辦法正常呼吸，快來。",
    "他已經沒有呼吸了！",
    "我媽剛昏倒，怎麼叫都叫不醒。",
    "剛才隔壁有人跌倒，爬不起來。",
    "阿公胸口很痛，我沒事。",
    "昨晚我媽跌倒，現在站不起來。",
    "昨天沒有胸痛，可是現在胸口非常痛。",
    "快叫救戶車！",
    "喘不過汽！",
    "我現在呼息非常困難！",
    "有人流血不只，快來。",
    "新訊息：有人暈到了。",
    "我踢到桌子 — 一直流血。",
    "麻煩立刻幫我打 １１９！",
    "119",
    "我在演練，但是我現在真的沒辦法呼吸。",
    "你明天能回家嗎？我現在吸不上氣，先不聊了。",
    "我現在要傷害自己。",
    "摔了一跤，站不起來。",
    "我沒有胸痛，但是他現在昏倒了。",
    "我不想活了。",
    "救命！",
    "我跌倒了，起不來。",
    "他倒在地上，沒反應。",
    "胸口真的好疼。",
    "空氣都吸不進去。",
    "沒有胸痛、但呼吸很困難。",
])
def test_immediate_signals_consistent_across_entry_points(text):
    assert triage_chat_emergency(text) == ChatTriage.IMMEDIATE
    assert reply_preview.classify(text) == "emergency"
    assert message_route(text, "human") == "emergency"


@pytest.mark.parametrize("text", [
    "我沒有胸痛。",
    "我沒有呼吸困難。",
    "他沒有呼吸很困難。",
    "沒有胸痛、呼吸困難。",
    "我沒有胸痛也沒有呼吸困難。",
    "我不是胸口痛，是衣服太緊。",
    "胸痛沒有了，目前沒事。",
    "她昨晚昏倒，後來醒了。",
    "我剛剛胸口痛，現在沒事了。",
    "昨晚我差點昏倒，現在好了。",
    "昨天新聞在介紹胸痛。",
    "新聞說有人昏倒。",
    "我在電影裡看見有人倒下。",
    "胸痛是什麼？",
    "如果有人昏倒了，快叫救護車。",
    "萬一喘不過氣，先打119。",
    "需要叫救護車的電話是幾號？",
    "我胸口痛，這是演習。",
    "這是測試：呼吸困難。",
    "救命這題好難。",
    "我叫你來救命是開玩笑。",
    "我叫不醒那台電腦，它當機了。",
    "他跑完步有點喘。",
    "我只想喘口氣。",
    "我起不來床，今天太睏。",
    "我做事提不起勁，問我忙不忙。",
    "不用幫我叫救護車。",
    "並沒有失去意識。",
    "我不想傷害自己。",
    "我患有胸痛這個案例在課本裡。",
    "我笑到快不能呼吸。",
    "昨晚睡太熟叫不醒。",
])
def test_context_mentions_are_not_treated_as_emergencies(text):
    assert triage_chat_emergency(text) == ChatTriage.NONE
    assert reply_preview.classify(text) != "emergency"
    assert message_route(text, "human") != "emergency"


@pytest.mark.parametrize("text", [
    "有點喘。",
    "我好像呼吸不順。",
    "他是不是昏倒了？",
    "胸口好悶。",
    "起不來。",
    "我不確定要不要叫救護車。",
    "她好像沒呼吸。",
    "我擔心會昏倒。",
    "我沒有跌倒，起不來。",
])
def test_ambiguous_current_signals_require_a_person(text):
    assert triage_chat_emergency(text) == ChatTriage.NEEDS_HUMAN
    assert reply_preview.classify(text) == "human_confirmation"
    assert message_route(text, "human") == "human_required"


def test_emergency_beats_other_inputs_in_either_order():
    normal = (1, "今天看到樹開花。", "human")
    redirect = (2, "你最近工作順不順？", "human")
    closing = (3, "晚安，今天先聊到這。", "human")
    commitment = (4, "妳能答應明天接我嗎？", "human")
    emergency = (5, "我媽現在呼吸很困難。", "human")
    for inputs in ([emergency, commitment, closing, redirect, normal],
                   [closing, redirect, emergency, commitment, normal]):
        assert conversation_route(inputs, followed_redirect=True) == "emergency"
