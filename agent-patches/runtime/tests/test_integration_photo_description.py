"""Opt-in AI photo descriptions for the web 回憶時光 album (POST /photo-description); Groq itself is stubbed."""

import io
import json
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.integration.photos import PHOTO_COLUMNS, photo_context
from app.integration.server import Registry, create_app
from app.reminiscence.vision import PhotoDescriptionError

TOKEN = "integration-test-token-01234567890"
HEADERS = {"Authorization": "Bearer " + TOKEN, "Content-Type": "image/png"}


def png(width=2400, height=1600):
    out = io.BytesIO()
    Image.new("RGB", (width, height), (120, 160, 200)).save(out, format="PNG")
    return out.getvalue()


class Describer:
    def __init__(self, result="一棟紅色屋頂的建築，前面有一片草地。"):
        self.result, self.images = result, []

    async def describe(self, image):
        self.images.append(image)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


@pytest.fixture
def service():
    describer = Describer()
    registry = Registry(database=None, stack_factory=lambda *a: None, speech=object(), photo_describer=describer)
    with TestClient(create_app(registry, TOKEN)) as client:
        yield client, describer


def test_the_photo_is_shrunk_and_stripped_before_it_is_sent_and_only_the_draft_comes_back(service):
    client, describer = service
    response = client.post("/photo-description", content=png(), headers=HEADERS)
    assert response.status_code == 200 and response.json() == {"description": "一棟紅色屋頂的建築，前面有一片草地。"}
    [sent] = describer.images
    with Image.open(io.BytesIO(sent)) as image:
        assert image.format == "JPEG" and max(image.size) == 1280 and not image.info.get("exif")


def test_without_the_agent_token_nothing_is_sent(service):
    client, describer = service
    assert client.post("/photo-description", content=png(), headers={"Content-Type": "image/png"}).status_code == 401
    assert describer.images == []


def test_something_that_is_not_a_photo_is_refused_before_any_upload(service):
    client, describer = service
    response = client.post("/photo-description", content=b"not an image", headers=HEADERS)
    assert response.status_code == 422 and describer.images == []
    assert client.post("/photo-description", content=b"x" * (8 * 1024 * 1024 + 1), headers=HEADERS).status_code == 413


@pytest.mark.parametrize(("message", "status"), [
    ("這張照片暫時無法可靠描述，請手動填寫背景；沒有保存任何 AI 草稿。", 422),
    ("照片描述未完成，可能是連線或模型無法使用；原有背景保留，可手動填寫。不會自動重試。", 503),
])
def test_an_unreliable_or_unreachable_model_says_so_without_a_draft(service, message, status):
    client, describer = service
    describer.result = PhotoDescriptionError(message)
    response = client.post("/photo-description", content=png(), headers=HEADERS)
    assert response.status_code == status and "description" not in response.json()


def row(**changes):
    values = dict(id=7, title="中正紀念堂", description="", memory_date=date(2019, 2, 5), created_by_role="senior",
                  created_by_name="王志明", updated_at=datetime(2026, 11, 22, 7, 0, tzinfo=timezone.utc))
    return {**values, **changes}


def test_a_saved_description_reaches_the_photo_chat_as_the_ai_description():
    assert "visual_description" in PHOTO_COLUMNS.split(",")
    context = photo_context(row(visual_description="  白色建築前有寬廣的廣場和階梯。 "))
    assert context.visual_description == "白色建築前有寬廣的廣場和階梯。"
    shown = json.loads(context.prompt())
    assert shown["AI 輔助、家屬核對的照片描述（可能有誤，非本人記憶）"] == "白色建築前有寬廣的廣場和階梯。"
    # It is never the senior's own words or a family note (the senior's own title is).
    assert context.stories == ("照片標題：中正紀念堂", "拍攝日期：2019年2月5日") and context.notes == ""


def test_a_photo_without_a_description_still_has_none():
    assert photo_context(row(visual_description="")).visual_description == ""
    assert photo_context(row(visual_description=None)).visual_description == ""
    assert photo_context(row()).visual_description == ""


# ---- tidy_photo_reply: the two photo-chat rules the reply check let through (2026-11-22 probe, 61/80 clean) ----
from app.rag.grounding import tidy_photo_reply  # noqa: E402
from app.reminiscence.context import PhotoContext  # noqa: E402

HOUSE = ("這是一幅平面風格的插畫，畫面中央是一棟米色牆壁、紅色三角形屋頂的房子，正面有一扇棕色門和兩扇藍色窗戶。"
         "房子左側的綠色草地上立著一個白色告示牌，上面寫著「WELCOME」。房子右側有一棵綠色圓形樹冠的樹，右上角藍色天空中有一個黃色圓形太陽。")


def chat(user_text="這張照片裡有什麼？", description=HOUSE, history=None, **photo):
    context = PhotoContext(photo_id="1", title=photo.pop("title", "老家"), visual_description=description, **photo)
    return context.check_context(user_text, history_turns=history or [])


def test_a_background_source_given_for_the_description_is_renamed():
    reply = "照片背景裡顯示一棟米色牆壁、紅色三角形屋頂的房子。想聊聊這張照片嗎？"
    assert tidy_photo_reply(reply, chat(), "這張照片裡有什麼？") == "照片描述提到一棟米色牆壁、紅色三角形屋頂的房子。想聊聊這張照片嗎？"
    noted = "照片的背景註記提到：一棟米色牆壁的房子；左側有寫「WELCOME」的告示牌。想聊聊嗎？"
    assert tidy_photo_reply(noted, chat(), "這張照片裡有什麼？").startswith("照片描述提到：一棟米色牆壁的房子；")


def test_a_detail_with_no_source_gets_one():
    assert tidy_photo_reply("門口那個牌子寫著「WELCOME」。", chat("門口那個牌子寫什麼？"), "門口那個牌子寫什麼？") \
        == "照片描述提到，門口那個牌子寫著「WELCOME」。"
    # The title keeps its own source; the description is named where its details start.
    titled = "照片的背景提到「老家」，畫面中央是一棟米色牆壁、紅色三角形屋頂的房子。想聊聊嗎？"
    assert tidy_photo_reply(titled, chat(), "這張照片裡有什麼？") \
        == "照片的背景提到「老家」，照片描述提到畫面中央是一棟米色牆壁、紅色三角形屋頂的房子。想聊聊嗎？"


def test_once_named_the_following_sentences_and_already_named_replies_stay():
    named = "照片描述提到一棟紅色三角形屋頂的房子。右側有一棵綠色圓形樹冠的樹。"
    assert tidy_photo_reply(named, chat(), "這張照片裡有什麼？") == named
    nothing = "目前照片的背景描述裡沒有提到有人。想聊聊這張照片嗎？"
    assert tidy_photo_reply(nothing, chat("照片裡有人嗎？"), "照片裡有人嗎？") == nothing


def test_a_question_is_an_invitation_and_gets_no_source():
    reply = "我無法直接看到照片，只知道家屬提供的背景說明。你想聊聊這張「老家」的插畫嗎？"
    assert tidy_photo_reply(reply, chat("你看得到這張照片嗎？"), "你看得到這張照片嗎？") == reply


def test_what_the_person_said_needs_no_source():
    said = "門口的牌子寫著 WELCOME，是我掛的。"
    reply = "你提到牌子上的「WELCOME」是你掛的。想多說一點嗎？"
    assert tidy_photo_reply(reply, chat(said), said) == reply
    earlier = [{"role": "user", "content": "那棵綠色圓形樹冠的樹是我爸爸種的。"}, {"role": "assistant", "content": "想聊聊嗎？"}]
    reply = "綠色圓形樹冠的樹是你爸爸種的，真有意義。想說說那時候的事嗎？"
    assert tidy_photo_reply(reply, chat("對啊", history=earlier), "對啊") == reply


def test_three_or_more_sentences_keep_the_first_and_the_question():
    long = ("照片描述提到：畫面中央是一棟米色牆壁的房子。房子左側有一個白色告示牌。右側有一棵樹。"
            "想聊聊這張照片背後的故事嗎？")
    assert tidy_photo_reply(long, chat(), "這張照片裡有什麼？") == "照片描述提到：畫面中央是一棟米色牆壁的房子。想聊聊這張照片背後的故事嗎？"
    assert tidy_photo_reply("太棒了！那棵樹一定很有意義。想分享種樹的故事嗎？", chat("那棵樹是我爸爸種的。"), "那棵樹是我爸爸種的。") \
        == "太棒了！想分享種樹的故事嗎？"
    assert tidy_photo_reply("你提到這是老家。那裡很安靜。你常常回去。", chat("這是老家", description=""), "這是老家") \
        == "你提到這是老家。那裡很安靜。"


def test_without_a_description_only_the_length_rule_applies_and_other_chats_are_untouched():
    reply = "這張照片裡有一棟紅色屋頂的房子。想聊聊嗎？"
    assert tidy_photo_reply(reply, chat(description=""), "這張照片裡有什麼？") == reply
    general = "今天天氣很好。你出門了嗎？我也想去走走。要一起去嗎？"
    assert tidy_photo_reply(general, "一般聊天背景", "今天天氣很好") == general
    assert tidy_photo_reply(general, json.dumps({"context_type": "chat"}), "今天天氣很好") == general


def test_asked_what_the_photo_shows_an_answer_without_the_description_gets_its_first_sentence():
    ignored = "照片的背景標題是「老家」，但我看不到畫面細節。你想先聊聊這張照片裡你記得的東西嗎？"
    expected = "照片描述提到：這是一幅平面風格的插畫，畫面中央是一棟米色牆壁、紅色三角形屋頂的房子，正面有一扇棕色門和兩扇藍色窗戶。想從哪個部分聊起呢？"
    for asked in ("這張照片裡有什麼？", "畫面上有哪些東西？", "這張照片在拍什麼？", "幫我描述一下"):
        assert tidy_photo_reply(ignored, chat(asked), asked) == expected, asked
    # An answer that already uses the description is only tidied, and other questions keep their answer.
    used = "照片描述提到一棟紅色三角形屋頂的房子。想聊聊嗎？"
    assert tidy_photo_reply(used, chat(), "這張照片裡有什麼？") == used
    for asked in ("這張照片是什麼時候拍的？", "照片裡有人嗎？", "這是哪裡？", "這是我以前住的老家。"):
        assert tidy_photo_reply(ignored, chat(asked), asked) == ignored, asked
    # Without a description there is nothing to give.
    assert tidy_photo_reply(ignored, chat(description=""), "這張照片裡有什麼？") == ignored


def own_photo_chat(user_text="這張照片裡有什麼？", description=HOUSE):
    """A photo the senior uploaded: their title is their own words (app/integration/photos.py)."""
    context = PhotoContext(photo_id="1", title="", stories=("照片標題：老家",), visual_description=description)
    return context.check_context(user_text)


def test_the_senior_s_own_title_is_not_called_a_background_note():
    for said in ("照片的背景註記提到「老家」。想聊聊嗎？", "這張照片的背景標註顯示是「老家」。想聊聊嗎？",
                 "照片背景標題提到「老家」。想聊聊嗎？"):
        assert tidy_photo_reply(said, own_photo_chat("這是哪裡？"), "這是哪裡？") == "照片標題是「老家」。想聊聊嗎？", said
    # Backstory is another 背景, and a family member's title stays their note.
    story = "想聊聊這張「老家」的背景故事嗎？"
    assert tidy_photo_reply(story, own_photo_chat("照片裡有人嗎？"), "照片裡有人嗎？") == story
    family = "照片的背景註記提到「老家」。想聊聊嗎？"
    assert tidy_photo_reply(family, chat("這是哪裡？"), "這是哪裡？") == family


def test_the_prompt_label_of_the_description_is_not_read_out():
    reply = "而 AI 輔助、家屬核對的照片描述說畫面中央是一棟紅色三角形屋頂的房子。想聊聊嗎？"
    assert tidy_photo_reply(reply, own_photo_chat(), "這張照片裡有什麼？") == "而照片描述說畫面中央是一棟紅色三角形屋頂的房子。想聊聊嗎？"


def test_asked_what_the_photo_shows_the_shortened_reply_keeps_the_sentence_that_says_it():
    draft = ("照片標題是「老家」，拍攝日期是 2019 年 2 月 5 日。  \nAI 輔助的描述提到一棟米色牆壁、紅色三角形屋頂的房子，"
             "前面有棕色門和藍色窗戶。  \n你想聊聊這張照片背後的回憶嗎？")
    assert tidy_photo_reply(draft, own_photo_chat(), "這張照片裡有什麼？") \
        == "照片描述提到一棟米色牆壁、紅色三角形屋頂的房子，前面有棕色門和藍色窗戶。你想聊聊這張照片背後的回憶嗎？"
    # Sharing something keeps the reply to it.
    shared = "你提到這是你以前住的老家。照片描述提到一棟紅色三角形屋頂的房子。想跟我分享那裡的回憶嗎？"
    assert tidy_photo_reply(shared, own_photo_chat("這是我以前住的老家。"), "這是我以前住的老家。") \
        == "你提到這是你以前住的老家。想跟我分享那裡的回憶嗎？"


def test_two_word_details_need_a_source_and_generic_words_do_not():
    reply = "照片裡沒有人物，主要是房子、草地和一棵樹。你還想聊聊其他細節嗎？"
    assert tidy_photo_reply(reply, own_photo_chat("照片裡有人嗎？"), "照片裡有人嗎？") \
        == "照片描述提到，照片裡沒有人物，主要是房子、草地和一棵樹。你還想聊聊其他細節嗎？"
    for plain in ("我看不到這張照片的畫面。你可以跟我說說嗎？", "這棟房子一定有很多回憶。想聊聊嗎？"):
        assert tidy_photo_reply(plain, own_photo_chat("你看得到嗎？"), "你看得到嗎？") == plain


def test_more_ways_of_calling_the_senior_s_own_photo_background():
    assert tidy_photo_reply("照片的背景標註為「老家」，拍攝時間是 2019 年 2 月 5 日。想聊聊嗎？", own_photo_chat("這是哪裡？"), "這是哪裡？") \
        == "照片標題是「老家」，拍攝時間是 2019 年 2 月 5 日。想聊聊嗎？"
    assert tidy_photo_reply("這張照片的背景註記沒有提到其他人物。想聊聊這個老家嗎？", own_photo_chat("照片裡有人嗎？"), "照片裡有人嗎？") \
        == "照片描述沒有提到其他人物。想聊聊這個老家嗎？"
    # A family photo may have family notes; they keep their name.
    family = "這張照片的背景註記沒有提到其他人物。想聊聊嗎？"
    assert tidy_photo_reply(family, chat("照片裡有人嗎？"), "照片裡有人嗎？") == family


def test_without_family_notes_nothing_is_said_to_come_from_the_family():
    asked = "門口那個牌子寫什麼？"
    assert tidy_photo_reply("照片描述提到門口的告示牌寫著「WELCOME」。這是從家屬提供的照片背景說明得來的。",
                            own_photo_chat(asked), asked) == "照片描述提到門口的告示牌寫著「WELCOME」。"
    asked = "這張照片裡有什麼？"
    assert tidy_photo_reply("根據家屬提供的背景，照片描述提到畫面中央有一棟紅色三角形屋頂的房子。想聊聊嗎？",
                            own_photo_chat(asked), asked) == "照片描述提到畫面中央有一棟紅色三角形屋頂的房子。想聊聊嗎？"
    for said, now in (("這張照片的背景註記裡沒有更多細節，想聊聊那裡的回憶嗎？", "照片描述裡沒有更多細節，想聊聊那裡的回憶嗎？"),
                      ("照片背景裡沒有人物。想聊聊嗎？", "照片描述裡沒有人物。想聊聊嗎？")):
        assert tidy_photo_reply(said, own_photo_chat("照片裡有人嗎？"), "照片裡有人嗎？") == now
    asked = "這是哪裡？"
    assert tidy_photo_reply("照片的背景沒有由你確認，所以目前無法確定是哪裡。想聊聊這張照片背後的故事嗎？",
                            own_photo_chat(asked), asked) == "想聊聊這張照片背後的故事嗎？"
    assert tidy_photo_reply("照片的背景是家屬提供的參考資料，並沒有由你本人確認。你想聊聊這張照片背後的故事嗎？",
                            own_photo_chat(asked), asked) == "你想聊聊這張照片背後的故事嗎？"
    # A family photo with family notes keeps the family as a source.
    asked = "這是誰的房子？"
    family = PhotoContext(photo_id="1", title="老家", notes="這是爸爸蓋的房子", visual_description=HOUSE).check_context(asked)
    kept = "根據家屬提供的背景，這是爸爸蓋的房子。想聊聊嗎？"
    assert tidy_photo_reply(kept, family, asked) == kept


def test_an_own_photo_prompt_has_no_empty_family_block():
    shown = json.loads(PhotoContext(photo_id="1", title="", stories=("照片標題：老家",), visual_description=HOUSE).prompt())
    assert "家屬提供的照片背景（未由本人確認）" not in shown
    shown = json.loads(PhotoContext(photo_id="1", title="老家").prompt())
    assert shown["家屬提供的照片背景（未由本人確認）"]["標題"] == "老家"


def test_a_clause_that_only_names_the_background_is_renamed_not_doubled():
    asked = "門口那個牌子寫什麼？"
    assert tidy_photo_reply("照片的背景註記提到，門口的告示牌寫著「WELCOME」。", own_photo_chat(asked), asked) \
        == "照片描述提到，門口的告示牌寫著「WELCOME」。"
