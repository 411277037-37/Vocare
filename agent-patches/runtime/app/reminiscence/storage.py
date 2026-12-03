"""Local album records. User quotations and family captions stay separate."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sqlite3
import threading
import uuid
import warnings
from weakref import WeakValueDictionary
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageOps, UnidentifiedImageError

from app.memory.storage import MemoryStore
from app.paging import decode_cursor, encode_cursor
from .context import PhotoContext


MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
# Film-reel frames show at most 216x144 CSS px (cover) at 2x density; the reel
# loaded 12 MP originals before, about 150x the pixels it needed.
THUMBNAIL_SIZE = (640, 640)
# The coverflow's centre photo is up to about 720 CSS px wide; 1600 px stays
# sharp at 2x without decoding a 12 MP original on every swipe.
DISPLAY_SIZE = (1600, 1600)
DERIVATIVES = {"thumb": THUMBNAIL_SIZE, "display": DISPLAY_SIZE}
# Clockwise turns a family can apply when a photo arrived sideways without EXIF
# orientation (common after messaging apps). The original file is never changed.
ROTATIONS = {0: None, 90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}
UNNAMED_PHOTO = "珍貴的回憶"
CAMERA_NAME = re.compile(r"(?:IMG|DSC|DSCN|DCIM|PXL|MVIMG|VID|LINE|SCREENSHOT|RECEIVED)[_\- ]?\d", re.I)
FIELDS = {"title": 120, "people": 500, "place": 120, "period": 120, "notes": 2000}
FIELD_LABELS = {"title": "照片名字", "people": "照片裡的人", "place": "地點", "period": "大約年代", "notes": "家屬補充"}
_MEDIA_LOCKS = WeakValueDictionary()
_MEDIA_LOCKS_GUARD = threading.Lock()
SCHEMA = """
CREATE TABLE IF NOT EXISTS album_photos (
    id TEXT PRIMARY KEY, title TEXT NOT NULL, people TEXT NOT NULL,
    place TEXT NOT NULL, period TEXT NOT NULL, notes TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS album_exchanges (
    id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
    photo_id TEXT NOT NULL REFERENCES album_photos(id),
    user_text TEXT NOT NULL, assistant_text TEXT NOT NULL,
    spoken_text TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
    input_hash TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_album_exchanges ON album_exchanges(photo_id, created_at);
-- A single-column index also orders each photo's entries by SQLite rowid.
CREATE INDEX IF NOT EXISTS idx_album_exchange_history ON album_exchanges(photo_id);
CREATE TABLE IF NOT EXISTS companion_exchanges (
    id TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE,
    user_text TEXT NOT NULL, assistant_text TEXT NOT NULL,
    spoken_text TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
    input_hash TEXT NOT NULL, route TEXT, sources TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS album_stories (
    id TEXT PRIMARY KEY, photo_id TEXT NOT NULL REFERENCES album_photos(id),
    title TEXT NOT NULL, content TEXT NOT NULL, turn_ids TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user_quote', created_at TEXT NOT NULL,
    UNIQUE(photo_id, turn_ids)
);
CREATE TABLE IF NOT EXISTS album_photo_requests (
    request_id TEXT PRIMARY KEY, input_hash TEXT NOT NULL,
    photo_id TEXT NOT NULL REFERENCES album_photos(id)
);
CREATE TABLE IF NOT EXISTS family_contacts (
    id TEXT PRIMARY KEY, relation TEXT NOT NULL, name TEXT NOT NULL,
    phone TEXT NOT NULL, has_photo INTEGER NOT NULL DEFAULT 0,
    request_id TEXT UNIQUE, input_hash TEXT,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
"""


def metadata(values: dict) -> dict[str, str]:
    if not isinstance(values, dict):
        raise ValueError("照片背景格式不正確。")
    result = {}
    for name, limit in FIELDS.items():
        value = values.get(name, "")
        if not isinstance(value, str) or len(value) > limit or "\x00" in value:
            raise ValueError(f"「{FIELD_LABELS[name]}」格式不正確或超過 {limit} 字。")
        result[name] = value.strip()
    if not result["title"]:
        raise ValueError("請替照片取一個名字。")
    return result


def reviewed_description(values: dict, previous: str = "") -> str:
    from .vision import description_text
    if "visual_description" not in values:
        return previous
    text = description_text(values["visual_description"], allow_empty=True)
    if text and text != previous and values.get("visual_description_reviewed") is not True:
        raise ValueError("請先核對照片描述並勾選確認；未確認的 AI 草稿不會保存或用於陪聊。")
    return text


def looks_like_filename(title: str) -> bool:
    """Camera or messaging-app file names (178914257731207_P30769521, IMG_1234.jpg) are not titles."""
    text = title.strip()
    if re.search(r"\.(?:jpe?g|png|webp|heic)$", text, re.I):
        return True
    if not re.fullmatch(r"[A-Za-z0-9_\-. ()]+", text):
        return False
    return sum(char.isdigit() for char in text) >= 6 or bool(CAMERA_NAME.match(text))


def taken_label(taken_on: str | None, *, day: bool = True) -> str:
    try:
        taken = datetime.strptime(taken_on or "", "%Y-%m-%d")
    except ValueError:
        return ""
    return f"{taken.year} 年 {taken.month} 月 {taken.day} 日" if day else f"{taken.year} 年 {taken.month} 月"


def display_title(row: dict) -> str:
    """What the page shows: the family's own title, else a name from the camera's date or the
    family's 「年代」, else 「珍貴的回憶」. Never guessed from the picture. The stored title
    (possibly a file name) is kept for editing."""
    title = (row.get("title") or "").strip()
    if title and not looks_like_filename(title):
        return title
    if month := taken_label(row.get("taken_on"), day=False):
        return f"{month}的回憶"
    period = (row.get("period") or "").strip()
    if period and len(period) <= 12:
        return f"{period}的回憶"
    return UNNAMED_PHOTO


def photo_taken_on(image_bytes: bytes) -> str | None:
    """The camera's own date (EXIF DateTimeOriginal), kept before the upload is re-encoded.
    Only the date is kept; GPS and other EXIF are still discarded."""
    try:
        with Image.open(io.BytesIO(image_bytes)) as source:
            exif = source.getexif()
            value = exif.get_ifd(0x8769).get(0x9003) or exif.get_ifd(0x8769).get(0x9004) or exif.get(0x0132)
        taken = datetime.strptime(str(value).strip()[:10], "%Y:%m:%d")
    except (OSError, ValueError, TypeError, SyntaxError):
        return None
    return taken.strftime("%Y-%m-%d") if 1850 <= taken.year <= datetime.now().year + 1 else None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _media_lock_for(directory: Path):
    """Share image-operation ownership across request-local store instances.

    The web entrypoint's data lease already excludes another server process.
    This lock covers its concurrent request threads, including lazy image
    generation, without holding a SQLite write transaction during image work.
    """
    key = directory.resolve()
    with _MEDIA_LOCKS_GUARD:
        lock = _MEDIA_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _MEDIA_LOCKS[key] = lock
        return lock


def decode_upload(image_bytes: bytes) -> Image.Image:
    """Decode an uploaded JPG/PNG/WebP upright as RGB; reject bombs and other formats."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(image_bytes)) as source:
                if source.format not in {"JPEG", "PNG", "WEBP"}:
                    raise ValueError("請使用 JPG、PNG 或 WebP 照片。")
                if source.width * source.height > MAX_IMAGE_PIXELS:
                    raise ValueError("照片解析度過大，請先縮小。")
                source.load()
                return ImageOps.exif_transpose(source).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ValueError("無法讀取這張照片，請換一個圖片檔案。") from exc


def public_sources(result) -> list[dict]:
    """Keep numbered retrieval metadata, not passages or model-invented URLs."""
    output = []
    for index, source in enumerate(getattr(result, "sources", ()) or (), start=1):
        chunk = source.chunk
        url = chunk.source_url if isinstance(chunk.source_url, str) else ""
        try:
            parsed = urlsplit(url)
            valid = (parsed.scheme in {"http", "https"} and parsed.hostname
                     and parsed.username is None and parsed.password is None
                     and "\\" not in url
                     and not any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url))
        except ValueError:
            valid = False
        output.append({
            "index": index, "source_id": chunk.source_id, "chunk_id": chunk.chunk_id,
            "title": chunk.title, "organization": chunk.organization,
            "section": chunk.section, "revision_date": chunk.revision_date,
            "url": url if valid else "",
        })
    return output


def decode_exchange(row: dict, *, general: bool = False) -> dict:
    result = {**row, "sources": json.loads(row["sources"])}
    if general:
        result["photo_id"] = None
    return result


class PhotoStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.media_dir = self.data_dir / "photos"
        self.db_path = self.data_dir / "memory.db"
        self.media_lock = _media_lock_for(self.data_dir)

    def initialize(self) -> None:
        self.media_dir.mkdir(parents=True, exist_ok=True)
        MemoryStore(self.db_path).initialize()
        connection = self.connect()
        try:
            with connection:
                connection.executescript(SCHEMA)
                # Additive migration only: retain all existing album records.
                columns = {row["name"] for row in connection.execute("PRAGMA table_info(album_exchanges)")}
                if "route" not in columns:
                    connection.execute("ALTER TABLE album_exchanges ADD COLUMN route TEXT")
                if "sources" not in columns:
                    connection.execute("ALTER TABLE album_exchanges ADD COLUMN sources TEXT NOT NULL DEFAULT '[]'")
                photo_columns = {row["name"] for row in connection.execute("PRAGMA table_info(album_photos)")}
                if "rotation" not in photo_columns:
                    connection.execute("ALTER TABLE album_photos ADD COLUMN rotation INTEGER NOT NULL DEFAULT 0")
                if "taken_on" not in photo_columns:
                    connection.execute("ALTER TABLE album_photos ADD COLUMN taken_on TEXT")
                if "visual_description" not in photo_columns:
                    connection.execute("ALTER TABLE album_photos ADD COLUMN visual_description TEXT NOT NULL DEFAULT ''")
        finally:
            connection.close()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        # sqlite3's context manager commits but does not close. The small
        # wrapper below owns the connection on every request.
        return connection

    def _query(self, sql: str, args: tuple = ()) -> list[dict]:
        connection = self.connect()
        try:
            return [dict(row) for row in connection.execute(sql, args).fetchall()]
        finally:
            connection.close()

    def get(self, photo_id: str) -> dict:
        rows = self._query("SELECT * FROM album_photos WHERE id = ?", (photo_id,))
        if not rows:
            raise KeyError("找不到這張照片。")
        return {**rows[0], **self._derived(rows[0])}

    def _derived(self, row: dict) -> dict:
        photo_id, rotation = row["id"], row.get("rotation") or 0
        # A turned photo gets new copy URLs, so the browser never shows the old orientation.
        version = f"?v={rotation}-{int(datetime.fromisoformat(row['updated_at']).timestamp() * 1000)}" if rotation else ""
        # Shown size (after any turn), so the coverflow can give each photo its own proportions.
        try:
            with Image.open(self.media_dir / f"{photo_id}.jpg") as image:   # reads the header only
                width, height = image.size
        except (OSError, ValueError):
            width = height = None
        if rotation in (90, 270):
            width, height = height, width
        return {"image_url": f"/photos/{photo_id}.jpg", "thumb_url": f"/thumbs/{photo_id}.jpg{version}",
                "display_url": f"/display/{photo_id}.jpg{version}", "display_title": display_title(row),
                "date_label": taken_label(row.get("taken_on")) or (row.get("period") or "").strip(),
                "width": width, "height": height}

    def image_path(self, photo_id: str) -> Path:
        self.get(photo_id)
        if len(photo_id) != 32 or any(c not in "0123456789abcdef" for c in photo_id):
            raise KeyError("找不到這張照片。")
        return self.media_dir / f"{photo_id}.jpg"

    def thumb_path(self, photo_id: str) -> Path:
        return self._derivative_path(photo_id, "thumb")

    def display_path(self, photo_id: str) -> Path:
        return self._derivative_path(photo_id, "display")

    def _derivative_path(self, photo_id: str, kind: str) -> Path:
        with self.media_lock:
            source = self.image_path(photo_id)
            destination = self.media_dir / f"{photo_id}.{kind}.jpg"
            if not destination.is_file():
                # Keep first-view copies in the same order as rotations/deletes.
                with Image.open(source) as image:
                    self._write_derivative(self._turned(image, self.get(photo_id).get("rotation") or 0), photo_id, kind)
            return destination

    @staticmethod
    def _turned(image: Image.Image, rotation: int) -> Image.Image:
        return image.transpose(ROTATIONS[rotation]) if ROTATIONS.get(rotation) else image

    def _write_derivative(self, image: Image.Image, photo_id: str, kind: str) -> None:
        # Shrinks ``image`` in place. A unique temporary name keeps two first
        # views of the same old photo from writing over each other.
        temporary = self.media_dir / f"{photo_id}.{uuid.uuid4().hex}.partial"
        try:
            image.thumbnail(DERIVATIVES[kind])
            image.convert("RGB").save(temporary, format="JPEG", quality=82 if kind == "thumb" else 86)
            os.replace(temporary, self.media_dir / f"{photo_id}.{kind}.jpg")
        finally:
            temporary.unlink(missing_ok=True)

    def list(self) -> list[dict]:
        rows = self._query(
            "SELECT p.*, (SELECT COUNT(*) FROM album_stories s WHERE s.photo_id=p.id) AS story_count "
            "FROM album_photos p ORDER BY p.created_at DESC, p.id"
        )
        return [{**row, **self._derived(row)} for row in rows]

    def _uploaded_request(self, request_id: str, input_hash: str, *, connection=None) -> dict | None:
        if connection is None:
            rows = self._query("SELECT * FROM album_photo_requests WHERE request_id=?", (request_id,))
            row = rows[0] if rows else None
        else:
            row = connection.execute("SELECT * FROM album_photo_requests WHERE request_id=?", (request_id,)).fetchone()
        if row is None:
            return None
        if row["input_hash"] != input_hash:
            raise ValueError("這個照片操作識別碼已用於不同內容，請建立新的操作。")
        return self.get(row["photo_id"])

    def add(self, image_bytes: bytes, values: dict, *, request_id: str | None = None) -> dict:
        fields = metadata(values)
        description = reviewed_description(values)
        if not image_bytes or len(image_bytes) > MAX_IMAGE_BYTES:
            raise ValueError("照片不可為空，大小上限為 8 MB。")
        input_hash = ""
        if request_id is not None:
            if not isinstance(request_id, str) or not 8 <= len(request_id) <= 100 or "\x00" in request_id or not request_id.strip():
                raise ValueError("照片操作識別碼不正確。")
            hash_fields = {**fields, **({"visual_description": description} if description else {})}
            payload = json.dumps({"fields": hash_fields, "image_sha256": hashlib.sha256(image_bytes).hexdigest()},
                                 ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            input_hash = hashlib.sha256(payload.encode()).hexdigest()
            cached = self._uploaded_request(request_id, input_hash)
            if cached is not None:
                return cached
        image = decode_upload(image_bytes)
        image.thumbnail((4096, 4096))
        photo_id = uuid.uuid4().hex
        destination = self.media_dir / f"{photo_id}.jpg"
        temporary = destination.with_suffix(".partial")
        connection = self.connect()
        try:
            with connection:
                # Serialize writers and recheck after decoding: two retries
                # may both have missed the optimistic read above.
                connection.execute("BEGIN IMMEDIATE")
                if request_id is not None:
                    cached = self._uploaded_request(request_id, input_hash, connection=connection)
                    if cached is not None:
                        return cached
                # Re-encoding strips EXIF (including GPS) and ignores the supplied
                # filename. Never serve arbitrary upload bytes as HTML/SVG.
                image.save(temporary, format="JPEG", quality=90)
                os.replace(temporary, destination)
                # Largest first: each derivative shrinks the same image in place.
                self._write_derivative(image, photo_id, "display")
                self._write_derivative(image, photo_id, "thumb")
                stamp = now_iso()
                connection.execute(
                    "INSERT INTO album_photos (id,title,people,place,period,notes,created_at,updated_at,taken_on,visual_description) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (photo_id, *fields.values(), stamp, stamp, photo_taken_on(image_bytes), description),
                )
                if request_id is not None:
                    connection.execute("INSERT INTO album_photo_requests VALUES (?,?,?)", (request_id, input_hash, photo_id))
        except BaseException:
            destination.unlink(missing_ok=True)
            temporary.unlink(missing_ok=True)
            for kind in DERIVATIVES:
                (self.media_dir / f"{photo_id}.{kind}.jpg").unlink(missing_ok=True)
            raise
        finally:
            connection.close()
        return self.get(photo_id)

    def update(self, photo_id: str, values: dict) -> dict:
        with self.media_lock:
            return self._update(photo_id, values)

    def _update(self, photo_id: str, values: dict) -> dict:
        current = self.get(photo_id)
        fields = metadata(values)
        description = reviewed_description(values, current.get("visual_description", ""))
        has_description = "visual_description" in values
        versioned = has_description or "expected_updated_at" in values
        expected = values.get("expected_updated_at", values.get("description_expected_updated_at"))
        if versioned and (expected != current["updated_at"] or (
                has_description and "description_expected_updated_at" in values
                and values["description_expected_updated_at"] != expected)):
            from .vision import PhotoDescriptionConflict
            raise PhotoDescriptionConflict("照片資訊已變更，請讀取最新資料、保留草稿並重新核對；目前尚未儲存。")
        before = current.get("rotation") or 0
        # Older pages send no rotation; that keeps the current one.
        rotation = values.get("rotation", before)
        if type(rotation) is not int or rotation not in ROTATIONS:
            raise ValueError("照片方向只能轉 90 度的倍數。")
        connection = self.connect()
        try:
            with connection:
                cursor = connection.execute(
                    "UPDATE album_photos SET title=?, people=?, place=?, period=?, notes=?, rotation=?, updated_at=?, "
                    "visual_description=COALESCE(?,visual_description) WHERE id=?" + (" AND updated_at=?" if versioned else ""),
                    (*fields.values(), rotation, now_iso(), description if has_description else None,
                     photo_id, *((current["updated_at"],) if versioned else ())),
                )
                if cursor.rowcount != 1:
                    from .vision import PhotoDescriptionConflict
                    raise PhotoDescriptionConflict("照片資訊已變更或已刪除，請讀取最新資料並保留草稿；目前尚未儲存。")
        finally:
            connection.close()
        if rotation != before:
            # Only the copies the page shows are turned; the original stays as uploaded.
            try:
                with Image.open(self.image_path(photo_id)) as image:
                    turned = self._turned(image, rotation)
                    self._write_derivative(turned, photo_id, "display")
                    self._write_derivative(turned, photo_id, "thumb")
            except Exception:
                # The new rotation is stored; missing copies are remade on next view.
                for kind in DERIVATIVES:
                    (self.media_dir / f"{photo_id}.{kind}.jpg").unlink(missing_ok=True)
        return self.get(photo_id)

    def delete(self, photo_id: str) -> dict:
        """Remove a photo with its conversations, saved stories and image files.

        Long-term memories the person shared about it stay: they are what the
        person said, managed under 「VoCare 記得的事」. Only their link to this
        photo goes, and turns still waiting for extraction forget it. Photo IDs
        are random and never reused, so a link written later by a running
        extraction can never attach to another photo.
        """
        with self.media_lock:
            return self._delete(photo_id)

    def _delete(self, photo_id: str) -> dict:
        self.image_path(photo_id)   # KeyError for unknown or malformed IDs
        connection = self.connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                exchanges = connection.execute("DELETE FROM album_exchanges WHERE photo_id=?", (photo_id,)).rowcount
                stories = connection.execute("DELETE FROM album_stories WHERE photo_id=?", (photo_id,)).rowcount
                connection.execute("DELETE FROM album_photo_requests WHERE photo_id=?", (photo_id,))
                connection.execute("DELETE FROM memory_photo_links WHERE photo_id=?", (photo_id,))
                connection.execute("UPDATE memory_outbox SET photo_id=NULL WHERE photo_id=?", (photo_id,))
                if not connection.execute("DELETE FROM album_photos WHERE id=?", (photo_id,)).rowcount:
                    raise KeyError("找不到這張照片。")
        finally:
            connection.close()
        for name in (f"{photo_id}.jpg", *(f"{photo_id}.{kind}.jpg" for kind in DERIVATIVES)):
            (self.media_dir / name).unlink(missing_ok=True)
        return {"deleted": photo_id, "exchanges": exchanges, "stories": stories}

    def delete_story(self, photo_id: str, story_id: str) -> dict:
        """Remove one saved story; the photo and its conversation stay."""
        self.get(photo_id)
        connection = self.connect()
        try:
            with connection:
                if not connection.execute("DELETE FROM album_stories WHERE id=? AND photo_id=?", (story_id, photo_id)).rowcount:
                    raise KeyError("找不到這段故事。")
        finally:
            connection.close()
        return {"deleted": story_id}

    def detail(self, photo_id: str) -> dict:
        photo = self.get(photo_id)
        exchanges = [decode_exchange(row) for row in self._query("SELECT * FROM album_exchanges WHERE photo_id=? ORDER BY rowid", (photo_id,))]
        stories = self._query("SELECT * FROM album_stories WHERE photo_id=? ORDER BY rowid DESC", (photo_id,))
        saved = set()
        for story in stories:
            story["turn_ids"] = json.loads(story["turn_ids"])
            saved.update(story["turn_ids"])
        for exchange in exchanges:
            exchange["saved"] = exchange["id"] in saved
        return {"photo": photo, "exchanges": exchanges, "stories": stories}

    def story_library(self, *, cursor: str = "", limit: int = 20) -> dict:
        """Bound the number of stories, including when one photo has many.

        Insert order is stable even when clocks move. A pinned head identity
        prevents a deleted highest SQLite rowid being reused by a new story.
        """
        if not isinstance(cursor, str) or type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("故事分頁不正確。")
        page = decode_cursor(cursor, {"v", "max", "before", "head"}) if cursor else None
        if page and (type(page["v"]) is not int or page["v"] != 1
                     or any(type(page[key]) is not int for key in ("max", "before"))
                     or not 1 <= page["before"] <= page["max"] < 2**63
                     or not isinstance(page["head"], str) or not 1 <= len(page["head"]) <= 100):
            raise ValueError("故事分頁已失效，請重新整理故事清單。")
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            head = connection.execute("SELECT rowid,id FROM album_stories ORDER BY rowid DESC LIMIT 1").fetchone()
            watermark = page["max"] if page else head["rowid"] if head else 0
            head_id = page["head"] if page else head["id"] if head else ""
            if page and not connection.execute("SELECT 1 FROM album_stories WHERE rowid=? AND id=?", (watermark,head_id)).fetchone():
                raise ValueError("故事清單已變更，請重新整理後繼續。")
            count = connection.execute("SELECT COUNT(*),COUNT(DISTINCT photo_id) FROM album_stories WHERE rowid<=?", (watermark,)).fetchone()
            rows = [dict(row) for row in connection.execute(
                "SELECT s.rowid AS story_rowid,s.id AS story_id,s.title AS story_title,s.content AS story_content, "
                "s.created_at AS story_created_at,p.* FROM album_stories s JOIN album_photos p ON p.id=s.photo_id "
                "WHERE s.rowid<=? AND s.rowid<? ORDER BY s.rowid DESC LIMIT ?",
                (watermark, page["before"] if page else watermark+1, limit+1),
            )]
        finally:
            connection.close()
        next_cursor = encode_cursor({"v":1,"max":watermark,"before":rows[limit-1]["story_rowid"],"head":head_id}) if len(rows)>limit else None
        groups: dict[str, dict] = {}
        for row in rows[:limit]:
            if row["id"] not in groups:
                derived = self._derived(row)
                groups[row["id"]] = {"photo": {"id": row["id"], "display_title": derived["display_title"],
                                               "date_label": derived["date_label"], "thumb_url": derived["thumb_url"]},
                                     "stories": []}
            groups[row["id"]]["stories"].append({"id": row["story_id"], "title": row["story_title"],
                                                 "content": row["story_content"], "created_at": row["story_created_at"]})
        return {"groups":list(groups.values()), "story_count":count[0], "photo_count":count[1],
                "next_cursor":next_cursor, "limit":limit}

    def context(self, photo_id: str) -> PhotoContext:
        photo = self.get(photo_id)
        stories, remaining = [], 6000
        for story in self._query("SELECT content FROM album_stories WHERE photo_id=? ORDER BY rowid DESC", (photo_id,)):
            if len(story["content"]) <= remaining:
                stories.append(story["content"])
                remaining -= len(story["content"])
            if len(stories) == 3:
                break
        fields = {key: photo[key] for key in FIELDS}
        # A camera file name tells the model nothing and must not be read back to the person.
        if looks_like_filename(fields["title"]):
            fields["title"] = ""
        return PhotoContext(photo_id=photo_id, **fields, stories=tuple(stories),
                            visual_description=photo.get("visual_description", ""), updated_at=photo["updated_at"])

    def history(self, photo_id: str) -> list[dict[str, str]]:
        exchanges = self._query(
            "SELECT * FROM album_exchanges WHERE photo_id=? AND status!='blocked_by_safety' ORDER BY rowid DESC LIMIT 6",
            (photo_id,),
        )
        return [message for row in reversed(exchanges) for message in (
            {"role": "user", "content": row["user_text"]},
            {"role": "assistant", "content": row["assistant_text"]},
        )]

    def cached(self, request_id: str) -> dict | None:
        rows = self._query("SELECT * FROM album_exchanges WHERE request_id=?", (request_id,))
        if rows:
            return decode_exchange(rows[0])
        rows = self._query("SELECT * FROM companion_exchanges WHERE request_id=?", (request_id,))
        return decode_exchange(rows[0], general=True) if rows else None

    def general_detail(self) -> dict:
        return {"exchanges": [decode_exchange(row, general=True) for row in
                self._query("SELECT * FROM companion_exchanges ORDER BY rowid")]}

    def conversation_page(self, photo_id: str | None = None, *, before: str = "", after: str = "", until: str = "") -> dict:
        """50 UI turns, not model context. IDs resolve rowids anew (also after VACUUM).

        Backwards pages ignore new appends. Forward refreshes pin their upper
        boundary on the first read, so busy writers cannot prolong a refresh.
        Cursors are scoped record IDs, not authorization credentials.
        """
        if (before and (after or until)) or (until and not after):
            raise ValueError("對話分頁參數不正確。")
        for cursor in (before, after, until):
            if not isinstance(cursor, str) or (cursor and not re.fullmatch(r"[0-9a-f]{32}", cursor)):
                raise ValueError("對話分頁識別碼不正確。")
        table = "album_exchanges" if photo_id is not None else "companion_exchanges"
        scope, args = ("photo_id=?", [photo_id]) if photo_id is not None else ("1=1", [])
        connection = self.connect()
        try:
            connection.execute("BEGIN")
            # One read snapshot for metadata, cursor boundaries and the page.
            result = {}
            if photo_id is not None:
                row = connection.execute("SELECT * FROM album_photos WHERE id=?", (photo_id,)).fetchone()
                if row is None:
                    raise KeyError("找不到這張照片。")
                result["photo"] = {**dict(row), **self._derived(dict(row))}
                stories = [dict(row) for row in connection.execute(
                    "SELECT * FROM album_stories WHERE photo_id=? ORDER BY rowid DESC", (photo_id,))]
                for story in stories:
                    story["turn_ids"] = json.loads(story["turn_ids"])
                result["stories"] = stories

            def boundary(cursor):
                row = connection.execute(f"SELECT rowid FROM {table} WHERE {scope} AND id=?", (*args, cursor)).fetchone()
                if row is None:
                    raise ValueError("找不到這個對話分頁，請重新開啟對話。")
                return row[0]

            newest = connection.execute(f"SELECT id,rowid FROM {table} WHERE {scope} ORDER BY rowid DESC LIMIT 1", args).fetchone()
            upper_id = until or (newest["id"] if newest else "")
            predicates, values = [scope], list(args)
            if after:
                lower = boundary(after)
                upper = boundary(upper_id)
                if lower > upper:
                    raise ValueError("對話分頁順序不正確。")
                predicates += ["rowid>?", "rowid<=?"]
                values += [lower, upper]
            elif before:
                predicates.append("rowid<?")
                values.append(boundary(before))
            order = "ASC" if after else "DESC"
            rows = connection.execute(f"SELECT * FROM {table} WHERE {' AND '.join(predicates)} ORDER BY rowid {order} LIMIT 51", values).fetchall()
            more, rows = len(rows) > 50, rows[:50]
            if not after:
                rows = list(reversed(rows))
            exchanges = [decode_exchange(dict(row), general=photo_id is None) for row in rows]
            if photo_id is not None:
                saved = {turn for story in result["stories"] for turn in story["turn_ids"]}
                for exchange in exchanges:
                    exchange["saved"] = exchange["id"] in saved
            latest = (exchanges[-1]["id"] if exchanges else after) if after else upper_id
            result.update(exchanges=exchanges, history={
                "has_more": more,
                "next_cursor": (exchanges[-1 if after else 0]["id"] if more else None),
                "latest_cursor": latest or None, "until": upper_id or None,
            })
            return result
        finally:
            connection.close()

    def general_history(self) -> list[dict[str, str]]:
        rows = self._query("SELECT * FROM companion_exchanges WHERE status!='blocked_by_safety' ORDER BY rowid DESC LIMIT 6")
        return [message for row in reversed(rows) for message in (
            {"role": "user", "content": row["user_text"]},
            {"role": "assistant", "content": row["assistant_text"]},
        )]

    def record(self, photo_id: str | None, text: str, request_id: str, result, *, enqueue_memory: bool = False,
               expected_photo_updated_at: str | None = None) -> dict:
        exchange_id = uuid.uuid4().hex
        digest = hashlib.sha256(text.encode()).hexdigest()
        values = (exchange_id, request_id,
                  "" if result.status == "blocked_by_safety" else text,
                  result.text, result.spoken_text, result.status, now_iso(), digest,
                  getattr(result, "route", None), json.dumps(public_sources(result), ensure_ascii=False))
        connection = self.connect()
        try:
            with connection:
                # One idempotency namespace across general and photo modes,
                # also safe if two in-process writers race at commit time.
                connection.execute("BEGIN IMMEDIATE")
                existing = self.cached(request_id)
                if existing:
                    if existing["photo_id"] != photo_id or existing["input_hash"] != digest:
                        raise ValueError("這個對話識別碼已經用於其他訊息。")
                    return existing
                if expected_photo_updated_at is not None:
                    photo = connection.execute("SELECT updated_at FROM album_photos WHERE id=?", (photo_id,)).fetchone()
                    if photo is None:
                        raise KeyError("找不到這張照片。")
                    if photo["updated_at"] != expected_photo_updated_at:
                        from .vision import PhotoDescriptionConflict
                        raise PhotoDescriptionConflict("照片背景已在回覆期間更新，剛才的回覆尚未保存；請再傳送一次訊息。")
                if photo_id is None:
                    connection.execute(
                        "INSERT INTO companion_exchanges (id,request_id,user_text,assistant_text,spoken_text,status,created_at,input_hash,route,sources) VALUES (?,?,?,?,?,?,?,?,?,?)", values,
                    )
                else:
                    connection.execute(
                        "INSERT INTO album_exchanges (id,request_id,photo_id,user_text,assistant_text,spoken_text,status,created_at,input_hash,route,sources) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (*values[:2], photo_id, *values[2:]),
                    )
                if enqueue_memory and result.status == "completed":
                    from app.agent.executor import reminder_memory_link
                    from types import SimpleNamespace
                    link = reminder_memory_link(SimpleNamespace(tool_result=getattr(result, "tool_result", None)))
                    MemoryStore(self.db_path).enqueue_turn(text, result.text, turn_id=request_id,
                        observed_at=datetime.fromisoformat(values[6]), photo_id=photo_id,
                        connection=connection, **link)
        finally:
            connection.close()
        return self.cached(request_id)

    def exchange(self, exchange_id: str) -> dict:
        rows = self._query("SELECT * FROM album_exchanges WHERE id=?", (exchange_id,))
        if rows:
            return decode_exchange(rows[0])
        rows = self._query("SELECT * FROM companion_exchanges WHERE id=?", (exchange_id,))
        if not rows:
            raise KeyError("找不到這段對話。")
        return decode_exchange(rows[0], general=True)

    def save_story(self, photo_id: str, turn_ids: list[str], title: str) -> dict:
        photo = self.get(photo_id)
        if not isinstance(turn_ids, list) or not 1 <= len(turn_ids) <= 20 or any(not isinstance(x, str) for x in turn_ids):
            raise ValueError("請選擇要保存的故事段落。")
        if not isinstance(title, str) or len(title) > 120:
            raise ValueError("故事標題最多 120 字。")
        wanted = set(turn_ids)
        selected = self._query(
            f"SELECT id,user_text FROM album_exchanges WHERE photo_id=? AND status='completed' AND id IN ({','.join('?' for _ in wanted)}) ORDER BY rowid",
            (photo_id, *wanted),
        )
        if len(selected) != len(wanted):
            raise ValueError("只能保存這張照片中已完成對話的本人原話。")
        content = "\n\n".join(row["user_text"] for row in selected)
        if len(content) > 6000:
            raise ValueError("這段故事較長，請分成幾段保存（每段最多 6000 字）。")
        canonical = json.dumps([row["id"] for row in selected])
        story_id = hashlib.sha256(f"{photo_id}:{canonical}".encode()).hexdigest()[:32]
        connection = self.connect()
        try:
            with connection:
                connection.execute(
                    "INSERT OR IGNORE INTO album_stories VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (story_id, photo_id, title.strip() or photo["title"] + "的故事", content, canonical, "user_quote", now_iso()),
                )
        finally:
            connection.close()
        story = self._query("SELECT * FROM album_stories WHERE id=? AND photo_id=?", (story_id, photo_id))[0]
        story["turn_ids"] = json.loads(story["turn_ids"])
        return story
