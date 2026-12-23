"""Private profile photographs. No image URL is publicly readable without an account session."""
from __future__ import annotations

import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Callable
from uuid import uuid4

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.config import PROFILE_AVATAR_MAX_BYTES, PROFILE_AVATAR_MAX_MIB
from app.database import transaction
from app.dependencies import get_current_user
from app.memory_images import (
    InvalidMemoryImage, MemoryImageTooLarge, normalize_memory_image,
)
from app.memory_storage import StorageObjectNotFound, StorageUnavailableError
from app.models import ProfileAvatar, SeniorFamilyLink, UserAccount
from app.schemas import AuthUser

log = logging.getLogger("vocare.avatar")
CurrentUser = Annotated[AuthUser, Depends(get_current_user)]


def create_avatar_router(service_provider: Callable, storage_provider: Callable) -> APIRouter:
    router = APIRouter(tags=["Profile avatars"])

    def _service():
        return service_provider()

    def _storage():
        return storage_provider()

    def _record(account_id: int) -> dict | None:
        with transaction(_service().session_factory) as db:
            row = db.get(ProfileAvatar, account_id)
            if row is None:
                return None
            return {
                "storage_key": row.storage_key,
                "mime_type": row.mime_type,
                "updated_at": row.updated_at,
            }

    def _response(row: dict | None) -> dict:
        return {
            "has_avatar": row is not None,
            "updated_at": row["updated_at"] if row else None,
        }

    def _require_storage():
        if not _storage().available:
            raise HTTPException(503, "頭貼圖片儲存服務尚未啟用")

    async def _send_image(account_id: int) -> Response:
        row = _record(account_id)
        if row is None:
            raise HTTPException(404, "尚未設定頭貼")
        _require_storage()
        try:
            image = await run_in_threadpool(_storage().read_bytes, row["storage_key"])
        except StorageObjectNotFound as exc:
            raise HTTPException(404, "頭貼圖片不存在") from exc
        except StorageUnavailableError as exc:
            raise HTTPException(503, "頭貼圖片儲存服務尚未啟用") from exc
        except Exception as exc:
            log.warning("avatar_storage_read_failed")
            raise HTTPException(503, "暫時無法讀取頭貼") from exc
        return Response(
            content=image, media_type=row["mime_type"],
            headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
        )

    @router.get("/api/v1/me/avatar")
    def get_my_avatar(user: CurrentUser):
        return _response(_record(user.account_id))

    @router.get("/api/v1/me/avatar/image")
    async def read_my_avatar(user: CurrentUser):
        return await _send_image(user.account_id)

    @router.put("/api/v1/me/avatar")
    async def upload_my_avatar(request: Request, user: CurrentUser):
        _require_storage()
        mime = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if mime not in {"image/jpeg", "image/png", "image/webp"}:
            raise HTTPException(415, "僅支援 JPEG、PNG 或 WebP 圖片")

        descriptor, name = tempfile.mkstemp(prefix="vocare-avatar-input-")
        os.close(descriptor)
        temporary = Path(name)
        normalized = None
        key = None
        try:
            received = 0
            async with await anyio.open_file(temporary, "wb") as output:
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > PROFILE_AVATAR_MAX_BYTES:
                        raise MemoryImageTooLarge(f"頭貼圖片不可超過 {PROFILE_AVATAR_MAX_MIB} MiB")
                    await output.write(chunk)
            if received == 0:
                raise InvalidMemoryImage("圖片內容不可為空")
            normalized = await run_in_threadpool(
                normalize_memory_image,
                temporary, mime,
                max_pixels=16_000_000,
                max_dimension=512,
            )
            key = f"profile-avatars/{user.account_id}/{uuid4()}.{normalized.extension}"
            try:
                await run_in_threadpool(_storage().put_file, key, normalized.path, normalized.mime_type)
            except Exception as exc:
                log.warning("avatar_storage_write_failed")
                raise HTTPException(503, "頭貼暫時無法儲存") from exc

            try:
                with transaction(_service().session_factory) as db:
                    account = db.scalar(
                        select(UserAccount).where(
                            UserAccount.id == user.account_id, UserAccount.is_active.is_(True)
                        ).with_for_update()
                    )
                    if account is None:
                        raise HTTPException(403, "帳號目前無法更新頭貼")
                    old = db.get(ProfileAvatar, user.account_id)
                    old_key = old.storage_key if old else None
                    if old is None:
                        old = ProfileAvatar(account_id=user.account_id, storage_key=key)
                        db.add(old)
                    old.storage_key = key
                    old.mime_type = normalized.mime_type
                    old.size_bytes = normalized.size_bytes
                    old.width = normalized.width
                    old.height = normalized.height
                    old.sha256 = normalized.sha256
                    old.updated_at = datetime.now(timezone.utc)
                    db.flush()
                    result = _response({"updated_at": old.updated_at})
            except Exception:
                try:
                    await run_in_threadpool(_storage().delete, key)
                except Exception:
                    log.warning("avatar_upload_rollback_cleanup_failed")
                raise

            if old_key and old_key != key:
                try:
                    await run_in_threadpool(_storage().delete, old_key)
                except Exception:
                    log.warning("avatar_old_image_cleanup_failed")
            return result
        except MemoryImageTooLarge as exc:
            raise HTTPException(413, str(exc)) from exc
        except InvalidMemoryImage as exc:
            raise HTTPException(422, str(exc)) from exc
        finally:
            temporary.unlink(missing_ok=True)
            if normalized is not None:
                normalized.path.unlink(missing_ok=True)

    @router.delete("/api/v1/me/avatar", status_code=204)
    async def delete_my_avatar(user: CurrentUser):
        with transaction(_service().session_factory) as db:
            db.scalar(select(UserAccount).where(UserAccount.id == user.account_id).with_for_update())
            row = db.get(ProfileAvatar, user.account_id)
            key = row.storage_key if row else None
            if row:
                db.delete(row)
        if key and _storage().available:
            try:
                await run_in_threadpool(_storage().delete, key)
            except Exception:
                log.warning("avatar_delete_cleanup_failed")
        return Response(status_code=204)

    @router.get("/api/v1/seniors/{senior_id}/family-avatars")
    def list_family_avatars(senior_id: int, user: CurrentUser):
        service = _service()
        service.authorize_family_link(user, senior_id)
        with transaction(service.session_factory) as db:
            rows = db.execute(
                select(SeniorFamilyLink.family_member_id, ProfileAvatar.account_id)
                .join(
                    UserAccount,
                    (UserAccount.family_member_id == SeniorFamilyLink.family_member_id)
                    & (UserAccount.role == "family") & UserAccount.is_active.is_(True),
                )
                .outerjoin(ProfileAvatar, ProfileAvatar.account_id == UserAccount.id)
                .where(
                    SeniorFamilyLink.senior_id == senior_id,
                    SeniorFamilyLink.can_use_messages.is_(True),
                )
            ).all()
            return [
                {"family_member_id": member_id, "has_avatar": account_id is not None}
                for member_id, account_id in rows
            ]

    @router.get("/api/v1/seniors/{senior_id}/family-avatars/{family_member_id}/image")
    async def read_family_avatar(senior_id: int, family_member_id: int, user: CurrentUser):
        service = _service()
        service.authorize_message_participant(user, senior_id, family_member_id)
        if user.role != "senior":
            raise HTTPException(403, "只有長者本人可以查看家人頭貼")
        with transaction(service.session_factory) as db:
            account = db.scalar(select(UserAccount).where(
                UserAccount.role == "family",
                UserAccount.family_member_id == family_member_id,
                UserAccount.is_active.is_(True),
            ))
            if account is None:
                raise HTTPException(404, "找不到家人帳號")
            account_id = account.id
        return await _send_image(account_id)

    @router.get("/api/v1/seniors/{senior_id}/avatar/image")
    async def read_senior_avatar(senior_id: int, user: CurrentUser):
        service = _service()
        service.authorize_senior_access(user, senior_id, "messages")
        with transaction(service.session_factory) as db:
            account = db.scalar(select(UserAccount).where(
                UserAccount.role == "senior",
                UserAccount.senior_id == senior_id,
                UserAccount.is_active.is_(True),
            ))
            if account is None:
                raise HTTPException(404, "找不到長者帳號")
            account_id = account.id
        return await _send_image(account_id)

    return router
