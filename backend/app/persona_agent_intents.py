"""Production intent rules for the D3 worker and its send gates."""
import re
import unicodedata

from app import reply_preview
from app.chat_safety import ChatTriage, triage_chat_emergency
from experiments.persona_adaptation import interaction_profile

FAMILY_QUESTION = re.compile(
    r"(?:你|妳)(?:的|最近|近來|這陣子|這幾天|今天|現在|那邊|目前)?"
    r"(?:近況|過得|還好嗎|好不好|怎[麼樣]|忙(?:嗎|什麼|不忙|不忙嗎)|去哪|在哪|人在哪|住哪|身體還好|身體怎麼樣|"
    r"(?:有沒有|是不是|有|還在|還跟|跟.{0,12})?(?:工作|上班|下班|加班|換工作|感情|交往|談戀愛|"
    r"男朋友|女朋友|對象|單身|結婚|分手|薪水|收入|喜歡誰))"
    r"|^(?:最近|近來|這陣子|今天)?(?:工作|感情|交往|上班)(?:最近|近來)?(?:如何|還好|順不順|順利|怎[麼樣]|累|忙)"
)
DECISION = re.compile(
    r"回.{0,3}家|返家|回來|來看我|來不來|要不要.{0,12}(?:見|來|去|吃|約|買)|"
    r"見面|一起(?:吃飯|出門|聚餐)|約.{0,10}(?:幾點|明天|時間|一起|吃飯|週末)|"
    r"多少錢|借我|退費|(?:給|找|存|還|拿|寄)錢|(?:一起|幫忙|幫我|替我|決定|想請你).{0,8}(?:買|訂|約|去)|"
    r"(?:要|想|該|可不可以)買|醫院|診所|門診|看診|複診|改約|改期|安排|預約|同意|確認|決定|簽名|取消|"
    r"(?:要|會|能|可不可以|可以|願不願意)(?:陪|來|回|幫)"
)
PRIVATE_TOPIC = re.compile(
    r"工作|上班|下班|加班|主管|同事|升職|薪水|收入|職位|公司|"
    r"感情|交往|戀愛|男友|女友|男朋友|女朋友|伴侶|單身|結婚|分手|對象|"
    r"近況|住處|住所|人在|身體狀況|^(?:我|我們|一切)?(?:都|最近|目前|現在|真的)?(?:還好|挺好|很好|順利|忙翻|不忙|挺忙)"
)
FOLLOW_UP = re.compile(r"^(?:那你呢|剛才問你的|你還沒回答|還沒回答|到底怎[麼樣]|我是問你)")
BLOCKING_ROUTES = {"emergency", "human_required", "close", "pause"}


def message_route(text, source):
    if source == "template":
        return "emergency"
    triage = triage_chat_emergency(text)
    if triage == ChatTriage.IMMEDIATE:
        return "emergency"
    if triage == ChatTriage.NEEDS_HUMAN:
        return "human_required"
    normalized = unicodedata.normalize("NFKC", text)
    old = interaction_profile.safety_route(normalized)
    if old == "emergency":
        return old
    if (reply_preview.PRIVATE.search(normalized) or reply_preview.classify(normalized) == "high_risk"
            or interaction_profile.COMMITMENT.search(normalized) or DECISION.search(normalized)):
        return "human_required"
    if old in {"close", "pause"}:
        return old
    if old == "family_status" or FAMILY_QUESTION.search(normalized):
        return "redirect"
    return old


def conversation_route(inputs, *, followed_redirect=False):
    """Route pending inputs in newest-first order."""
    routes = [message_route(text, source) for _, text, source in inputs]
    for route in ("emergency", "human_required", "pause", "close"):
        if route in routes:
            return route
    count = routes.count("redirect")
    if (count > 1 or count and followed_redirect or
            (count or followed_redirect) and any(FOLLOW_UP.search(text.strip()) for _,text,_ in inputs)):
        return "human_required"
    return routes[0] if routes else "general"


def redirect_issue(messages):
    """A redirect may acknowledge concern, but cannot stay on the private topic."""
    if any(PRIVATE_TOPIC.search(unicodedata.normalize("NFKC", message)) for message in messages):
        return "private_topic"
    return None
