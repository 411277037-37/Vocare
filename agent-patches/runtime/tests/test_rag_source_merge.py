"""The reply shows each article once, with the reply's citation numbers following it (2026-12-03)."""

from dataclasses import replace

from app.agent.test_executor import _result
from app.rag.context import merge_sources_by_article


def passage(source_id: str, title: str, content: str = "內容"):
    template = _result()
    return replace(template, chunk=replace(template.chunk, source_id=source_id, title=title,
                                           source_url=f"https://example.gov.tw/{source_id}", content=content))


FALLS = "長者跌倒的問題真的很嚴重嗎？"
FIVE_STEPS = "防跌五招+量六力"


def fall_sources():
    # The 2026-12-03 reply to 「長輩要怎麼預防跌倒？」: three passages of one article, then two of another.
    return [passage("hpa-20033", FALLS, "環境"), passage("hpa-20033", FALLS, "運動"), passage("hpa-20033", FALLS, "用藥"),
            passage("hpa-19872", FIVE_STEPS, "五招"), passage("hpa-19872", FIVE_STEPS, "六力")]


def test_passages_of_one_article_share_one_number_and_one_entry():
    text, sources = merge_sources_by_article("先從環境跟習慣兩面做調整。[1][3]", fall_sources())
    assert [source.chunk.title for source in sources] == [FALLS, FIVE_STEPS]
    assert text == "先從環境跟習慣兩面做調整。[1]"


def test_numbers_follow_the_article_in_every_sentence_and_the_source_line():
    text, sources = merge_sources_by_article("保持光線明亮[2]。規律運動[4][1]。\n\n參考來源：[1][2][3][4][5]", fall_sources())
    assert len(sources) == 2
    assert text == "保持光線明亮[1]。規律運動[2][1]。\n\n參考來源：[1][2]"


def test_the_kept_entry_is_the_first_passage_of_each_article():
    _, sources = merge_sources_by_article("[5]", fall_sources())
    assert [source.chunk.content for source in sources] == ["環境", "五招"]


def test_fullwidth_and_spaced_citations_keep_their_style():
    text, _ = merge_sources_by_article("保持光線明亮【1】【2】。規律運動[4] [5]。", fall_sources())
    assert text == "保持光線明亮【1】。規律運動[2]。"


def test_a_line_break_ends_a_run_of_citations():
    text, _ = merge_sources_by_article("保持光線明亮。[1]\n[3]", fall_sources())
    assert text == "保持光線明亮。[1]\n[1]"


def test_distinct_articles_are_returned_unchanged():
    sources = [passage("a", "甲"), passage("b", "乙")]
    text, kept = merge_sources_by_article("甲[1]。乙[2]。", sources)
    assert text == "甲[1]。乙[2]。" and kept == tuple(sources)


def test_a_number_outside_the_list_changes_nothing():
    for text in ("保持光線明亮[6]。", "保持光線明亮[0]。", "保持光線明亮[+3]。"):
        assert merge_sources_by_article(text, fall_sources()) == (text, tuple(fall_sources()))


def test_no_sources_and_no_citations():
    assert merge_sources_by_article("你好呀", ()) == ("你好呀", ())
    text, sources = merge_sources_by_article("沒有引用的回答", fall_sources())
    assert text == "沒有引用的回答" and len(sources) == 2
