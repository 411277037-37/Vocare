from __future__ import annotations

import os
import unittest
import io
import tempfile
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch, Mock

from tests.http_client import TestClient
from app.database import create_database_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

import app.main as main_module
from app.models import Base
from app.schemas import AuthUser
from app.services import NotFoundError, VoCareService
from app.memory_storage import DisabledMemoryStorage, LocalMemoryStorage
from PIL import Image


TEST_DATABASE_URL = os.getenv(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://vocare_user:vocare_password@127.0.0.1:5432/vocare_test",
)
if TEST_DATABASE_URL.startswith("postgresql://"):
    TEST_DATABASE_URL = TEST_DATABASE_URL.replace(
        "postgresql://", "postgresql+psycopg://", 1
    )


class VoCareApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        database_name = make_url(TEST_DATABASE_URL).database or ""
        is_ephemeral_pglite = os.getenv("VOCARE_TEST_EPHEMERAL_PGLITE") == "1"
        if not database_name.endswith("_test") and not is_ephemeral_pglite:
            raise RuntimeError("TEST_DATABASE_URL 必須指向名稱以 _test 結尾的測試資料庫")
        # The app's own engine settings, including the UTC session timezone, so
        # the results do not depend on the test server's default timezone.
        cls.engine = create_database_engine(TEST_DATABASE_URL)
        cls.session_factory = sessionmaker(
            bind=cls.engine, autoflush=False, expire_on_commit=False
        )

    @classmethod
    def tearDownClass(cls) -> None:
        if os.getenv("VOCARE_TEST_KEEP_SCHEMA") != "1":
            Base.metadata.drop_all(cls.engine)
        cls.engine.dispose()

    def setUp(self) -> None:
        Base.metadata.drop_all(self.engine)
        Base.metadata.create_all(self.engine)
        main_module.service = VoCareService(self.session_factory)


    def test_memory_moments_api_storage_and_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(main_module, "memory_storage", LocalMemoryStorage(directory)), TestClient(main_module.app) as client:
            senior = client.post("/api/v1/auth/register/senior", json={
                "name":"相簿長者", "birth_date":None, "email":"memory-api-senior@example.com", "password":"SeniorPassword123!",
            }).json()
            family = client.post("/api/v1/auth/register/family", json={
                "name":"相簿家人", "relationship_label":"女兒", "email":"memory-api-family@example.com", "password":"FamilyPassword123!",
            }).json()
            stranger = client.post("/api/v1/auth/register/family", json={
                "name":"其他家人", "relationship_label":"家人", "email":"memory-api-stranger@example.com", "password":"FamilyPassword123!",
            }).json()
            sid, fid = senior["user"]["profile_id"], family["user"]["profile_id"]
            sh={"Authorization":"Bearer "+senior["access_token"]}; fh={"Authorization":"Bearer "+family["access_token"]}; xh={"Authorization":"Bearer "+stranger["access_token"]}
            client.post("/api/v1/family-links", headers=sh, json={"senior_id":sid,"family_member_id":fid})
            base=f"/api/v1/seniors/{sid}/memory-moments"
            assert client.get(base,headers=xh).status_code == 403
            assert client.post(base,headers=sh,json={"title":"   ","description":"","memory_date":"2026-01-01"}).status_code == 422
            created=client.post(base,headers=sh,json={"title":" 海邊 ","description":" 合照 ","memory_date":"2026-01-01"})
            assert created.status_code == 201 and created.json()["title"] == "海邊" and created.json()["image_status"] == "pending"
            mid=created.json()["id"]
            assert client.get(base,headers=sh).json() == []
            assert client.patch(f"/api/v1/memory-moments/{mid}",headers=fh,json={"title":"不允許"}).status_code == 403
            assert client.delete(f"/api/v1/memory-moments/{mid}",headers=fh).status_code == 403
            assert client.get(f"/api/v1/memory-moments/{mid}/image",headers=sh).status_code == 404
            image=io.BytesIO(); Image.new("RGB",(40,20),"blue").save(image,"JPEG",exif=Image.Exif())
            upload=client.put(f"/api/v1/memory-moments/{mid}/image",headers={**sh,"Content-Type":"image/jpeg"},content=iter([image.getvalue()]))
            assert upload.status_code == 200
            assert upload.json()["image_width"] == 40 and upload.json()["image_height"] == 20
            assert client.put(f"/api/v1/memory-moments/{mid}/image",headers={**sh,"Content-Type":"image/jpeg"},content=image.getvalue()).status_code == 409
            downloaded=client.get(f"/api/v1/memory-moments/{mid}/image",headers=fh)
            assert downloaded.status_code == 200 and downloaded.headers["content-type"] == "image/jpeg" and downloaded.headers["cache-control"] == "private"
            assert client.get(f"/api/v1/memory-moments/{mid}/image",headers=xh).status_code == 403
            assert len(client.get(base,headers=fh).json()) == 1
            own=client.post(base,headers=fh,json={"title":"家人回憶","description":"","memory_date":"2026-01-02"}).json()
            assert client.patch(f"/api/v1/memory-moments/{own['id']}",headers=fh,json={"title":"家人更新"}).status_code == 200
            assert client.delete(f"/api/v1/memory-moments/{own['id']}",headers=fh).status_code == 204
            assert client.delete(f"/api/v1/memory-moments/{mid}",headers=sh).status_code == 204
            assert client.get(f"/api/v1/memory-moments/{mid}/image",headers=sh).status_code == 404

    def test_memory_storage_disabled_and_upload_compensation(self) -> None:
        with TestClient(main_module.app) as client:
            senior=client.post("/api/v1/auth/register/senior",json={"name":"停用相簿","birth_date":None,"email":"memory-disabled@example.com","password":"SeniorPassword123!"}).json()
            sid=senior["user"]["profile_id"]; headers={"Authorization":"Bearer "+senior["access_token"]}
            base=f"/api/v1/seniors/{sid}/memory-moments"
            with patch.object(main_module,"memory_storage",DisabledMemoryStorage()):
                assert client.get(base,headers=headers).status_code == 200
                assert client.post(base,headers=headers,json={"title":"x","description":"","memory_date":"2026-01-01"}).status_code == 503
            storage=Mock(available=True)
            storage.put_file.return_value=None
            storage.delete.return_value=None
            pending=main_module.service.create_memory(AuthUser(**senior["user"]), sid, {"title":"rollback","description":"","memory_date":date(2026,1,1)})
            image=io.BytesIO(); Image.new("RGB",(2,2)).save(image,"PNG")
            with patch.object(main_module,"memory_storage",storage), patch.object(main_module.service,"mark_memory_image_ready",side_effect=RuntimeError("database failure")):
                assert client.put(f"/api/v1/memory-moments/{pending['id']}/image",headers={**headers,"Content-Type":"image/png"},content=image.getvalue()).status_code == 500
            storage.delete.assert_called_once()
            limited = main_module.service.create_memory(AuthUser(**senior["user"]), sid, {"title":"limit","description":"","memory_date":date(2026,1,2)})
            candidate = replace(main_module.settings, memory_image_max_bytes=10)
            with patch.object(main_module,"memory_storage",storage), patch.object(main_module,"settings",candidate), patch("app.http_controls.settings",candidate):
                response = client.put(f"/api/v1/memory-moments/{limited['id']}/image", headers={**headers,"Content-Type":"image/png"}, content=iter([b"x" * 11]))
                assert response.status_code == 413

    def test_concurrent_memory_upload_keeps_winner_and_cleans_loser(self) -> None:
        class RacingStorage(LocalMemoryStorage):
            def __init__(self, root):
                super().__init__(root)
                self.barrier = Barrier(2)
                self.guard = Lock()
                self.written: set[str] = set()
                self.deleted: set[str] = set()

            def put_file(self, key, source, content_type):
                super().put_file(key, source, content_type)
                with self.guard:
                    self.written.add(key)
                self.barrier.wait(timeout=10)

            def delete(self, key):
                super().delete(key)
                with self.guard:
                    self.deleted.add(key)

        with tempfile.TemporaryDirectory() as directory:
            storage = RacingStorage(directory)
            with patch.object(main_module, "memory_storage", storage), TestClient(main_module.app) as client:
                senior = client.post("/api/v1/auth/register/senior", json={
                    "name":"競態長者", "birth_date":None, "email":"memory-race@example.com", "password":"SeniorPassword123!",
                }).json()
                user = AuthUser(**senior["user"]); headers = {"Authorization":"Bearer " + senior["access_token"], "Content-Type":"image/png"}
                memory = main_module.service.create_memory(user, user.profile_id, {"title":"競態","description":"","memory_date":date(2026,1,3)})
                image = io.BytesIO(); Image.new("RGB", (4, 4), "purple").save(image, "PNG"); payload = image.getvalue()
                endpoint = f"/api/v1/memory-moments/{memory['id']}/image"
                with ThreadPoolExecutor(max_workers=2) as executor:
                    responses = list(executor.map(lambda _: client.put(endpoint, headers=headers, content=payload), range(2)))
                assert sorted(response.status_code for response in responses) == [200, 409]
                stored = main_module.service.get_memory(user, memory["id"])
                assert stored["image_status"] == "ready"
                assert stored["storage_key"] in storage.written
                assert stored["storage_key"] not in storage.deleted
                assert len(storage.written) == 2 and len(storage.deleted) == 1
                assert storage.written - storage.deleted == {stored["storage_key"]}
                files = [path for path in storage.root.rglob("*") if path.is_file()]
                assert files == [storage._path(stored["storage_key"])]

    def test_delete_during_upload_compensates_new_object(self) -> None:
        with tempfile.TemporaryDirectory() as directory, TestClient(main_module.app) as client:
            senior = client.post("/api/v1/auth/register/senior", json={
                "name":"刪除競態長者", "birth_date":None, "email":"memory-delete-race@example.com", "password":"SeniorPassword123!",
            }).json()
            user = AuthUser(**senior["user"]); headers = {"Authorization":"Bearer " + senior["access_token"], "Content-Type":"image/png"}
            memory = main_module.service.create_memory(user, user.profile_id, {"title":"刪除競態","description":"","memory_date":date(2026,1,4)})

            class DeleteDuringPutStorage(LocalMemoryStorage):
                def put_file(self, key, source, content_type):
                    super().put_file(key, source, content_type)
                    main_module.service.delete_memory(user, memory["id"])

            storage = DeleteDuringPutStorage(directory)
            image = io.BytesIO(); Image.new("RGB", (4, 4), "orange").save(image, "PNG")
            with patch.object(main_module, "memory_storage", storage):
                response = client.put(f"/api/v1/memory-moments/{memory['id']}/image", headers=headers, content=image.getvalue())
            assert response.status_code == 404
            with self.assertRaises(NotFoundError):
                main_module.service.get_memory(user, memory["id"])
            assert not any(path.is_file() for path in storage.root.rglob("*"))

    def test_water_intake_validation_totals_and_permissions(self) -> None:
        with TestClient(main_module.app) as client:
            senior = client.post("/api/v1/auth/register/senior", json={
                "name": "飲水測試", "birth_date": "1950-01-01",
                "email": "water@example.com", "password": "SeniorPassword123!",
            }).json()
            family = client.post("/api/v1/auth/register/family", json={
                "name": "飲水家屬", "relationship_label": "女兒",
                "email": "water-family@example.com", "password": "FamilyPassword123!",
            }).json()
            sid, fid = senior["user"]["profile_id"], family["user"]["profile_id"]
            sh = {"Authorization": f"Bearer {senior['access_token']}"}
            fh = {"Authorization": f"Bearer {family['access_token']}"}
            base = f"/api/v1/seniors/{sid}"
            params = {"date": "2026-09-11"}
            trend_params = {"end_date": "2026-09-11"}
            self.assertEqual(client.get(base + "/daily-summary", headers=fh, params=params).status_code, 403)
            self.assertEqual(client.post("/api/v1/family-links", headers=sh, json={
                "senior_id": sid, "family_member_id": fid,
            }).status_code, 201)
            self.assertIsNone(client.get(base + "/daily-summary", headers=fh, params=params).json()["hydration_total_ml"])
            payload = {"senior_id": sid, "category": "hydration", "recorded_at": "2026-09-11T04:00:00Z"}
            for invalid in [None, True, False, 0, -1, 1.5, 200.0, "200", "", "abc", 2001]:
                with self.subTest(invalid=invalid):
                    self.assertEqual(client.post("/api/v1/life-statuses", headers=sh,
                        json={**payload, "amount_ml": invalid}).status_code, 422)
            ids = []
            for amount in [200, 300]:
                response = client.post("/api/v1/life-statuses", headers=sh, json={**payload, "amount_ml": amount})
                self.assertEqual(response.status_code, 201)
                self.assertEqual(response.json()["amount_ml"], amount)
                ids.append(response.json()["id"])
            self.assertNotEqual(*ids)
            self.assertEqual(len(client.get(base + "/life-statuses", headers=sh, params=params).json()), 2)
            for category, field, value in [("meal", "meal_status", "finished"), ("sleep", "sleep_hours", 7), ("discomfort", "discomfort_level", 0)]:
                self.assertEqual(client.post("/api/v1/life-statuses", headers=sh, json={
                    "senior_id": sid, "recorded_at": payload["recorded_at"], "category": category, field: value,
                }).status_code, 201)
            self.assertEqual(client.get(base + "/daily-summary", headers=fh, params=params).json()["hydration_total_ml"], 500)
            trend = client.get(base + "/weekly-trend", headers=fh, params=trend_params).json()
            self.assertEqual(trend["days"][-1]["hydration_total_ml"], 500)
            self.assertIsNone(trend["days"][0]["hydration_total_ml"])
            self.assertEqual(client.post("/api/v1/life-statuses", headers=fh, json={**payload, "amount_ml": 200}).status_code, 403)
            for amount in [1, 2000]:
                self.assertEqual(client.post("/api/v1/life-statuses", headers=sh, json={**payload, "amount_ml": amount}).status_code, 201)
            self.assertEqual(client.patch(f"/api/v1/family-links/{sid}/{fid}", headers=sh,
                json={"can_view_life_status": False}).status_code, 200)
            self.assertEqual(client.get(base + "/life-statuses", headers=fh).status_code, 403)
            self.assertIsNone(client.get(base + "/daily-summary", headers=fh, params=params).json()["hydration_total_ml"])
            self.assertTrue(all(day["hydration_total_ml"] is None for day in client.get(base + "/weekly-trend", headers=fh, params=trend_params).json()["days"]))
            self.assertEqual(client.patch(f"/api/v1/family-links/{sid}/{fid}", headers=sh,
                json={"can_view_daily_summary": False}).status_code, 200)
            for endpoint in ["/daily-summary", "/weekly-trend"]:
                self.assertEqual(client.get(base + endpoint, headers=fh, params=params).status_code, 403)

    def test_authenticated_v05_flow(self) -> None:
        with TestClient(main_module.app) as client:
            self.assertEqual(client.get("/api/v1/seniors").status_code, 401)

            senior_response = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "API 測試長者",
                    "birth_date": "1950-01-01",
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "api-senior@example.com",
                    "password": "SeniorPassword123!",
                },
            )
            family_response = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "API 測試家屬",
                    "relationship_label": "女兒",
                    "phone": None,
                    "email": "api-family@example.com",
                    "password": "FamilyPassword123!",
                },
            )
            self.assertEqual(senior_response.status_code, 201)
            self.assertEqual(family_response.status_code, 201)
            senior_data = senior_response.json()
            family_data = family_response.json()
            senior_id = senior_data["user"]["profile_id"]
            family_id = family_data["user"]["profile_id"]
            senior_headers = {
                "Authorization": f"Bearer {senior_data['access_token']}"
            }
            family_headers = {
                "Authorization": f"Bearer {family_data['access_token']}"
            }

            link_response = client.post(
                "/api/v1/family-links",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "family_member_id": family_id,
                    "can_view_health": True,
                    "can_receive_alerts": True,
                },
            )
            self.assertEqual(link_response.status_code, 201)

            reminder_response = client.post(
                "/api/v1/reminders",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "reminder_type": "hydration",
                    "title": "喝水",
                    "description": "喝 250 ml",
                    "scheduled_at": datetime(
                        2026, 8, 7, 8, 0, tzinfo=timezone.utc
                    ).isoformat(),
                    "missed_after_minutes": 30,
                },
            )
            self.assertEqual(reminder_response.status_code, 201)
            reminder_id = reminder_response.json()["id"]
            snooze_response = client.patch(
                f"/api/v1/reminders/{reminder_id}",
                headers=senior_headers,
                json={"status": "snoozed", "snooze_minutes": 10},
            )
            self.assertEqual(snooze_response.status_code, 200)
            self.assertEqual(snooze_response.json()["status"], "snoozed")

            life_response = client.post(
                "/api/v1/life-statuses",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "category": "hydration",
                    "amount_ml": 250,
                    "recorded_at": "2026-08-07T04:00:00+00:00",
                },
            )
            self.assertEqual(life_response.status_code, 201)
            denied_response = client.post(
                "/api/v1/life-statuses",
                headers=family_headers,
                json={
                    "senior_id": senior_id,
                    "category": "hydration",
                    "amount_ml": 250,
                },
            )
            self.assertEqual(denied_response.status_code, 403)

            summary_response = client.get(
                f"/api/v1/seniors/{senior_id}/daily-summary",
                headers=family_headers,
                params={"date": date(2026, 8, 7).isoformat()},
            )
            self.assertEqual(summary_response.status_code, 200)
            self.assertEqual(summary_response.json()["hydration_total_ml"], 250)
            self.assertEqual(summary_response.json()["reminder_snoozed"], 1)

    def test_v06_session_invitation_settings_and_audit_flow(self) -> None:
        with TestClient(main_module.app) as client:
            senior = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "邀請測試長者",
                    "birth_date": None,
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "v06-senior@example.com",
                    "password": "SeniorPassword123!",
                },
            ).json()
            family = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "邀請測試家屬",
                    "relationship_label": "女兒",
                    "phone": None,
                    "email": "v06-family@example.com",
                    "password": "FamilyPassword123!",
                },
            ).json()
            senior_headers = {
                "Authorization": f"Bearer {senior['access_token']}"
            }
            family_headers = {
                "Authorization": f"Bearer {family['access_token']}"
            }
            senior_id = senior["user"]["profile_id"]

            invitation_response = client.post(
                f"/api/v1/seniors/{senior_id}/family-invitations",
                headers=senior_headers,
                json={
                    "can_view_health": True,
                    "can_receive_alerts": False,
                    "expires_in_hours": 24,
                },
            )
            self.assertEqual(invitation_response.status_code, 201)
            invitation_code = invitation_response.json()["invitation_code"]

            redeem_response = client.post(
                "/api/v1/family-invitations/redeem",
                headers=family_headers,
                json={"invitation_code": invitation_code},
            )
            self.assertEqual(redeem_response.status_code, 200)
            self.assertFalse(redeem_response.json()["can_receive_alerts"])
            repeated_redeem = client.post(
                "/api/v1/family-invitations/redeem",
                headers=family_headers,
                json={"invitation_code": invitation_code},
            )
            self.assertEqual(repeated_redeem.status_code, 409)

            settings_response = client.patch(
                f"/api/v1/seniors/{senior_id}/settings",
                headers=senior_headers,
                json={
                    "font_scale": 1.4,
                    "microphone_enabled": True,
                    "do_not_disturb_start": "22:00:00",
                    "do_not_disturb_end": "07:00:00",
                },
            )
            self.assertEqual(settings_response.status_code, 200)
            self.assertEqual(settings_response.json()["font_scale"], 1.4)

            # Accepting an invitation grants no categories until the senior opts in.
            self.assertEqual(client.patch(f"/api/v1/family-links/{senior_id}/{family['user']['profile_id']}", headers=senior_headers,
                json={"can_view_daily_summary": True}).status_code, 200)

            summary_response = client.get(
                f"/api/v1/seniors/{senior_id}/daily-summary",
                headers=family_headers,
                params={"date": "2026-08-07"},
            )
            self.assertEqual(summary_response.status_code, 200)
            access_logs = client.get(
                f"/api/v1/seniors/{senior_id}/access-logs",
                headers=senior_headers,
            )
            self.assertEqual(access_logs.status_code, 200)
            self.assertEqual(len([row for row in access_logs.json() if row["resource_type"] == "daily_summary"]), 1)
            self.assertEqual(len([row for row in access_logs.json() if row["resource_type"] == "permissions"]), 1)

            old_cookie = client.cookies.get("vocare_refresh")
            refresh_response = client.post("/api/v1/auth/refresh")
            self.assertEqual(refresh_response.status_code, 200)
            refreshed = refresh_response.json()
            self.assertNotIn("refresh_token", refreshed)
            self.assertNotEqual(client.cookies.get("vocare_refresh"), old_cookie)

            refreshed_headers = {
                "Authorization": f"Bearer {refreshed['access_token']}"
            }
            logout_response = client.post(
                "/api/v1/auth/logout", headers=refreshed_headers
            )
            self.assertEqual(logout_response.status_code, 204)
            self.assertEqual(
                client.get("/api/v1/auth/me", headers=refreshed_headers).status_code,
                401,
            )

            password_response = client.post(
                "/api/v1/auth/change-password",
                headers=senior_headers,
                json={
                    "current_password": "SeniorPassword123!",
                    "new_password": "NewSeniorPassword456!",
                },
            )
            self.assertEqual(password_response.status_code, 204)
            self.assertEqual(
                client.get("/api/v1/auth/me", headers=senior_headers).status_code,
                401,
            )
            self.assertEqual(
                client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "v06-senior@example.com",
                        "password": "SeniorPassword123!",
                    },
                ).status_code,
                401,
            )
            self.assertEqual(
                client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "v06-senior@example.com",
                        "password": "NewSeniorPassword456!",
                    },
                ).status_code,
                200,
            )

    def test_v07_profile_recovery_and_weekly_trend_flow(self) -> None:
        with TestClient(main_module.app) as client:
            senior = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "v0.7 長者",
                    "birth_date": None,
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "v07-senior@example.com",
                    "password": "OldPassword123!",
                },
            ).json()
            family = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "v0.7 家屬",
                    "relationship_label": "兒子",
                    "phone": None,
                    "email": "v07-family@example.com",
                    "password": "FamilyPassword123!",
                },
            ).json()
            senior_headers = {
                "Authorization": f"Bearer {senior['access_token']}"
            }
            family_headers = {
                "Authorization": f"Bearer {family['access_token']}"
            }
            senior_id = senior["user"]["profile_id"]

            updated = client.patch(
                f"/api/v1/seniors/{senior_id}",
                headers=senior_headers,
                json={"name": "v0.7 新姓名", "phone": "0912-345-678"},
            )
            self.assertEqual(updated.status_code, 200)
            self.assertEqual(updated.json()["name"], "v0.7 新姓名")
            denied = client.patch(
                f"/api/v1/seniors/{senior_id}",
                headers=family_headers,
                json={"name": "冒用姓名"},
            )
            self.assertEqual(denied.status_code, 403)

            trend = client.get(
                f"/api/v1/seniors/{senior_id}/weekly-trend",
                headers=senior_headers,
                params={"end_date": "2026-08-07"},
            )
            self.assertEqual(trend.status_code, 200)
            self.assertEqual(trend.json()["start_date"], "2026-08-01")
            self.assertEqual(len(trend.json()["days"]), 7)

            missing_request = client.post(
                "/api/v1/auth/forgot-password",
                json={"email": "missing@example.com"},
            )
            self.assertEqual(missing_request.status_code, 202)
            self.assertNotIn("reset_token", missing_request.json())

            reset_request = client.post(
                "/api/v1/auth/forgot-password",
                json={"email": "V07-SENIOR@example.com"},
            )
            self.assertEqual(reset_request.status_code, 202)
            reset_token = next(token for token, purpose in client.last_mail_tokens if purpose == "reset_password")
            self.assertIsNotNone(reset_token)
            reset = client.post(
                "/api/v1/auth/reset-password",
                json={
                    "reset_token": reset_token,
                    "new_password": "NewPassword456!",
                },
            )
            self.assertEqual(reset.status_code, 204)
            self.assertEqual(
                client.get("/api/v1/auth/me", headers=senior_headers).status_code,
                401,
            )
            self.assertEqual(
                client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "v07-senior@example.com",
                        "password": "OldPassword123!",
                    },
                ).status_code,
                401,
            )
            self.assertEqual(
                client.post(
                    "/api/v1/auth/login",
                    json={
                        "email": "v07-senior@example.com",
                        "password": "NewPassword456!",
                    },
                ).status_code,
                200,
            )

    def test_help_alert_flow_persists_and_rejects_unlinked_family(self) -> None:
        with TestClient(main_module.app) as client:
            senior = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "求助測試長者",
                    "birth_date": None,
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "help-senior@example.com",
                    "password": "SeniorPassword123!",
                },
            ).json()
            family = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "已綁定家屬",
                    "relationship_label": "女兒",
                    "phone": None,
                    "email": "help-family@example.com",
                    "password": "FamilyPassword123!",
                },
            ).json()
            stranger = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "未綁定家屬",
                    "relationship_label": "其他",
                    "phone": None,
                    "email": "help-stranger@example.com",
                    "password": "FamilyPassword123!",
                },
            ).json()
            senior_id = senior["user"]["profile_id"]
            family_id = family["user"]["profile_id"]
            senior_headers = {"Authorization": f"Bearer {senior['access_token']}"}
            family_headers = {"Authorization": f"Bearer {family['access_token']}"}
            stranger_headers = {
                "Authorization": f"Bearer {stranger['access_token']}"
            }

            linked = client.post(
                "/api/v1/family-links",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "family_member_id": family_id,
                    "can_view_health": True,
                    "can_receive_alerts": True,
                },
            )
            self.assertEqual(linked.status_code, 201)

            help_response = client.post(
                "/api/v1/check-ins",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "status": "need_help",
                    "help_type": "emergency",
                    "note": "本人需要緊急協助",
                },
            )
            self.assertEqual(help_response.status_code, 201)
            self.assertEqual(help_response.json()["help_type"], "emergency")

            family_alerts = client.get(
                f"/api/v1/seniors/{senior_id}/alerts", headers=family_headers
            )
            self.assertEqual(family_alerts.status_code, 200)
            self.assertEqual(len(family_alerts.json()), 1)
            alert_id = family_alerts.json()[0]["id"]

            self.assertEqual(
                client.get(
                    f"/api/v1/seniors/{senior_id}/alerts",
                    headers=stranger_headers,
                ).status_code,
                403,
            )
            self.assertEqual(
                client.patch(
                    f"/api/v1/alerts/{alert_id}",
                    headers=stranger_headers,
                    json={
                        "status": "resolved",
                        "family_member_id": stranger["user"]["profile_id"],
                    },
                ).status_code,
                403,
            )

            acknowledged = client.patch(
                f"/api/v1/alerts/{alert_id}",
                headers=family_headers,
                json={"status": "acknowledged", "family_member_id": family_id},
            )
            self.assertEqual(acknowledged.status_code, 200)
            self.assertIsNotNone(acknowledged.json()["handled_at"])

            resolved = client.patch(
                f"/api/v1/alerts/{alert_id}",
                headers=family_headers,
                json={"status": "resolved", "family_member_id": family_id},
            )
            self.assertEqual(resolved.status_code, 200)
            self.assertEqual(resolved.json()["status"], "resolved")
            self.assertEqual(
                resolved.json()["handled_by_family_member_id"], family_id
            )

            reloaded = client.get(
                f"/api/v1/seniors/{senior_id}/alerts", headers=family_headers
            ).json()
            self.assertEqual(reloaded[0]["status"], "resolved")
            self.assertIsNotNone(reloaded[0]["handled_at"])
            self.assertGreaterEqual(
                reloaded[0]["handled_at"], acknowledged.json()["handled_at"]
            )

    def test_v1_health_error_contract_and_request_controls(self) -> None:
        with patch.object(main_module, "check_database", return_value=None) as db_check, patch.object(main_module, "check_schema_revision", return_value=None):
            with TestClient(main_module.app) as client:
                live = client.get(
                    "/health/live", headers={"X-Request-ID": "request-123456"}
                )
                self.assertEqual(live.status_code, 200)
                self.assertEqual(live.json()["version"], "1.0.0")
                self.assertEqual(live.headers["X-Request-ID"], "request-123456")
                self.assertEqual(live.headers["X-Content-Type-Options"], "nosniff")
                self.assertEqual(live.headers["X-Frame-Options"], "DENY")

                ready = client.get("/health/ready")
                self.assertEqual(ready.status_code, 200)
                self.assertEqual(ready.json()["checks"]["database"], "ok")

                unauthenticated = client.get("/api/v1/seniors")
                self.assertEqual(unauthenticated.status_code, 401)
                self.assertEqual(
                    unauthenticated.json()["error"]["code"], "unauthenticated"
                )
                self.assertEqual(
                    unauthenticated.json()["request_id"],
                    unauthenticated.headers["X-Request-ID"],
                )

                invalid = client.post(
                    "/api/v1/auth/login", json={"email": "not-an-email"}
                )
                self.assertEqual(invalid.status_code, 422)
                self.assertEqual(invalid.json()["error"]["code"], "validation_error")
                self.assertTrue(invalid.json()["error"]["details"])

                oversized = client.post(
                    "/api/v1/auth/login",
                    content=b"x" * (main_module.settings.max_request_body_bytes + 1),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(oversized.status_code, 413)
                self.assertEqual(
                    oversized.json()["error"]["code"], "payload_too_large"
                )

                def streamed_body():
                    yield b"x" * main_module.settings.max_request_body_bytes
                    yield b"x"

                streamed_oversized = client.post(
                    "/api/v1/auth/login",
                    content=streamed_body(),
                    headers={"Content-Type": "application/json"},
                )
                self.assertEqual(streamed_oversized.status_code, 413)
                self.assertEqual(
                    streamed_oversized.json()["error"]["code"],
                    "payload_too_large",
                )

                db_check.side_effect = RuntimeError("database unavailable")
                unavailable = client.get("/health/ready")
                self.assertEqual(unavailable.status_code, 503)
                self.assertEqual(
                    unavailable.json()["error"]["code"], "database_unavailable"
                )

                registered = client.post(
                    "/api/v1/auth/register/senior",
                    json={
                        "name": "錯誤處理測試",
                        "birth_date": None,
                        "phone": None,
                        "preferred_language": "zh-TW",
                        "email": "v08-errors@example.com",
                        "password": "ErrorTestPassword123!",
                    },
                ).json()
                headers = {
                    "Authorization": f"Bearer {registered['access_token']}"
                }
                with patch.object(
                    main_module.service,
                    "list_accessible_seniors",
                    side_effect=RuntimeError("sensitive database detail"),
                ):
                    internal_error = client.get(
                        "/api/v1/seniors", headers=headers
                    )
                self.assertEqual(internal_error.status_code, 500)
                self.assertEqual(
                    internal_error.json()["error"]["code"], "internal_error"
                )
                self.assertNotIn("sensitive", internal_error.text)


    def test_reminder_notification_api_permissions_and_persistence(self) -> None:
        with TestClient(main_module.app) as client:
            senior = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "提醒測試長者",
                    "birth_date": None,
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "notification-senior@example.com",
                    "password": "SeniorPassword123!",
                },
            ).json()
            family = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "已綁定家屬",
                    "relationship_label": "女兒",
                    "phone": None,
                    "email": "notification-family@example.com",
                    "password": "FamilyPassword123!",
                },
            ).json()
            stranger = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "未綁定家屬",
                    "relationship_label": "其他",
                    "phone": None,
                    "email": "notification-stranger@example.com",
                    "password": "FamilyPassword123!",
                },
            ).json()
            senior_id = senior["user"]["profile_id"]
            family_id = family["user"]["profile_id"]
            senior_headers = {"Authorization": f"Bearer {senior['access_token']}"}
            family_headers = {"Authorization": f"Bearer {family['access_token']}"}
            stranger_headers = {"Authorization": f"Bearer {stranger['access_token']}"}
            self.assertEqual(
                client.post(
                    "/api/v1/family-links",
                    headers=senior_headers,
                    json={
                        "senior_id": senior_id,
                        "family_member_id": family_id,
                        "can_view_health": True,
                        "can_receive_alerts": True,
                    },
                ).status_code,
                201,
            )
            due_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            created = client.post(
                "/api/v1/reminders",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "reminder_type": "appointment",
                    "title": "回診",
                    "description": "攜帶健保卡",
                    "location": "市立醫院",
                    "scheduled_at": due_at.isoformat(),
                },
            )
            self.assertEqual(created.status_code, 201)

            pending = client.get(
                f"/api/v1/seniors/{senior_id}/reminder-notifications",
                headers=senior_headers,
                params={"pending_only": True},
            )
            self.assertEqual(pending.status_code, 200)
            self.assertEqual(len(pending.json()), 1)
            notification_id = pending.json()[0]["id"]
            self.assertEqual(pending.json()[0]["location"], "市立醫院")

            self.assertEqual(
                client.get(
                    f"/api/v1/seniors/{senior_id}/reminder-notifications",
                    headers=stranger_headers,
                ).status_code,
                403,
            )
            self.assertEqual(
                client.get(
                    f"/api/v1/seniors/{senior_id}/reminder-notifications",
                    headers=family_headers,
                ).status_code,
                200,
            )
            self.assertEqual(
                client.patch(
                    f"/api/v1/reminder-notifications/{notification_id}",
                    headers=family_headers,
                    json={"status": "completed"},
                ).status_code,
                403,
            )
            completed = client.patch(
                f"/api/v1/reminder-notifications/{notification_id}",
                headers=senior_headers,
                json={"status": "completed"},
            )
            repeated = client.patch(
                f"/api/v1/reminder-notifications/{notification_id}",
                headers=senior_headers,
                json={"status": "completed"},
            )
            self.assertEqual(completed.status_code, 200)
            self.assertEqual(repeated.status_code, 200)
            self.assertEqual(completed.json()["action"], "completed")
            self.assertEqual(
                repeated.json()["action_at"], completed.json()["action_at"]
            )

    def test_permission_revocation_and_access_audit_are_persistent_and_deduplicated(self) -> None:
        with TestClient(main_module.app) as client:
            senior = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "隱私測試長者",
                    "birth_date": None,
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "privacy-senior@example.com",
                    "password": "SeniorPassword123!",
                },
            ).json()
            other_senior = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "其他長者",
                    "birth_date": None,
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "privacy-other-senior@example.com",
                    "password": "SeniorPassword123!",
                },
            ).json()
            family = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "授權家屬",
                    "relationship_label": "女兒",
                    "phone": None,
                    "email": "privacy-family@example.com",
                    "password": "FamilyPassword123!",
                },
            ).json()
            stranger = client.post(
                "/api/v1/auth/register/family",
                json={
                    "name": "未綁定家屬",
                    "relationship_label": "其他",
                    "phone": None,
                    "email": "privacy-stranger@example.com",
                    "password": "FamilyPassword123!",
                },
            ).json()
            senior_id = senior["user"]["profile_id"]
            family_id = family["user"]["profile_id"]
            senior_headers = {"Authorization": f"Bearer {senior['access_token']}"}
            other_senior_headers = {
                "Authorization": f"Bearer {other_senior['access_token']}"
            }
            family_headers = {"Authorization": f"Bearer {family['access_token']}"}
            stranger_headers = {
                "Authorization": f"Bearer {stranger['access_token']}"
            }

            created_link = client.post(
                "/api/v1/family-links",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "family_member_id": family_id,
                    "can_view_health": True,
                    "can_receive_alerts": True,
                },
            )
            self.assertEqual(created_link.status_code, 201)
            self.assertTrue(created_link.json()["can_view_schedule"])

            own_permissions = client.get(
                f"/api/v1/family-links/{senior_id}/{family_id}",
                headers=senior_headers,
            )
            family_permissions = client.get(
                f"/api/v1/family-links/{senior_id}/{family_id}",
                headers=family_headers,
            )
            self.assertEqual(own_permissions.status_code, 200)
            self.assertEqual(family_permissions.status_code, 200)

            medication = client.post(
                "/api/v1/medications",
                headers=senior_headers,
                json={
                    "senior_id": senior_id,
                    "name": "測試藥物",
                    "dosage": "1 顆",
                    "instruction": None,
                    "reminder_times": ["08:00"],
                },
            )
            self.assertEqual(medication.status_code, 201)
            for _ in range(2):
                self.assertEqual(
                    client.get(
                        f"/api/v1/seniors/{senior_id}/medications",
                        headers=family_headers,
                    ).status_code,
                    200,
                )

            self.assertEqual(
                client.patch(
                    f"/api/v1/family-links/{senior_id}/{family_id}",
                    headers=family_headers,
                    json={"can_view_health": True},
                ).status_code,
                403,
            )
            self.assertEqual(
                client.patch(
                    f"/api/v1/family-links/{senior_id}/{family_id}",
                    headers=other_senior_headers,
                    json={"can_view_health": False},
                ).status_code,
                403,
            )

            revoked = client.patch(
                f"/api/v1/family-links/{senior_id}/{family_id}",
                headers=senior_headers,
                json={"can_view_health": False},
            )
            repeated = client.patch(
                f"/api/v1/family-links/{senior_id}/{family_id}",
                headers=senior_headers,
                json={"can_view_health": False},
            )
            self.assertEqual(revoked.status_code, 200)
            self.assertEqual(repeated.status_code, 200)
            self.assertFalse(revoked.json()["can_view_health"])

            for _ in range(2):
                self.assertEqual(
                    client.get(
                        f"/api/v1/seniors/{senior_id}/medications",
                        headers=family_headers,
                    ).status_code,
                    403,
                )
            self.assertEqual(
                client.get(
                    f"/api/v1/seniors/{senior_id}/medications",
                    headers=stranger_headers,
                ).status_code,
                403,
            )

            # 第一階段警報權限與第二階段行程權限不受健康授權撤銷影響。
            self.assertEqual(
                client.get(
                    f"/api/v1/seniors/{senior_id}/alerts",
                    headers=family_headers,
                ).status_code,
                200,
            )
            self.assertEqual(
                client.get(
                    f"/api/v1/seniors/{senior_id}/reminders",
                    headers=family_headers,
                ).status_code,
                200,
            )

            for _ in range(2):
                partial_summary = client.get(
                    f"/api/v1/seniors/{senior_id}/daily-summary",
                    headers=family_headers,
                    params={"date": "2026-09-08"},
                )
                self.assertEqual(partial_summary.status_code, 200)
                self.assertIsNone(partial_summary.json()["medication_total"])
                self.assertFalse(partial_summary.json()["availability"]["health"]["available"])
                self.assertTrue(partial_summary.json()["availability"]["life_status"]["available"])
            partial_trend = client.get(
                f"/api/v1/seniors/{senior_id}/weekly-trend",
                headers=family_headers,
                params={"end_date": "2026-09-08"},
            )
            self.assertEqual(partial_trend.status_code, 200)
            self.assertEqual(len(partial_trend.json()["days"]), 7)
            self.assertIsNone(partial_trend.json()["days"][-1]["medication_total"])

            summary_revoked = client.patch(
                f"/api/v1/family-links/{senior_id}/{family_id}",
                headers=senior_headers,
                json={"can_view_daily_summary": False},
            )
            self.assertEqual(summary_revoked.status_code, 200)
            for _ in range(2):
                self.assertEqual(
                    client.get(
                        f"/api/v1/seniors/{senior_id}/daily-summary",
                        headers=family_headers,
                        params={"date": "2026-09-08"},
                    ).status_code,
                    403,
                )
            self.assertEqual(
                client.get(
                    f"/api/v1/seniors/{senior_id}/weekly-trend",
                    headers=family_headers,
                ).status_code,
                403,
            )

            self.assertEqual(
                client.get(
                    f"/api/v1/seniors/{senior_id}/access-logs",
                    headers=family_headers,
                ).status_code,
                403,
            )
            self.assertEqual(
                client.get(
                    f"/api/v1/seniors/{senior_id}/access-logs",
                    headers=other_senior_headers,
                ).status_code,
                403,
            )
            logs = client.get(
                f"/api/v1/seniors/{senior_id}/access-logs",
                headers=senior_headers,
                params={"limit": 100},
            )
            self.assertEqual(logs.status_code, 200)
            items = logs.json()
            medication_logs = [
                item for item in items
                if item["resource_type"] == "medications"
                and item["actor_account_id"] == family["user"]["account_id"]
            ]
            self.assertEqual(
                sorted(item["result"] for item in medication_logs),
                ["allowed", "denied"],
            )
            stranger_denied = [
                item for item in items
                if item["resource_type"] == "medications"
                and item["actor_account_id"] == stranger["user"]["account_id"]
                and item["result"] == "denied"
            ]
            self.assertEqual(len(stranger_denied), 1)
            changes = [
                item for item in items
                if item["resource_type"] == "permissions"
                and item["action"] == "update"
                and item["before_value"]["can_view_health"] is True
                and item["after_value"]["can_view_health"] is False
            ]
            self.assertEqual(len(changes), 1)
            self.assertTrue(changes[0]["before_value"]["can_view_health"])
            self.assertFalse(changes[0]["after_value"]["can_view_health"])
            daily_logs = [
                item for item in items
                if item["resource_type"] == "daily_summary"
                and item["actor_account_id"] == family["user"]["account_id"]
            ]
            self.assertEqual(
                sorted(item["result"] for item in daily_logs),
                ["allowed", "denied"],
            )

    def test_cors_headers_present_on_error_responses(self) -> None:
        allowed_origin = main_module.settings.allowed_origins[0]
        with TestClient(main_module.app) as client:
            oversized = client.post(
                "/api/v1/auth/login",
                content=b"x" * (main_module.settings.max_request_body_bytes + 1),
                headers={
                    "Content-Type": "application/json",
                    "Origin": allowed_origin,
                },
            )
            self.assertEqual(oversized.status_code, 413)
            self.assertEqual(
                oversized.headers.get("access-control-allow-origin"),
                allowed_origin,
            )
            self.assertEqual(
                oversized.headers.get("access-control-allow-credentials"),
                "true",
            )

            disallowed = client.post(
                "/api/v1/auth/login",
                content=b"x" * (main_module.settings.max_request_body_bytes + 1),
                headers={
                    "Content-Type": "application/json",
                    "Origin": "https://untrusted.example",
                },
            )
            self.assertEqual(disallowed.status_code, 413)
            self.assertIsNone(
                disallowed.headers.get("access-control-allow-origin")
            )

            with patch.object(
                main_module,
                "check_database",
                side_effect=RuntimeError("unexpected failure"),
            ):
                server_error = client.get(
                    "/health/ready",
                    headers={"Origin": allowed_origin},
                )
            self.assertEqual(server_error.status_code, 503)
            self.assertEqual(
                server_error.headers.get("access-control-allow-origin"),
                allowed_origin,
            )

            registered = client.post(
                "/api/v1/auth/register/senior",
                json={
                    "name": "CORS錯誤測試",
                    "birth_date": None,
                    "phone": None,
                    "preferred_language": "zh-TW",
                    "email": "cors-error-test@example.com",
                    "password": "ErrorTestPassword123!",
                },
            ).json()
            with patch.object(
                main_module.service,
                "list_accessible_seniors",
                side_effect=RuntimeError("boom"),
            ):
                internal_error = client.get(
                    "/api/v1/seniors",
                    headers={
                        "Authorization": f"Bearer {registered['access_token']}",
                        "Origin": allowed_origin,
                    },
                )
            self.assertEqual(internal_error.status_code, 500)
            self.assertEqual(
                internal_error.headers.get("access-control-allow-origin"),
                allowed_origin,
            )
            self.assertEqual(
                internal_error.headers.get("access-control-allow-credentials"),
                "true",
            )


if __name__ == "__main__":
    unittest.main()
