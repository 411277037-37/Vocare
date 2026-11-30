"""Family contacts typed in on this computer for the 家人聯絡 page.

VoCare never dials, messages or records a call: the page hands the number to
the device's own phone, FaceTime or Messages app. Contacts are not sent to
the cloud model and are not part of the conversation memory.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata
import uuid

from PIL import Image, ImageOps

from app.memory.storage import MemoryStore
from .storage import MAX_IMAGE_BYTES, PhotoStore, decode_upload, now_iso


CONTACT_FIELDS = {"relation": ("稱呼", 20), "name": ("名字", 40), "phone": ("電話號碼", 30)}
MAX_CONTACTS = 20
AVATAR_SIZE = (512, 512)
PHONE = re.compile(r"\+?[0-9 ()\-]+")
REMEMBERED_LIMIT = 8


def _phone(value: str) -> str:
    # NFKC turns full-width digits and dashes typed with a Chinese IME into ASCII.
    value = unicodedata.normalize("NFKC", value).strip()
    if value and (not PHONE.fullmatch(value) or not 3 <= len(re.sub(r"\D", "", value)) <= 20):
        raise ValueError("電話號碼只能有數字、空格、- 和括號，開頭可以加 +。")
    return value


def dial(phone: str) -> str:
    """The number as tel:, facetime: and sms: links expect it."""
    return ("+" if phone.startswith("+") else "") + re.sub(r"\D", "", phone)


def contact_fields(values: dict) -> dict[str, str]:
    if not isinstance(values, dict):
        raise ValueError("家人資料格式不正確。")
    result = {}
    for field, (label, limit) in CONTACT_FIELDS.items():
        value = values.get(field, "")
        if not isinstance(value, str) or any(ord(char) < 32 or ord(char) == 127 for char in value):
            raise ValueError(f"{label}格式不正確。")
        value = value.strip()
        if len(value) > limit:
            raise ValueError(f"{label}最多 {limit} 個字。")
        result[field] = value
    if not result["relation"]:
        raise ValueError("請填上怎麼稱呼這位家人，例如「女兒」。")
    result["phone"] = _phone(result["phone"])
    return result


def _valid_id(contact_id: str) -> str:
    if not isinstance(contact_id, str) or len(contact_id) != 32 or any(c not in "0123456789abcdef" for c in contact_id):
        raise KeyError("找不到這位家人。")
    return contact_id


def _plain(content: str) -> str:
    # Stored as 「使用者的女兒名叫雅婷」; read back to the person as 「女兒名叫雅婷」.
    return content.strip().removeprefix("使用者的").replace("使用者", "你") or content


def remembered_family(store: PhotoStore, *, now: datetime | None = None) -> list[dict]:
    """Relationship memories kept from conversation. Read-only; never become contacts."""
    rows = MemoryStore(store.db_path).retrieve_active(now=now)
    return [{"id": row["id"], "content": _plain(row["content"])}
            for row in rows if row["type"] == "relationship"][:REMEMBERED_LIMIT]


class ContactStore:
    def __init__(self, store: PhotoStore):
        self.store = store
        self.media_dir = store.data_dir / "contacts"

    def _public(self, row: dict) -> dict:
        # The version query makes the browser fetch a replaced photo at once.
        version = int(datetime.fromisoformat(row["updated_at"]).timestamp() * 1000)
        return {
            "id": row["id"], "relation": row["relation"], "name": row["name"],
            "phone": row["phone"], "dial": dial(row["phone"]) if row["phone"] else "",
            "photo_url": f"/contacts/{row['id']}.jpg?v={version}" if row["has_photo"] else "",
            "created_at": row["created_at"], "updated_at": row["updated_at"],
        }

    def list(self) -> list[dict]:
        return [self._public(row) for row in self.store._query("SELECT * FROM family_contacts ORDER BY created_at, rowid")]

    def get(self, contact_id: str) -> dict:
        rows = self.store._query("SELECT * FROM family_contacts WHERE id=?", (_valid_id(contact_id),))
        if not rows:
            raise KeyError("找不到這位家人。")
        return self._public(rows[0])

    def photo_path(self, contact_id: str) -> Path:
        if not self.get(contact_id)["photo_url"]:
            raise KeyError("這位家人還沒有照片。")
        return self.media_dir / f"{contact_id}.jpg"

    @staticmethod
    def _avatar(image_bytes: bytes) -> Image.Image:
        if not image_bytes or len(image_bytes) > MAX_IMAGE_BYTES:
            raise ValueError("照片不可為空，大小上限為 8 MB。")
        # Square crop, a little above centre where faces usually are.
        return ImageOps.fit(decode_upload(image_bytes), AVATAR_SIZE, Image.Resampling.LANCZOS, centering=(0.5, 0.4))

    def _write_photo(self, image: Image.Image, contact_id: str) -> None:
        # Re-encoding strips EXIF (including GPS) like album photos.
        self.media_dir.mkdir(parents=True, exist_ok=True)
        temporary = self.media_dir / f"{contact_id}.{uuid.uuid4().hex}.partial"
        try:
            image.save(temporary, format="JPEG", quality=88)
            os.replace(temporary, self.media_dir / f"{contact_id}.jpg")
        finally:
            temporary.unlink(missing_ok=True)

    def add(self, values: dict, image_bytes: bytes | None = None, *, request_id: str | None = None) -> dict:
        fields = contact_fields(values)
        input_hash = None
        if request_id is not None:
            if not isinstance(request_id, str) or not 8 <= len(request_id) <= 100 or "\x00" in request_id or not request_id.strip():
                raise ValueError("家人資料的操作識別碼不正確。")
            payload = json.dumps({"fields": fields, "image_sha256": hashlib.sha256(image_bytes or b"").hexdigest()},
                                 ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            input_hash = hashlib.sha256(payload.encode()).hexdigest()
        image = self._avatar(image_bytes) if image_bytes is not None else None
        new_id = contact_id = uuid.uuid4().hex
        connection = self.store.connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                cached = request_id is not None and connection.execute(
                    "SELECT id, input_hash FROM family_contacts WHERE request_id=?", (request_id,)).fetchone()
                if cached:
                    # A retried save returns the contact it already created.
                    if cached["input_hash"] != input_hash:
                        raise ValueError("這個操作識別碼已用於不同內容，請重新送出。")
                    contact_id = cached["id"]
                else:
                    if connection.execute("SELECT COUNT(*) FROM family_contacts").fetchone()[0] >= MAX_CONTACTS:
                        raise ValueError(f"最多可以放 {MAX_CONTACTS} 位家人。")
                    if image is not None:
                        self._write_photo(image, new_id)
                    stamp = now_iso()
                    connection.execute(
                        "INSERT INTO family_contacts (id,relation,name,phone,has_photo,request_id,input_hash,created_at,updated_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?)",
                        (new_id, *fields.values(), int(image is not None), request_id, input_hash, stamp, stamp),
                    )
        except BaseException:
            (self.media_dir / f"{new_id}.jpg").unlink(missing_ok=True)
            raise
        finally:
            connection.close()
        return self.get(contact_id)

    def update(self, contact_id: str, values: dict, image_bytes: bytes | None = None, *, remove_photo: bool = False) -> dict:
        # Keep the committed metadata and its file cleanup owned together. A
        # later request must not install a new image before this removal ends.
        with self.store.media_lock:
            return self._update(contact_id, values, image_bytes, remove_photo=remove_photo)

    def _update(self, contact_id: str, values: dict, image_bytes: bytes | None = None, *, remove_photo: bool = False) -> dict:
        self.get(contact_id)
        fields = contact_fields(values)
        if type(remove_photo) is not bool:
            raise ValueError("請確認是否移除照片。")
        image = self._avatar(image_bytes) if image_bytes is not None else None
        connection = self.store.connect()
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute("SELECT has_photo FROM family_contacts WHERE id=?", (contact_id,)).fetchone()
                if row is None:
                    raise KeyError("找不到這位家人。")
                has_photo = image is not None or (bool(row["has_photo"]) and not remove_photo)
                if image is not None:
                    self._write_photo(image, contact_id)
                connection.execute(
                    "UPDATE family_contacts SET relation=?, name=?, phone=?, has_photo=?, updated_at=? WHERE id=?",
                    (*fields.values(), int(has_photo), now_iso(), contact_id),
                )
        finally:
            connection.close()
        if not has_photo:
            (self.media_dir / f"{contact_id}.jpg").unlink(missing_ok=True)
        return self.get(contact_id)

    def delete(self, contact_id: str) -> None:
        with self.store.media_lock:
            self._delete(contact_id)

    def _delete(self, contact_id: str) -> None:
        _valid_id(contact_id)
        connection = self.store.connect()
        try:
            with connection:
                if not connection.execute("DELETE FROM family_contacts WHERE id=?", (contact_id,)).rowcount:
                    raise KeyError("找不到這位家人。")
        finally:
            connection.close()
        (self.media_dir / f"{contact_id}.jpg").unlink(missing_ok=True)
