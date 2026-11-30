"""Photo chat over the web page's 回憶時光 photos (public.memory_moments).

A web photo has a title, a description, a date and who added it. The title and description of a photo a family
member added are their note, never the senior's words; on a photo the senior added they are the senior's own.
The only account of what the picture shows is visual_description: an opt-in AI draft (POST /photo-description,
Groq) that a person read, could edit and then saved. Without it the reply may not claim what the photo shows.
"""
from __future__ import annotations

from zoneinfo import ZoneInfo

from app.reminiscence.context import PhotoContext
from app.reminiscence.storage import looks_like_filename

PHOTO_COLUMNS = 'id,title,description,visual_description,memory_date,created_by_role,created_by_name,created_at,updated_at'
# The add form's date starts as today in Taipei (frontend todayInTaipei).
ALBUM_TIMEZONE = ZoneInfo('Asia/Taipei')
# Said and stored instead of a reply that was written for a version of the photo that changed meanwhile.
PHOTO_CHANGED_REPLY = '這張照片的標題或描述剛剛有人修改，剛才的回覆沒有保存。請再說一次。'


class PhotoChanged(Exception):
    reply = PHOTO_CHANGED_REPLY


def load_photo(raw, senior_id: int, photo_id: int):
    """The senior's own photo row, or None (another senior's photo is the same as a missing one)."""
    return raw.execute(f'SELECT {PHOTO_COLUMNS} FROM public.memory_moments WHERE id=%s AND senior_id=%s',
                       (photo_id, senior_id)).fetchone()


def photo_context(row) -> PhotoContext:
    title = (row['title'] or '').strip()
    description = (row['description'] or '').strip()
    by_senior = row['created_by_role'] == 'senior'
    day = row['memory_date']
    added = row.get('created_at')
    if day and added and added.astimezone(ALBUM_TIMEZONE).date() == day:
        # Left at the form's default, the date is the day the photo was added, not when it was taken: the real
        # 「中正」 (added 2026-11-22, date untouched) would have been 「拍攝於 2026 年 11 月 22 日」.
        day = None
    # Who put a family photo in the album answers 「這張是誰放的？」 (2026-11-17: 「沒有相關資訊」); it says nothing
    # about who is in the picture.
    adder = (row.get('created_by_name') or '').strip()
    notes = '；'.join(part for part in ('' if by_senior else description,
                                        f'這張照片由家屬「{adder}」放進相簿' if adder and not by_senior else '') if part)
    # A camera file name tells the model nothing and must not be read back to the person.
    title = '' if looks_like_filename(title) else title
    # The senior's own title is their words, not family background: as background it came back as
    # 「照片的背景註記提到「老家」」 to the person who named it (2026-11-23 probe).
    own_title = f'照片標題：{title}' if by_senior and title else ''
    period = f'{day.year}年{day.month}月{day.day}日' if day else ''
    # The date they chose too: as background it became 「雖然你沒有親自確認」 (2026-11-23 probe_after3.json).
    # The form calls it 拍攝日期 since 2026-11-23 (the user: upload day and shooting day differ), so a date someone
    # changed from the default is when the photo was taken.
    own_date = f'拍攝日期：{period}' if by_senior and period else ''
    return PhotoContext(
        photo_id=str(row['id']),
        title='' if by_senior else title,
        period='' if by_senior else period,
        notes=notes,
        stories=tuple(part for part in (own_title, own_date, description if by_senior else '') if part),
        visual_description=(row.get('visual_description') or '').strip(),
        updated_at=row['updated_at'].isoformat(),
    )


def photo_unchanged(raw, senior_id: int, context: PhotoContext) -> bool:
    row = load_photo(raw, senior_id, int(context.photo_id))
    return row is not None and row['updated_at'].isoformat() == context.updated_at
