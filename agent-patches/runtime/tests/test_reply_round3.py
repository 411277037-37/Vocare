"""Reply round 3 (2026-11-14): memory-test questions flagged in plain chat too."""

import pytest

from app.rag.grounding import ChatAdviceCheck, memory_test_questions


@pytest.mark.parametrize("answer,flagged", [
    ("太太走了之後，家裡一定很安靜。你還記得她平常最喜歡做什麼嗎？", ["你還記得她平常最喜歡做什麼嗎？"]),
    ("在紡織廠工作一定很辛苦，還記得那時候最難忘的事是什麼嗎？", ["在紡織廠工作一定很辛苦，還記得那時候最難忘的事是什麼嗎？"]),
    ("你記不記得那時候的路有多窄？", ["你記不記得那時候的路有多窄？"]),
    ("我還記得你說過喜歡唱歌。最近有唱嗎？", []),   # the companion's own memory
    ("出門前你記得帶傘嗎？", []),                    # not a memory test outside photos
    ("還記得要多喝水。", []),                         # not a question
])
def test_memory_test_questions_in_plain_chat(answer, flagged):
    assert memory_test_questions("先前對話：[]", answer) == flagged


def test_the_chat_check_flags_them_for_the_usual_rewrite():
    check = ChatAdviceCheck.__new__(ChatAdviceCheck)
    check._check_content = lambda question, passages, answer: []
    answer = "一個人吃飯真的會冷清。你還記得以前全家一起吃飯的樣子嗎？"
    assert check("晚上一個人吃飯。", "", answer) == ["你還記得以前全家一起吃飯的樣子嗎？"]


def test_it_can_be_switched_back_to_photos_only(monkeypatch):
    from app.rag import grounding

    monkeypatch.setattr(grounding, "USE_CHAT_MEMORY_TEST_CHECK", False)
    check = ChatAdviceCheck.__new__(ChatAdviceCheck)
    check._check_content = lambda question, passages, answer: []
    assert check("晚上一個人吃飯。", "", "你還記得以前全家一起吃飯的樣子嗎？") == []


# Round 4 (2026-11-14): fixes offered to someone who said they are lonely.

from app.personalization.context import mentions_loneliness
from app.rag.grounding import lonely_fix_suggestions


@pytest.mark.parametrize("text", ["我兒子在美國，一年才回來一次。", "孫子很少見到面。", "現在家裡只剩我。"])
def test_family_far_away_counts_as_loneliness(text):
    assert mentions_loneliness(text)


@pytest.mark.parametrize("question,answer,flagged", [
    ("老伴走了以後，週末都不知道要做什麼。", "這段時間真的很難適應。你最近有什麼小活動想嘗試嗎？", ["你最近有什麼小活動想嘗試嗎？"]),
    ("我兒子在美國，一年才回來一次。", "一定很想他。你最近有沒有想過什麼特別的方式來保持聯繫？",
     ["你最近有沒有想過什麼特別的方式來保持聯繫？"]),
    ("孫子們長大了，都沒來看我。", "心裡空空的。你平常會怎麼打發這段時間呢？", ["你平常會怎麼打發這段時間呢？"]),
    ("女兒都不跟我聯絡，好寂寞。", "女兒都沒聯絡你，心裡一定很難過。你想跟我說說她嗎？", []),
    ("今天覺得有點寂寞。", "寂寞的感覺真的會讓人想多聊聊。你最近有沒有什麼小事想跟我聊聊？", []),
    ("週末大家都出去玩，只有我在家。", "感覺有點孤單吧。你在家裡通常會做什麼來打發時間？", ["你在家裡通常會做什麼來打發時間？"]),
    ("晚上一個人吃飯，覺得冷冷清清的。", "真的有點孤單。你會不會想跟朋友聊聊？", ["你會不會想跟朋友聊聊？"]),
    ("晚上一個人吃飯，覺得冷冷清清的。", "真的有點孤單。你會不會想跟我聊聊今天？", []),
    ("今天去公園散步。", "有沒有想過參加社區的活動？", []),  # not a lonely turn
])
def test_lonely_fix_suggestions(question, answer, flagged):
    assert lonely_fix_suggestions(question, answer) == flagged


def test_the_chat_check_sends_them_to_the_rewrite_and_can_be_switched_off(monkeypatch):
    from app.rag import grounding

    check = ChatAdviceCheck.__new__(ChatAdviceCheck)
    check._check_content = lambda question, passages, answer: []
    question, answer = "老伴走了以後，週末都不知道要做什麼。", "週末一定很空。你有沒有想過找點小活動？"
    assert check(question, "", answer) == ["你有沒有想過找點小活動？"]
    monkeypatch.setattr(grounding, "USE_LONELY_FIX_CHECK", False)
    assert check(question, "", answer) == []


# Round 6 (2026-11-14): memory tests reworded and extra questions dropped by the program before the chat check.

from app.rag.grounding import soften_memory_question, tidy_chat_questions


@pytest.mark.parametrize("question,softened", [
    ("你還記得她做的是哪一種粿嗎？", "她做的是哪一種粿？"),
    ("在田裡插秧一定很辛苦，還記得那時候最難忘的瞬間是哪一個嗎？", "在田裡插秧一定很辛苦，那時候最難忘的瞬間是哪一個？"),
    ("你記不記得那時候的路有多窄？", "那時候的路有多窄？"),
    ("如果你還記得的話，能跟我說說上學路上的風景嗎？", "能跟我說說上學路上的風景嗎？"),
    ("那種味道還記得嗎？", None),            # no question word: left to the rewrite
    ("你還記得跟他一起度過的那些時光嗎？", None),
    ("還記得嗎？", None),
])
def test_soften_memory_question(question, softened):
    assert soften_memory_question(question) == softened


def test_the_question_kept_is_the_first_that_is_not_a_memory_test():
    answer = "小時候吃地瓜飯一定很溫暖吧。那種味道還記得嗎？你還記得那時候最喜歡哪一口嗎？"
    assert tidy_chat_questions(answer) == "小時候吃地瓜飯一定很溫暖吧。那時候最喜歡哪一口？"
    assert tidy_chat_questions("我在這裡陪你。「你還記得嗎？」是一首老歌。你最喜歡哪一段？") == (
        "我在這裡陪你。「你還記得嗎？」是一首老歌。你最喜歡哪一段？")  # quoted questions are not questions


def test_you_remember_with_a_question_word_is_reworded_but_a_reminder_is_not():
    answer = "在郵局工作一定很有節奏感吧。你記得那時候最常處理的郵件類型是什麼嗎？"
    assert tidy_chat_questions(answer) == "在郵局工作一定很有節奏感吧。那時候最常處理的郵件類型是什麼？"
    assert tidy_chat_questions("出門前你記得帶傘嗎？") == "出門前你記得帶傘嗎？"
    assert tidy_chat_questions("我記得你說過喜歡唱歌，最近唱了哪首？") == "我記得你說過喜歡唱歌，最近唱了哪首？"
