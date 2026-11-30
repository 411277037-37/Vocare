"""家人聯絡: local contacts, call links and remembered family; no cloud/models."""

import base64
import io
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from app.reminiscence.contacts import MAX_CONTACTS, ContactStore, contact_fields, dial, remembered_family
from app.reminiscence.storage import PhotoStore
from tests.test_reminiscence import handler


def image_bytes(size=(300, 200)):
    output = io.BytesIO()
    image = Image.new("RGB", size, "#a3b798")
    exif = Image.Exif()
    exif[270] = "private caption"
    image.save(output, format="JPEG", exif=exif)
    return output.getvalue()


@pytest.fixture
def album(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    return store


@pytest.fixture
def contacts(album):
    return ContactStore(album)


def test_fields_normalise_phone_typed_with_a_chinese_ime():
    fields = contact_fields({"relation": " 女兒 ", "name": "雅婷", "phone": "０９１２－３４５－６７８"})
    assert fields == {"relation": "女兒", "name": "雅婷", "phone": "0912-345-678"}
    assert dial("+886 (912) 345-678") == "+886912345678"
    assert contact_fields({"relation": "兒子"})["phone"] == ""


@pytest.mark.parametrize("values,message", [
    ({"relation": ""}, "怎麼稱呼"),
    ({"relation": "女兒", "phone": "call me"}, "電話號碼"),
    ({"relation": "女兒", "phone": "12"}, "電話號碼"),
    ({"relation": "女兒", "phone": "09#12"}, "電話號碼"),
    ({"relation": "女兒", "phone": "0912+345"}, "電話號碼"),
    ({"relation": "女" * 21}, "稱呼最多"),
    ({"relation": "女兒\n"}, "稱呼格式"),
    ({"relation": "女兒", "name": 5}, "名字格式"),
])
def test_fields_are_validated_before_writing(contacts, values, message):
    with pytest.raises(ValueError, match=message):
        contacts.add(values)
    assert contacts.list() == []


def test_photo_is_a_small_square_reencoded_without_exif(contacts):
    contact = contacts.add({"relation": "女兒", "phone": "0912345678"}, image_bytes((1200, 800)))
    assert contact["photo_url"].startswith(f"/contacts/{contact['id']}.jpg?v=")
    with Image.open(contacts.photo_path(contact["id"])) as stored:
        assert stored.format == "JPEG" and stored.size == (512, 512)
        assert 270 not in stored.getexif()
    assert contact["dial"] == "0912345678"


def test_invalid_photo_leaves_no_contact_or_file(contacts):
    with pytest.raises(ValueError, match="無法讀取"):
        contacts.add({"relation": "女兒"}, b"not an image")
    assert contacts.list() == []
    assert not contacts.media_dir.exists() or not any(contacts.media_dir.iterdir())


def test_retried_add_returns_the_same_person_and_reused_ids_are_rejected(contacts):
    values = {"relation": "女兒", "phone": "0912345678"}
    first = contacts.add(values, image_bytes(), request_id="contact-request-1")
    again = contacts.add(values, image_bytes(), request_id="contact-request-1")
    assert again["id"] == first["id"] and len(contacts.list()) == 1
    with pytest.raises(ValueError, match="識別碼"):
        contacts.add({**values, "phone": "0933111222"}, request_id="contact-request-1")
    assert len(contacts.list()) == 1
    assert len(list(contacts.media_dir.glob("*.jpg"))) == 1


def test_update_keeps_replaces_or_removes_the_photo(contacts):
    contact = contacts.add({"relation": "女兒"}, image_bytes())
    kept = contacts.update(contact["id"], {"relation": "大女兒", "phone": "0912 345 678"})
    assert kept["relation"] == "大女兒" and kept["phone"] == "0912 345 678" and kept["photo_url"]
    replaced = contacts.update(contact["id"], {"relation": "大女兒"}, image_bytes((90, 160)))
    assert replaced["photo_url"] != kept["photo_url"], "A new photo gets a new URL so the browser reloads it"
    removed = contacts.update(contact["id"], {"relation": "大女兒"}, remove_photo=True)
    assert removed["photo_url"] == "" and removed["phone"] == ""
    assert not (contacts.media_dir / f"{contact['id']}.jpg").exists()
    with pytest.raises(KeyError):
        contacts.photo_path(contact["id"])
    with pytest.raises(ValueError, match="移除照片"):
        contacts.update(contact["id"], {"relation": "大女兒"}, remove_photo="yes")


def test_delete_removes_the_row_and_photo_and_ignores_crafted_ids(contacts):
    contact = contacts.add({"relation": "兒子"}, image_bytes())
    for crafted in ("../memory", "", "A" * 32, "0" * 32):
        with pytest.raises(KeyError):
            contacts.delete(crafted)
    contacts.delete(contact["id"])
    assert contacts.list() == []
    assert not (contacts.media_dir / f"{contact['id']}.jpg").exists()
    with pytest.raises(KeyError):
        contacts.delete(contact["id"])
    with pytest.raises(KeyError):
        contacts.update(contact["id"], {"relation": "兒子"})


def test_contact_count_is_capped(contacts):
    for index in range(MAX_CONTACTS):
        contacts.add({"relation": f"家人{index}"})
    with pytest.raises(ValueError, match=f"最多可以放 {MAX_CONTACTS} 位"):
        contacts.add({"relation": "再一位"})


def test_remembered_family_reads_only_active_relationship_memories(album):
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    rows = [
        ("relationship", "使用者的女兒名叫雅婷，常打電話給使用者", "family", "active", None),
        ("fact", "使用者膝蓋有點痠", "health", "active", None),
        ("relationship", "使用者的兒子住在高雄", "family", "superseded", None),
        ("relationship", "使用者的姪子跟使用者借錢", "financial", "active", None),
        ("relationship", "使用者的鄰居下週來訪", "none", "active", (now - timedelta(days=1)).isoformat()),
    ]
    connection = album.connect()
    with connection:
        for kind, content, sensitive, status, expires in rows:
            connection.execute(
                "INSERT INTO memories (type,content,source_text,first_source_text,personalization,future_relevance,"
                "persistence,total_score,confidence,sensitive,status,expires_at,created_at,updated_at) "
                "VALUES (?,?,?,?,2,1,2,5,'high',?,?,?,?,?)",
                (kind, content, content, content, sensitive, status, expires, now.isoformat(), now.isoformat()))
    connection.close()
    assert [row["content"] for row in remembered_family(album)] == ["女兒名叫雅婷，常打電話給你"]
    assert ContactStore(album).list() == [], "Remembered family never become contacts by themselves"


def session(album, **headers):
    return handler({"Host": "127.0.0.1:5186", "Cookie": "AlbumSession=test-token", "X-Album-Token": "test-token",
                    "Content-Type": "application/json", **headers}, SimpleNamespace(store=album))


def post(request, path, body):
    request.path = path
    request._body = lambda: json.dumps(body).encode()
    request.do_POST()
    return request.errors[-1]


def get(request, path):
    request.path = path
    sent = []
    request._send = lambda *args, **kwargs: sent.append(args)
    request.do_GET()
    return sent[-1] if sent else request.errors[-1]


def test_http_contact_routes_use_real_store_and_confirmed_delete(album):
    request = session(album)
    status, data = post(request, "/api/contacts", {"relation": "女兒", "phone": "0912345678", "request_id": "http-contact-1",
                                                   "image_base64": base64.b64encode(image_bytes()).decode()})
    assert status == 201
    contact = data["contact"]
    status, listing = get(request, "/api/contacts")
    assert status == 200 and listing["contacts"][0]["id"] == contact["id"] and listing["remembered"] == []
    status, content, media_type = get(request, contact["photo_url"])
    assert status == 200 and media_type == "image/jpeg" and content.startswith(b"\xff\xd8")
    assert post(request, f"/api/contacts/{contact['id']}", {"relation": "大女兒", "remove_photo": True})[0] == 200
    assert post(request, "/api/contacts", {"relation": "女兒", "image_base64": "%%%"})[0] == 400
    assert post(request, f"/api/contacts/{contact['id']}/delete", {})[0] == 400, "Delete needs confirmation"
    assert ContactStore(album).list()[0]["relation"] == "大女兒"
    assert post(request, f"/api/contacts/{contact['id']}/delete", {"confirm": True}) == (200, {"deleted": contact["id"]})
    status, error = post(request, f"/api/contacts/{contact['id']}", {"relation": "女兒"})
    assert status == 404 and "家人" in error["error"]


@pytest.mark.parametrize("path", ["/api/contacts", "/contacts/" + "a" * 32 + ".jpg"])
def test_contact_routes_need_the_page_session(album, path):
    stranger = handler({"Host": "127.0.0.1:5186"}, SimpleNamespace(store=album))
    stranger.path = path
    stranger.do_GET()
    assert stranger.errors[0][0] == 403


def test_contact_writes_need_the_page_token(album):
    forged = session(album, **{"X-Album-Token": "wrong"})
    assert post(forged, "/api/contacts", {"relation": "女兒"})[0] == 403
    assert ContactStore(album).list() == []

