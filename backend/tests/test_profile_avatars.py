from __future__ import annotations

import io
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from unittest.mock import Mock, patch

from PIL import Image
from sqlalchemy import select

import app.main as main
from app.database import transaction
from app.memory_storage import DisabledMemoryStorage, LocalMemoryStorage
from app.models import ProfileAvatar
from tests import test_api as fixtures
from tests.http_client import TestClient


def image_bytes(format_name: str = "PNG", color: str = "blue", size: tuple[int, int] = (80, 50), **save_options) -> bytes:
    content = io.BytesIO()
    image = Image.new("RGB", size, color)
    exif = Image.Exif()
    exif[0x010E] = "synthetic metadata that must not survive"
    image.save(content, format_name, exif=exif, **save_options)
    return content.getvalue()


class ProfileAvatarApiTest(unittest.TestCase):
    setUpClass = classmethod(fixtures.VoCareApiTest.setUpClass.__func__)
    tearDownClass = classmethod(fixtures.VoCareApiTest.tearDownClass.__func__)
    setUp = fixtures.VoCareApiTest.setUp

    def register(self, client, role: str, suffix: str):
        payload = {
            "name": f"合成{suffix}",
            "email": f"avatar-{suffix}@example.com",
            "password": "SyntheticPassword123!",
        }
        if role == "family":
            payload["relationship_label"] = "家人"
        result = client.post(f"/api/v1/auth/register/{role}", json=payload).json()
        return result, {"Authorization": "Bearer " + result["access_token"]}

    def test_private_avatar_upload_replace_read_delete_and_permissions(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(main, "memory_storage", LocalMemoryStorage(directory)), TestClient(main.app) as client:
            senior, senior_headers = self.register(client, "senior", "senior")
            family, family_headers = self.register(client, "family", "family")
            stranger, stranger_headers = self.register(client, "family", "stranger")
            sid = senior["user"]["profile_id"]
            fid = family["user"]["profile_id"]
            client.post("/api/v1/family-links", headers=senior_headers, json={"senior_id": sid, "family_member_id": fid})

            assert client.get("/api/v1/me/avatar", headers=senior_headers).json()["has_avatar"] is False
            invalid = client.put("/api/v1/me/avatar", headers={**senior_headers, "Content-Type": "image/png"}, content=image_bytes("JPEG"))
            assert invalid.status_code == 422
            assert client.put("/api/v1/me/avatar", headers={**senior_headers, "Content-Type": "text/plain"}, content=b"not-image").status_code == 415
            oversized = b"x" * (8 * 1024 * 1024 + 1)
            for content in (oversized, iter((oversized[:4 * 1024 * 1024], oversized[4 * 1024 * 1024:]))):
                oversized_bytes = client.put(
                    "/api/v1/me/avatar",
                    headers={**senior_headers, "Content-Type": "image/png"},
                    content=content,
                )
                assert oversized_bytes.status_code == 413
                assert "8 MiB" in oversized_bytes.json()["detail"]
            oversized_pixels = client.put(
                "/api/v1/me/avatar",
                headers={**senior_headers, "Content-Type": "image/png"},
                content=image_bytes("PNG", "blue", (4001, 4000)),
            )
            assert oversized_pixels.status_code == 422

            larger_png = image_bytes("PNG", "blue", (2200, 1100), compress_level=0)
            assert 3 * 1024 * 1024 < len(larger_png) < 8 * 1024 * 1024
            first = client.put("/api/v1/me/avatar", headers={**senior_headers, "Content-Type": "image/png"}, content=larger_png)
            assert first.status_code == 200 and first.json()["has_avatar"] is True
            with transaction(self.session_factory) as db:
                record = db.get(ProfileAvatar, senior["user"]["account_id"])
                first_key = record.storage_key
                assert record.width == 512 and record.height == 256
            first_path = main.memory_storage._path(first_key)
            assert first_path.exists()
            downloaded = client.get("/api/v1/me/avatar/image", headers=senior_headers)
            assert downloaded.status_code == 200
            assert downloaded.headers["cache-control"] == "private, no-store"
            assert downloaded.headers["x-content-type-options"] == "nosniff"
            with Image.open(io.BytesIO(downloaded.content)) as decoded:
                assert not decoded.getexif()

            replacement = client.put("/api/v1/me/avatar", headers={**senior_headers, "Content-Type": "image/webp"}, content=image_bytes("WEBP", "green"))
            assert replacement.status_code == 200
            with transaction(self.session_factory) as db:
                second_key = db.get(ProfileAvatar, senior["user"]["account_id"]).storage_key
            assert second_key != first_key and not first_path.exists()
            assert main.memory_storage._path(second_key).exists()

            family_upload = client.put("/api/v1/me/avatar", headers={**family_headers, "Content-Type": "image/jpeg"}, content=image_bytes("JPEG", "purple", (4032, 3024)))
            assert family_upload.status_code == 200
            listed = client.get(f"/api/v1/seniors/{sid}/family-avatars", headers=senior_headers)
            assert listed.status_code == 200
            assert listed.json() == [{"family_member_id": fid, "has_avatar": True}]
            assert client.get(f"/api/v1/seniors/{sid}/family-avatars/{fid}/image", headers=senior_headers).status_code == 200
            assert client.get(f"/api/v1/seniors/{sid}/family-avatars/{fid}/image", headers=family_headers).status_code == 403
            assert client.get(f"/api/v1/seniors/{sid}/family-avatars/{fid}/image", headers=stranger_headers).status_code == 403
            assert client.get(f"/api/v1/seniors/{sid}/avatar/image", headers=family_headers).status_code == 200
            assert client.get(f"/api/v1/seniors/{sid}/avatar/image", headers=stranger_headers).status_code == 403

            removed = client.delete("/api/v1/me/avatar", headers=senior_headers)
            assert removed.status_code == 204
            assert client.get("/api/v1/me/avatar", headers=senior_headers).json()["has_avatar"] is False
            assert client.get("/api/v1/me/avatar/image", headers=senior_headers).status_code == 404
            assert not main.memory_storage._path(second_key).exists()

    def test_storage_and_database_failures_do_not_replace_a_valid_avatar(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = LocalMemoryStorage(directory)
            with patch.object(main, "memory_storage", storage), TestClient(main.app) as client:
                senior, headers = self.register(client, "senior", "failures")
                payload = image_bytes()
                assert client.put("/api/v1/me/avatar", headers={**headers, "Content-Type": "image/png"}, content=payload).status_code == 200
                with transaction(self.session_factory) as db:
                    original_key = db.get(ProfileAvatar, senior["user"]["account_id"]).storage_key

                with patch.object(storage, "put_file", side_effect=RuntimeError("storage unavailable")):
                    failed = client.put("/api/v1/me/avatar", headers={**headers, "Content-Type": "image/png"}, content=payload)
                assert failed.status_code == 503
                with transaction(self.session_factory) as db:
                    assert db.get(ProfileAvatar, senior["user"]["account_id"]).storage_key == original_key
                assert storage._path(original_key).exists()

                failing_storage = Mock(available=True)
                failing_storage.put_file.return_value = None
                failing_storage.delete.return_value = None
                with patch.object(main, "memory_storage", failing_storage), patch("app.profile_avatars.transaction", side_effect=RuntimeError("database failure")):
                    response = client.put("/api/v1/me/avatar", headers={**headers, "Content-Type": "image/png"}, content=payload)
                assert response.status_code == 500
                failing_storage.delete.assert_called_once()

            with patch.object(main, "memory_storage", DisabledMemoryStorage()), TestClient(main.app) as client:
                another, another_headers = self.register(client, "senior", "disabled")
                response = client.put("/api/v1/me/avatar", headers={**another_headers, "Content-Type": "image/png"}, content=image_bytes())
                assert response.status_code == 503
                with transaction(self.session_factory) as db:
                    assert db.get(ProfileAvatar, another["user"]["account_id"]) is None

    def test_concurrent_replacements_leave_one_database_key_and_one_object(self):
        class RacingStorage(LocalMemoryStorage):
            def __init__(self, root):
                super().__init__(root)
                self.barrier = Barrier(2)
                self.guard = Lock()
                self.written: set[str] = set()

            def put_file(self, key, source, content_type):
                super().put_file(key, source, content_type)
                with self.guard:
                    self.written.add(key)
                self.barrier.wait(timeout=10)

        with tempfile.TemporaryDirectory() as directory:
            storage = RacingStorage(directory)
            with patch.object(main, "memory_storage", storage), TestClient(main.app) as client:
                senior, headers = self.register(client, "senior", "concurrent")
                endpoint = "/api/v1/me/avatar"
                payloads = [image_bytes("PNG", "red"), image_bytes("PNG", "yellow")]
                with ThreadPoolExecutor(max_workers=2) as executor:
                    responses = list(executor.map(
                        lambda payload: client.put(endpoint, headers={**headers, "Content-Type": "image/png"}, content=payload),
                        payloads,
                    ))
                assert [response.status_code for response in responses] == [200, 200]
                with transaction(self.session_factory) as db:
                    rows = list(db.scalars(select(ProfileAvatar)))
                    assert len(rows) == 1
                    winner = rows[0].storage_key
                files = [path for path in storage.root.rglob("*") if path.is_file()]
                assert files == [storage._path(winner)]
                assert winner in storage.written and len(storage.written) == 2
