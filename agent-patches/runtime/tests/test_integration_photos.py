"""Web 回憶時光 photos as photo-chat context (app/integration/photos.py)."""

from datetime import date, datetime, timezone
import json

from app.integration.photos import photo_context
from app.reminiscence.context import PHOTO_INSTRUCTIONS


def row(**changes):
    values = dict(id=7, title="日月潭全家福", description="2019 年過年，全家一起去日月潭。", memory_date=date(2019, 2, 5),
                  created_by_role="family", created_by_name="王小美", updated_at=datetime(2026, 11, 17, 7, 0, tzinfo=timezone.utc))
    return {**values, **changes}


def test_a_family_member_s_description_is_their_note_not_the_senior_s_words():
    context = photo_context(row())
    assert context.photo_id == "7" and context.title == "日月潭全家福" and context.period == "2019年2月5日"
    assert context.notes == "2019 年過年，全家一起去日月潭。；這張照片由家屬「王小美」放進相簿" and context.stories == ()
    assert context.visual_description == "" and context.updated_at == "2026-11-17T07:00:00+00:00"
    shown = json.loads(context.prompt())
    assert shown["家屬提供的照片背景（未由本人確認）"]["補充"].startswith("2019 年過年，全家一起去日月潭。")
    assert shown["使用者選擇保存的故事原話"] == []


def test_the_senior_s_own_title_and_description_are_their_story():
    context = photo_context(row(created_by_role="senior", description="那天我第一次坐船。"))
    assert context.notes == "" and context.stories == ("照片標題：日月潭全家福", "拍攝日期：2019年2月5日", "那天我第一次坐船。")
    shown = json.loads(context.prompt("坐船"))
    assert shown["使用者選擇保存的故事原話"] == ["照片標題：日月潭全家福", "拍攝日期：2019年2月5日", "那天我第一次坐船。"]
    # Not family background: 「照片的背景註記提到…」 and 「雖然你沒有親自確認」 were said to the person who added it.
    assert "家屬提供的照片背景（未由本人確認）" not in shown


def test_a_family_member_s_title_stays_their_background():
    context = photo_context(row())
    assert context.title == "日月潭全家福" and not any("照片標題" in story for story in context.stories)


def test_a_family_photo_without_a_description_still_says_who_added_it():
    assert photo_context(row(description="")).notes == "這張照片由家屬「王小美」放進相簿"
    assert photo_context(row(description="", created_by_name="")).notes == ""


def test_a_camera_file_name_is_not_read_back_and_an_empty_description_adds_nothing():
    context = photo_context(row(title="IMG_20190205_101530.jpg", description="", created_by_role="senior"))
    assert context.title == "" and context.notes == "" and context.stories == ("拍攝日期：2019年2月5日",)
    assert photo_context(row(title="老家", description="", created_by_role="senior")).stories == ("照片標題：老家", "拍攝日期：2019年2月5日")


def test_a_date_left_at_the_add_form_s_default_is_not_given_as_the_photo_s_date():
    # Added 2026-11-22 23:47 in Taipei (15:47 UTC) with the form's date untouched, like the real 「中正」.
    added = datetime(2026, 11, 22, 15, 47, tzinfo=timezone.utc)
    own = photo_context(row(title="中正", description="", created_by_role="senior", memory_date=date(2026, 11, 22), created_at=added))
    assert own.stories == ("照片標題：中正",) and own.period == ""
    family = photo_context(row(memory_date=date(2026, 11, 22), created_at=added))
    assert family.period == "" and json.loads(family.prompt())["家屬提供的照片背景（未由本人確認）"]["大約年代"] == ""
    # The UTC date of that moment is 11-22 too, but one added just after Taipei midnight is still the Taipei day.
    early = datetime(2026, 11, 22, 16, 30, tzinfo=timezone.utc)  # 2026-11-23 00:30 in Taipei
    assert photo_context(row(memory_date=date(2026, 11, 23), created_at=early)).period == ""
    assert photo_context(row(memory_date=date(2026, 11, 22), created_at=early)).period == "2026年11月22日"
    # A date someone changed from the default is the day it was taken (the form says 拍攝日期).
    assert photo_context(row(created_by_role="senior", description="", created_at=added)).stories == (
        "照片標題：日月潭全家福", "拍攝日期：2019年2月5日")


def test_the_reply_is_told_it_cannot_see_the_picture():
    assert "你沒有圖片辨識能力" in PHOTO_INSTRUCTIONS
