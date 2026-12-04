from __future__ import annotations

from app import account_recovery, mailer
from app.schemas import EmailVerificationConfirm

import asyncio
import logging
import os
import tempfile
from pathlib import Path
from uuid import UUID, uuid4
from contextlib import asynccontextmanager, suppress
from datetime import date
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.concurrency import run_in_threadpool

from app.config import settings
from app.persona_agent_api import AgentAction
from app.medication_submission import (
    CancelRequest, Confirmation, ConfirmRequest, DryRun, DryRunRequest, ManualDraftRequest, Submission, SubmitRequest,
    review_store,
)
from app.prescription_pickups import (
    CreatePrescription, PrepareTransfer, PrescriptionCreated, PrescriptionStore, ResumeTransfer, SetPickupReminder,
    TransferDraft, UpdateBatch,
)
from app.database import check_database, check_schema_revision
from app.observability import operation, metrics_bytes
from secrets import compare_digest
from app.dependencies import get_current_user
from app.http_controls import (
    RequestControlsMiddleware,
    configure_logging,
    error_response,
    install_exception_handlers,
)
from app.schemas import (
    AlertCreate,
    AlertOut,
    AlertUpdate,
    AssistantRequest,
    AssistantResponse,
    AuthUser,
    AssistantSpeechRequest,
    CompanionSessionRequest,
    CompanionSpeechRequest,
    ChangePasswordRequest,
    CheckInCreate,
    CheckInOut,
    DataAccessLogOut,
    DailySummary,
    FamilyInvitationCreate,
    FamilyInvitationCreated,
    FamilyInvitationOut,
    FamilyInvitationRedeem,
    FamilyLinkCreate,
    FamilyLinkOut,
    FamilyLinkUpdate,
    FamilyMemberOut,
    FamilyRegister,
    FamilyMemberUpdate,
    LoginRequest,
    LocationCreate,
    LocationOut,
    DeviceStatusCreate,
    DeviceStatusOut,
    DailySelfReportUpdate,
    DailySelfReportOut,
    LifeStatusCreate,
    LifeStatusOut,
    MedicationCreate,
    MedicationOut,
    MedicationRecordCreate,
    MedicationRecordAction,
    MedicationRecordOut,
    MedicationScanRequest,
    MedicationDocumentScanRequest,
    MedicationScanResult,
    MedicationDocumentDraft,
    MedicationReviewReference,
    MedicationUpdate,
    MemoryMomentCreate,
    MemoryMomentRead,
    MemoryMomentUpdate,
    MemoryVisualDescriptionDraft,
    MemoryVisualDescriptionRequest,
    MessageCreate,
    MessageConsentOut,
    ConversationProfileOut,
    ReplyPreviewRequest,
    ReplyPreviewOut,
    MessageConsentPatch,
    MessageOut,
    ReminderAction,
    ReminderCreate,
    ReminderNotificationAction,
    ReminderNotificationOut,
    ReminderOut,
    RefreshTokenRequest,
    PasswordResetConfirm,
    PasswordResetRequest,
    PasswordResetRequested,
    SeniorOut,
    SeniorRegister,
    SeniorUpdate,
    SeniorSettingsOut,
    SeniorSettingsUpdate,
    TokenResponse,
    WeeklyTrendSummary,
)
from app.assistant_ai import AssistantAIError, respond_to_senior
from app.security import create_access_token, validate_security_settings
from app.medication_ai import MedicationAIError, analyze_medication_image
from app.memory_images import InvalidMemoryImage, MemoryImageTooLarge, normalize_memory_image
from app.memory_storage import StorageObjectNotFound, StorageUnavailableError, create_memory_storage
from app.profile_avatars import create_avatar_router
from app.apple_health import create_apple_health_router
from app.services import (
    AuthenticationError,
    AuthorizationError,
    VoCareService,
)


from app.auth_http import csrf_guard, set_refresh_cookie, clear_refresh_cookie
from app.auth_sessions import limit_requests
from app.schemas import RegisterRequest, DemoLoginRequest
from app.models import UserAccount
from app.database import transaction
from sqlalchemy import select

service = VoCareService()
memory_storage = create_memory_storage(settings)
CurrentUser = Annotated[AuthUser, Depends(get_current_user)]
logger = logging.getLogger("vocare.runtime")
configure_logging()


async def _reminder_scan_loop() -> None:
    while True:
        try:
            with operation("reminder_scan"):
                await asyncio.to_thread(service.process_due_reminders)
        except Exception:
            logger.error("reminder_scan_failed")
        await asyncio.sleep(max(settings.reminder_scan_interval_seconds, 5))


@asynccontextmanager
async def lifespan(_: FastAPI):
    validate_security_settings()
    check_database()
    if settings.app_env == "production":
        check_schema_revision()
    reminder_task = asyncio.create_task(_reminder_scan_loop())
    async def persona_loop():
        from app.persona_agent_runtime import tick
        while True:
            try:
                await tick(service,settings)
            except Exception:
                logger.warning("persona_agent_scan_failed")
            await asyncio.sleep(5)
    persona_task = asyncio.create_task(persona_loop()) if settings.persona_agent_enabled else None
    try:
        yield
    finally:
        if persona_task is not None:
            persona_task.cancel()
            with suppress(asyncio.CancelledError):
                await persona_task
        reminder_task.cancel()
        with suppress(asyncio.CancelledError):
            await reminder_task
        from app.observability import mark_worker_stopped
        mark_worker_stopped()


app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description="VoCare 長者智慧陪伴照護系統後端 API",
    lifespan=lifespan,
    docs_url="/docs" if settings.api_docs_enabled else None,
    redoc_url="/redoc" if settings.api_docs_enabled else None,
    openapi_url="/openapi.json" if settings.api_docs_enabled else None,
)

app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.allowed_origins),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestControlsMiddleware)
install_exception_handlers(app)
app.include_router(create_avatar_router(lambda: service, lambda: memory_storage))
apple_health_router = create_apple_health_router(lambda: service)
app.include_router(apple_health_router)


def _token_response(account: dict, response: Response, auth_session: dict | None = None) -> dict:
    auth_session = auth_session or service.create_auth_session(account["account_id"])
    token, expires_in = create_access_token(
        account_id=account["account_id"],
        role=account["role"],
        profile_id=account["profile_id"],
        session_id=auth_session["session_id"],
    )
    set_refresh_cookie(response, auth_session["refresh_token"], auth_session["refresh_expires_in"])
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "refresh_expires_in": auth_session["refresh_expires_in"],
        "user": account,
    }


@app.get("/health", tags=["System"])
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
    }


@app.get("/health/live", tags=["System"])
def health_live() -> dict[str, str]:
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
    }


@app.get("/health/ready", tags=["System"])
def health_ready(request: Request):
    try:
        check_database()
    except Exception:
        logger.error(
            "readiness_failed",
            extra={"request_id": getattr(request.state, "request_id", None)},
        )
        return error_response(
            request,
            status_code=503,
            code="database_unavailable",
            message="服務尚未就緒",
        )
    try:
        check_schema_revision()
    except Exception:
        logger.error("migration_not_ready", extra={"request_id": getattr(request.state, "request_id", None)})
        return error_response(request, status_code=503, code="migration_not_current", message="資料庫版本尚未就緒")
    return {
        "status": "ready",
        "service": settings.app_name,
        "version": settings.app_version,
        "checks": {"database": "ok", "migration": "ok"},
    }


@app.post(
    "/api/v1/auth/register/senior",
    response_model=PasswordResetRequested,
    status_code=status.HTTP_201_CREATED,
    tags=["Authentication"],
)
def register_senior(payload: SeniorRegister, request: Request, response: Response):
    csrf_guard(request)
    limit_requests(service, "register", request.client.host, settings.registration_limit)
    mailer.validate_mail_settings()
    account = service.register_senior(payload.model_dump())
    return _registration_email(account)


@app.post(
    "/api/v1/auth/register/family",
    response_model=PasswordResetRequested,
    status_code=status.HTTP_201_CREATED,
    tags=["Authentication"],
)
def register_family(payload: FamilyRegister, request: Request, response: Response):
    csrf_guard(request)
    limit_requests(service, "register", request.client.host, settings.registration_limit)
    mailer.validate_mail_settings()
    account = service.register_family(payload.model_dump())
    return _registration_email(account)


@app.post(
    "/api/v1/auth/login", response_model=TokenResponse, tags=["Authentication"]
)
def login(payload: LoginRequest, request: Request, response: Response):
    csrf_guard(request)
    limit_requests(service, "login-requests", request.client.host, settings.login_request_limit)
    return _token_response(service.authenticate(str(payload.email), payload.password, request.client.host), response)


@app.post(
    "/api/v1/auth/refresh", response_model=TokenResponse, tags=["Authentication"]
)
def refresh_token(request: Request, response: Response):
    csrf_guard(request)
    raw = request.cookies.get(settings.refresh_cookie_name, "")
    try:
        refreshed = service.refresh_auth_session(raw)
    except AuthenticationError:
        result = error_response(request, status_code=401, code="unauthenticated", message="登入已失效，請重新登入")
        clear_refresh_cookie(result)
        return result
    return _token_response(refreshed["account"], response, refreshed)


@app.post(
    "/api/v1/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Authentication"],
)
def logout(current_user: CurrentUser, request: Request):
    csrf_guard(request)
    if current_user.session_id is None:
        raise AuthenticationError("登入工作階段不存在")
    service.revoke_auth_session(current_user.account_id, current_user.session_id)
    response = Response(status_code=204)
    clear_refresh_cookie(response)
    return response


@app.post(
    "/api/v1/auth/change-password",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Authentication"],
)
def change_password(payload: ChangePasswordRequest, current_user: CurrentUser):
    service.change_password(
        current_user, payload.current_password, payload.new_password
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post(
    "/api/v1/auth/forgot-password",
    response_model=PasswordResetRequested,
    response_model_exclude_none=True,
    status_code=status.HTTP_202_ACCEPTED,
    tags=["Authentication"],
)
def forgot_password(payload: PasswordResetRequest, request: Request):
    return _request_account_email(payload, request, "reset_password")


@app.post(
    "/api/v1/auth/reset-password",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Authentication"],
)
def reset_password(payload: PasswordResetConfirm, request: Request):
    csrf_guard(request)
    limit_requests(service, "account-confirm", request.client.host, settings.login_request_limit)
    service.reset_password(payload.reset_token, payload.new_password)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get("/api/v1/auth/me", response_model=AuthUser, tags=["Authentication"])
def me(current_user: CurrentUser):
    return current_user


@app.get("/api/v1/seniors", response_model=list[SeniorOut], tags=["Seniors"])
def list_seniors(current_user: CurrentUser):
    return service.list_accessible_seniors(current_user)


@app.get("/api/v1/seniors/{senior_id}", response_model=SeniorOut, tags=["Seniors"])
def get_senior(senior_id: int, current_user: CurrentUser):
    service.authorize_senior_access(current_user, senior_id)
    return service.get_senior(senior_id)


@app.patch(
    "/api/v1/seniors/{senior_id}", response_model=SeniorOut, tags=["Seniors"]
)
def update_senior_profile(
    senior_id: int, payload: SeniorUpdate, current_user: CurrentUser
):
    return service.update_senior_profile(
        current_user, senior_id, payload.model_dump(exclude_unset=True)
    )


@app.get(
    "/api/v1/family-members", response_model=list[FamilyMemberOut], tags=["Family"]
)
def list_family_members(
    current_user: CurrentUser,
    senior_id: int | None = Query(default=None, gt=0),
):
    target_senior_id = senior_id
    if target_senior_id is None:
        if current_user.role != "senior":
            raise AuthorizationError("家屬查詢必須指定已綁定的長者")
        target_senior_id = current_user.profile_id
    service.authorize_senior_access(current_user, target_senior_id)
    return service.list_family_members(target_senior_id)


@app.patch(
    "/api/v1/family-members/{family_member_id}",
    response_model=FamilyMemberOut,
    tags=["Family"],
)
def update_family_profile(
    family_member_id: int,
    payload: FamilyMemberUpdate,
    current_user: CurrentUser,
):
    return service.update_family_profile(
        current_user,
        family_member_id,
        payload.model_dump(exclude_unset=True),
    )


@app.post(
    "/api/v1/family-links",
    response_model=FamilyLinkOut,
    status_code=201,
    tags=["Family"],
)
def link_family(payload: FamilyLinkCreate, current_user: CurrentUser):
    service.authorize_family_link(current_user, payload.senior_id)
    return service.link_family(payload.model_dump(), current_user.account_id)


@app.get(
    "/api/v1/family-links/{senior_id}/{family_member_id}",
    response_model=FamilyLinkOut,
    tags=["Family"],
)
def get_family_link(
    senior_id: int,
    family_member_id: int,
    current_user: CurrentUser,
):
    return service.get_family_link(current_user, senior_id, family_member_id)


@app.patch(
    "/api/v1/family-links/{senior_id}/{family_member_id}",
    response_model=FamilyLinkOut,
    tags=["Family"],
)
def update_family_link(
    senior_id: int,
    family_member_id: int,
    payload: FamilyLinkUpdate,
    current_user: CurrentUser,
):
    service.authorize_family_link(current_user, senior_id)
    return service.update_family_link(
        current_user,
        senior_id,
        family_member_id,
        payload.model_dump(exclude_unset=True),
    )


@app.delete(
    "/api/v1/family-links/{senior_id}/{family_member_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Family"],
)
def delete_family_link(
    senior_id: int,
    family_member_id: int,
    current_user: CurrentUser,
):
    service.authorize_family_link(current_user, senior_id)
    service.delete_family_link(senior_id, family_member_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post(
    "/api/v1/seniors/{senior_id}/family-invitations",
    response_model=FamilyInvitationCreated,
    status_code=status.HTTP_201_CREATED,
    tags=["Family"],
)
def create_family_invitation(
    senior_id: int,
    payload: FamilyInvitationCreate,
    current_user: CurrentUser,
):
    service.authorize_family_link(current_user, senior_id)
    return service.create_family_invitation(senior_id, payload.model_dump())


@app.get(
    "/api/v1/seniors/{senior_id}/family-invitations",
    response_model=list[FamilyInvitationOut],
    tags=["Family"],
)
def list_family_invitations(senior_id: int, current_user: CurrentUser):
    service.authorize_family_link(current_user, senior_id)
    return service.list_family_invitations(senior_id)


@app.delete(
    "/api/v1/seniors/{senior_id}/family-invitations/{invitation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Family"],
)
def revoke_family_invitation(
    senior_id: int,
    invitation_id: int,
    current_user: CurrentUser,
):
    service.authorize_family_link(current_user, senior_id)
    service.revoke_family_invitation(senior_id, invitation_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post(
    "/api/v1/family-invitations/redeem",
    response_model=FamilyLinkOut,
    tags=["Family"],
)
def redeem_family_invitation(
    payload: FamilyInvitationRedeem,
    current_user: CurrentUser,
):
    return service.redeem_family_invitation(
        current_user, payload.invitation_code
    )


@app.get("/api/v1/seniors/{senior_id}/daily-self-report", response_model=DailySelfReportOut, tags=["Daily reports"])
def get_daily_self_report(senior_id: int, current_user: CurrentUser):
    return service.daily_self_report(current_user, senior_id)


@app.patch("/api/v1/seniors/{senior_id}/daily-self-report", response_model=DailySelfReportOut, tags=["Daily reports"])
def update_daily_self_report(senior_id: int, payload: DailySelfReportUpdate, current_user: CurrentUser):
    return service.daily_self_report(current_user, senior_id, payload.model_dump(exclude_unset=True))


@app.get(
    "/api/v1/seniors/{senior_id}/settings",
    response_model=SeniorSettingsOut,
    tags=["Settings"],
)
def get_senior_settings(senior_id: int, current_user: CurrentUser):
    service.authorize_family_link(current_user, senior_id)
    return service.get_senior_settings(senior_id)


@app.patch(
    "/api/v1/seniors/{senior_id}/settings",
    response_model=SeniorSettingsOut,
    tags=["Settings"],
)
def update_senior_settings(
    senior_id: int,
    payload: SeniorSettingsUpdate,
    current_user: CurrentUser,
):
    service.authorize_family_link(current_user, senior_id)
    return service.update_senior_settings(
        senior_id, payload.model_dump(exclude_unset=True)
    )


@app.get(
    "/api/v1/seniors/{senior_id}/access-logs",
    response_model=list[DataAccessLogOut],
    tags=["Privacy"],
)
def list_data_access_logs(
    senior_id: int,
    current_user: CurrentUser,
    limit: int = Query(default=100, ge=1, le=200),
):
    service.authorize_family_link(current_user, senior_id)
    return service.list_data_access_logs(senior_id, limit)


@app.post(
    "/api/v1/assistant/respond",
    response_model=AssistantResponse,
    tags=["Assistant"],
)
async def assistant_respond(
    payload: AssistantRequest,
    current_user: CurrentUser,
):
    service.authorize_senior_access(current_user, payload.senior_id, "health")
    try:
        if settings.assistant_provider == "agent":
            _authorize_agent_owner(current_user, payload.senior_id)
            from app.agent_client import agent_json
            body = payload.model_dump()
            # Apple 健康: a minimal summary, only when the senior agreed to companion use on the iPhone. A failure
            # here never blocks the conversation, and the log names only the error type, never health values.
            try:
                device_health = apple_health_router.apple_health.companion_summary(payload.senior_id)
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("vocare.apple_health").warning("companion summary skipped: %s", type(exc).__name__)
                device_health = None
            if device_health:
                body["device_health"] = device_health
            # Numbers for the companion's adaptive decisions (Apple 健康 part only with the same consent); 2026-12-01.
            try:
                from app.companion_signals import build_context_signals
                body["context_signals"] = build_context_signals(
                    service, apple_health_router.apple_health, payload.senior_id)
            except Exception as exc:  # noqa: BLE001
                logging.getLogger("vocare.companion").warning("context signals skipped: %s", type(exc).__name__)
            return await agent_json("/respond", body)
        return await respond_to_senior(payload.message)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AssistantAIError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.get("/api/v1/assistant/requests/{request_id}", tags=["Assistant"])
async def assistant_receipt(request_id: str, senior_id: int, current_user: CurrentUser):
    _authorize_agent_owner(current_user, senior_id)
    from uuid import UUID
    try: UUID(request_id)
    except ValueError: raise HTTPException(422, "請求識別碼不正確")
    from app.agent_client import agent_json
    return await agent_json(f"/receipts/{request_id}", params={"senior_id": senior_id}, method="GET")


@app.post("/api/v1/assistant/transcribe", tags=["Assistant"])
async def assistant_transcribe(request: Request, senior_id: int, current_user: CurrentUser):
    _authorize_agent_owner(current_user, senior_id)
    from app.agent_client import agent_request
    response = await agent_request("/transcribe", content=await request.body(),
        content_type=request.headers.get("content-type", ""))
    return response.json()


def _authorize_agent_owner(user, senior_id):
    if user.role != "senior" or user.profile_id != senior_id:
        raise HTTPException(403, "AI 對話與個人記憶僅限長者本人使用")
    service.authorize_senior_access(user, senior_id, "health")


@app.get("/api/v1/assistant/memories", tags=["Assistant"])
async def assistant_memories(current_user: CurrentUser, senior_id: int = Query(gt=0), offset: int = Query(default=0,ge=0)):
    _authorize_agent_owner(current_user, senior_id)
    from app.agent_client import agent_json
    return await agent_json("/memories", params={"senior_id": senior_id,"offset": offset}, method="GET")


@app.post("/api/v1/assistant/requests/{request_id}/interrupted", tags=["Assistant"])
async def assistant_playback_interrupted(request_id: str, senior_id: int, current_user: CurrentUser):
    """Voice barge-in: the senior started talking before this reply was read to the end. The Agent then does not
    count its care question as asked and learns nothing about its strategy from the next sentence (2026-12-01)."""
    from uuid import UUID
    try: UUID(request_id)
    except ValueError: raise HTTPException(422, "請求識別碼不正確")
    _authorize_agent_owner(current_user, senior_id)
    from app.agent_client import agent_json
    return await agent_json(f"/turns/{request_id}/interrupted", params={"senior_id": senior_id})


@app.get("/api/v1/assistant/adaptive", tags=["Assistant"])
async def assistant_adaptive(current_user: CurrentUser, senior_id: int = Query(gt=0), limit: int = Query(default=20, ge=1, le=50)):
    """AI 自適應決策分析: the senior's own recorded decisions; like the memories, only for the senior themself."""
    _authorize_agent_owner(current_user, senior_id)
    from app.agent_client import agent_json
    return await agent_json("/adaptive", params={"senior_id": senior_id, "limit": limit}, method="GET")


@app.patch("/api/v1/assistant/memories", tags=["Assistant"])
async def assistant_manage_memory(payload: dict, current_user: CurrentUser):
    senior_id = payload.get("senior_id")
    if type(senior_id) is not int or senior_id < 1:
        raise HTTPException(422, "長者識別碼不正確")
    _authorize_agent_owner(current_user, senior_id)
    from app.agent_client import agent_json
    return await agent_json("/memories", payload, method="PATCH")


@app.get("/api/v1/seniors/{senior_id}/conversation-health", tags=["Assistant"])
async def conversation_health(senior_id: int, current_user: CurrentUser, days: int = Query(default=30, ge=1, le=90)):
    """Body and mood the senior mentioned to VoCare, as organised by the Agent (never their own words).

    Family members need the health permission; every view is in the access log the senior can read.
    """
    service.authorize_senior_access(current_user, senior_id, "health", "conversation_health")
    from app.agent_client import agent_json
    result = await agent_json("/health-observations", params={"senior_id": senior_id, "days": days}, method="GET")
    service.record_data_access(current_user, senior_id, "conversation_health")
    return result


def _require_senior(user):
    # The VoCare 陪伴員 face is part of the senior's own home screen.
    if user.role != "senior":
        raise HTTPException(403, "AI 陪伴形象僅限長者本人使用")


@app.get("/api/v1/assistant/companion", tags=["Assistant"])
async def companion_faces(current_user: CurrentUser):
    """Whether the realistic VoCare 陪伴員 face (Anam) is available on this computer, and its faces."""
    _require_senior(current_user)
    from app.agent_client import agent_json
    return await agent_json("/anam", method="GET")


@app.post("/api/v1/assistant/companion/session", tags=["Assistant"])
async def companion_session(payload: CompanionSessionRequest, current_user: CurrentUser):
    """A short-lived Anam session token; the Anam key never leaves the Mac."""
    _require_senior(current_user)
    from app.agent_client import agent_json
    return await agent_json("/anam/session", payload.model_dump())


@app.get("/api/v1/assistant/companion/poster/{key}", tags=["Assistant"])
async def companion_poster(key: str, current_user: CurrentUser):
    _require_senior(current_user)
    if not key.replace("-", "").replace("_", "").isalnum() or len(key) > 64:
        raise HTTPException(422, "形象代碼不正確")
    from app.agent_client import agent_request
    response = await agent_request(f"/anam/poster/{key}", method="GET")
    return Response(response.content, media_type=response.headers.get("content-type", "image/jpeg"),
                    headers={"Cache-Control": "private, max-age=86400"})


@app.post("/api/v1/assistant/companion/speech", tags=["Assistant"])
async def companion_speech(payload: CompanionSpeechRequest, current_user: CurrentUser):
    """One sentence of the senior's own delivered reply as the face's audio (16 kHz PCM16, base64)."""
    _authorize_agent_owner(current_user, payload.senior_id)
    from app.agent_client import agent_json
    return await agent_json("/anam/speech", payload.model_dump(exclude_none=True))


@app.post("/api/v1/assistant/speech", tags=["Assistant"])
async def assistant_speech(payload: AssistantSpeechRequest, current_user: CurrentUser):
    _authorize_agent_owner(current_user, payload.senior_id)
    from app.agent_client import agent_request
    response = await agent_request("/speech", json=payload.model_dump(exclude_none=True))
    return Response(response.content, media_type="audio/wav", headers={"Cache-Control":"no-store"})


@app.post(
    "/api/v1/medications",
    response_model=MedicationOut,
    status_code=201,
    tags=["Medication"],
)
def create_medication(payload: MedicationCreate, current_user: CurrentUser):
    service.authorize_senior_access(current_user, payload.senior_id, "health", "medications")
    return service.create_medication(payload.model_dump())


@app.post(
    "/api/v1/medications/analyze-image",
    response_model=MedicationScanResult,
    tags=["Medication"],
)
async def analyze_medication_bag(
    payload: MedicationScanRequest,
    current_user: CurrentUser,
):
    service.authorize_senior_access(current_user, payload.senior_id, "health", "medications")
    try:
        return await analyze_medication_image(payload.image_data_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MedicationAIError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post(
    "/api/v1/medications/document-draft",
    response_model=MedicationDocumentDraft,
    tags=["Medication"],
)
def create_medication_document_draft(payload: MedicationDocumentScanRequest, current_user: CurrentUser, response: Response):
    from app.medication_document_review import DraftUnavailable, analyze_document_draft
    from app.ocr_privacy import redact_draft

    service.authorize_senior_access(current_user, payload.senior_id, "health", "medications")
    if not settings.medication_draft_enabled:
        raise HTTPException(503, "文件辨識草稿尚未啟用，可改用手動核對")
    try:
        draft = analyze_document_draft(payload.image_data_url)
    except ValueError as exc:
        _record_draft_failure(current_user, payload.senior_id, "invalid_image")
        raise HTTPException(400, str(exc)) from exc
    except DraftUnavailable as exc:
        _record_draft_failure(current_user, payload.senior_id, exc.reason)
        raise HTTPException(503, str(exc)) from exc
    # Masked in the OCR bridge already; repeated so the browser never receives unmasked OCR text.
    draft = redact_draft(draft)[0]
    # Honor changes to sharing permission while local inference was running.
    service.authorize_senior_access(current_user, payload.senior_id, "health", "medications")
    response.headers["Cache-Control"] = "no-store"
    reference = review_store.issue(current_user.account_id, payload.senior_id, draft,
                                   auth_session_id=current_user.session_id, replaces_draft_id=payload.replaces_draft_id)
    return draft.model_copy(update={"review": MedicationReviewReference.model_validate(reference)})


def _record_draft_failure(user, senior_id, reason):
    # Best effort: the recognition error is what the caller must see, even if logging it is refused.
    try:
        review_store.record_failure(user.account_id, senior_id, reason, auth_session_id=user.session_id)
    except Exception:  # noqa: BLE001
        logger.warning("medication_ocr_history_failure_not_recorded")


@app.post("/api/v1/medications/document-draft/cancel", tags=["Medication"])
def cancel_medication_document_draft(payload: CancelRequest, current_user: CurrentUser, response: Response):
    service.authorize_senior_access(current_user, payload.senior_id, "health", "medications")
    response.headers["Cache-Control"] = "no-store"
    return review_store.cancel(current_user.account_id, payload, auth_session_id=current_user.session_id)


@app.post("/api/v1/medications/document-draft/manual", response_model=MedicationDocumentDraft, tags=["Medication"])
def create_manual_medication_document_draft(payload: ManualDraftRequest, current_user: CurrentUser, response: Response):
    service.authorize_senior_access(current_user, payload.senior_id, "health", "medications")
    if not settings.medication_draft_enabled:
        raise HTTPException(503, "文件辨識草稿尚未啟用")
    draft = MedicationDocumentDraft(
        schema_version=1, image="", document_type="unknown", classification={"reason": "manual", "sources": []},
        suggested_purpose=None, requires_confirmation=True, manual_entry_allowed=True, medications=[],
        prescription=None, warnings=[], ocr_lines=[], corroborating_ocr_lines=[], unassigned_source_line_indices=[],
    )
    reference = review_store.issue(current_user.account_id, payload.senior_id, draft, auth_session_id=current_user.session_id)
    response.headers["Cache-Control"] = "no-store"
    return draft.model_copy(update={"review": MedicationReviewReference.model_validate(reference)})


@app.post("/api/v1/medications/document-draft/confirm", response_model=Confirmation, tags=["Medication"])
def confirm_medication_document_draft(payload: ConfirmRequest, current_user: CurrentUser, response: Response):
    service.authorize_senior_access(current_user, payload.senior_id, "health", "medications")
    if not settings.medication_draft_enabled:
        raise HTTPException(503, "文件辨識草稿尚未啟用")
    response.headers["Cache-Control"] = "no-store"
    return review_store.confirm(current_user.account_id, payload, auth_session_id=current_user.session_id)


@app.post("/api/v1/medications/document-draft/dry-run", response_model=DryRun, tags=["Medication"])
def dry_run_medication_document_draft(payload: DryRunRequest, current_user: CurrentUser, response: Response):
    service.authorize_senior_access(current_user, payload.senior_id, "health", "medications")
    if not settings.medication_draft_enabled:
        raise HTTPException(503, "文件辨識草稿尚未啟用")
    response.headers["Cache-Control"] = "no-store"
    return review_store.dry_run(current_user.account_id, payload, auth_session_id=current_user.session_id,
                                submit_enabled=settings.medication_submit_enabled,
                                pickup_enabled=settings.prescription_pickup_enabled)


@app.post("/api/v1/medications/document-draft/submit", response_model=Submission, tags=["Medication"])
def submit_medication_document_draft(payload: SubmitRequest, current_user: CurrentUser):
    if not (settings.medication_draft_enabled and settings.medication_submit_enabled):
        raise HTTPException(503, "用藥文件正式提交尚未啟用")
    service.authorize_senior_access(current_user, payload.senior_id, "health", "medications")
    return review_store.submit(current_user.account_id, payload, auth_session_id=current_user.session_id,
                               pickup_enabled=settings.prescription_pickup_enabled)


def _ocr_history(user, senior_id):
    from app.medication_document_review import OcrHistoryStore

    service.authorize_senior_access(user, senior_id, "health", "medications")
    return OcrHistoryStore(review_store)


@app.get("/api/v1/seniors/{senior_id}/medication-ocr-history", tags=["Medication"])
def list_medication_ocr_history(
    senior_id: int,
    current_user: CurrentUser,
    response: Response,
    date_from: date | None = None,
    date_to: date | None = None,
    document_type: Literal["medication_bag", "medication_list", "prescription", "receipt_detail", "unknown"] | None = None,
    status: Literal["recognized", "confirmed", "saved", "superseded", "cancelled", "failed", "expired"] | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=10_000)] = 0,
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(422, "起日不得晚於迄日")
    response.headers["Cache-Control"] = "no-store"
    return _ocr_history(current_user, senior_id).list(
        current_user.account_id, senior_id, auth_session_id=current_user.session_id, date_from=date_from,
        date_to=date_to, document_type=document_type, status=status, limit=limit, offset=offset)


@app.get("/api/v1/seniors/{senior_id}/medication-ocr-history/{entry_id}", tags=["Medication"])
def get_medication_ocr_history(senior_id: int, entry_id: UUID, current_user: CurrentUser, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return _ocr_history(current_user, senior_id).get(
        current_user.account_id, senior_id, entry_id, auth_session_id=current_user.session_id)


def _prescriptions(user, senior_id):
    if not settings.prescription_pickup_enabled:
        raise HTTPException(503, "處方領藥管理尚未啟用")
    service.authorize_senior_access(user, senior_id, "health", "medications")
    return PrescriptionStore(review_store)


@app.post("/api/v1/medications/document-draft/prescriptions", response_model=PrescriptionCreated, tags=["Medication"])
def submit_prescription(payload: CreatePrescription, current_user: CurrentUser):
    if not settings.medication_draft_enabled:
        raise HTTPException(503, "文件辨識草稿尚未啟用")
    return _prescriptions(current_user, payload.senior_id).create(
        current_user.account_id, payload, auth_session_id=current_user.session_id)


@app.get("/api/v1/seniors/{senior_id}/prescriptions", tags=["Medication"])
def list_prescriptions(senior_id: int, current_user: CurrentUser):
    return _prescriptions(current_user, senior_id).list(
        current_user.account_id, senior_id, auth_session_id=current_user.session_id)


@app.get("/api/v1/seniors/{senior_id}/prescriptions/{prescription_id}", tags=["Medication"])
def get_prescription(senior_id: int, prescription_id: UUID, current_user: CurrentUser):
    return _prescriptions(current_user, senior_id).get(
        current_user.account_id, senior_id, prescription_id, auth_session_id=current_user.session_id)


@app.put("/api/v1/seniors/{senior_id}/prescriptions/{prescription_id}/batches/{sequence}", tags=["Medication"])
def confirm_pickup_batch(senior_id: int, prescription_id: UUID, sequence: int,
                         payload: UpdateBatch, current_user: CurrentUser):
    return _prescriptions(current_user, senior_id).change(
        current_user.account_id, senior_id, prescription_id, sequence, payload, auth_session_id=current_user.session_id)


@app.put("/api/v1/seniors/{senior_id}/prescriptions/{prescription_id}/batches/{sequence}/reminder",
         tags=["Medication"])
def set_pickup_reminder(senior_id: int, prescription_id: UUID, sequence: int,
                        payload: SetPickupReminder, current_user: CurrentUser):
    return _prescriptions(current_user, senior_id).set_reminder(
        current_user.account_id, senior_id, prescription_id, sequence, payload, auth_session_id=current_user.session_id)


@app.post("/api/v1/seniors/{senior_id}/prescriptions/{prescription_id}/batches/{sequence}/transfer",
          response_model=TransferDraft, tags=["Medication"])
def prepare_pickup_transfer(senior_id: int, prescription_id: UUID, sequence: int,
                            payload: PrepareTransfer | ResumeTransfer, current_user: CurrentUser):
    if not settings.medication_draft_enabled:
        raise HTTPException(503, "文件辨識草稿尚未啟用")
    return _prescriptions(current_user, senior_id).transfer(
        current_user.account_id, senior_id, prescription_id, sequence, payload, auth_session_id=current_user.session_id)


@app.get(
    "/api/v1/seniors/{senior_id}/medications",
    response_model=list[MedicationOut],
    tags=["Medication"],
)
def list_medications(senior_id: int, current_user: CurrentUser, active_only: bool = True):
    service.authorize_senior_access(current_user, senior_id, "health", "medications")
    result = service.list_medications(senior_id, active_only)
    service.record_data_access(current_user, senior_id, "medications")
    return result


@app.patch(
    "/api/v1/medications/{medication_id}",
    response_model=MedicationOut,
    tags=["Medication"],
)
def update_medication(
    medication_id: int,
    payload: MedicationUpdate,
    current_user: CurrentUser,
):
    service.authorize_medication(current_user, medication_id)
    return service.update_medication(
        medication_id, payload.model_dump(exclude_unset=True)
    )


@app.post(
    "/api/v1/medication-records",
    response_model=MedicationRecordOut,
    status_code=201,
    tags=["Medication"],
)
def record_medication(payload: MedicationRecordCreate, current_user: CurrentUser):
    service.authorize_medication(current_user, payload.medication_id)
    return service.record_medication(payload.model_dump())


@app.patch(
    "/api/v1/medication-records/{record_id}",
    response_model=MedicationRecordOut,
    tags=["Medication"],
)
def update_medication_record(
    record_id: int,
    payload: MedicationRecordAction,
    current_user: CurrentUser,
):
    service.authorize_medication_record(current_user, record_id)
    return service.update_medication_record(
        record_id, payload.model_dump(exclude_none=True)
    )


@app.get(
    "/api/v1/seniors/{senior_id}/medication-records",
    response_model=list[MedicationRecordOut],
    tags=["Medication"],
)
def list_medication_records(
    senior_id: int,
    current_user: CurrentUser,
    target_date: date | None = Query(default=None, alias="date"),
    limit: int = Query(default=100, ge=1, le=200),
):
    service.authorize_senior_access(current_user, senior_id, "health", "medication_records")
    result = service.list_medication_records(senior_id, target_date, limit)
    service.record_data_access(current_user, senior_id, "medication_records")
    return result


@app.get(
    "/api/v1/seniors/{senior_id}/medication-schedule",
    response_model=list[MedicationRecordOut],
    tags=["Medication"],
)
def medication_schedule(
    senior_id: int,
    current_user: CurrentUser,
    target_date: date = Query(alias="date"),
):
    service.authorize_senior_access(current_user, senior_id, "health", "medication_records")
    result = service.materialize_medication_schedule(senior_id, target_date)
    service.record_data_access(current_user, senior_id, "medication_records")
    return result


@app.post(
    "/api/v1/reminders",
    response_model=ReminderOut,
    status_code=201,
    tags=["Reminders"],
)
def create_reminder(payload: ReminderCreate, current_user: CurrentUser):
    service.authorize_senior_access(current_user, payload.senior_id, "schedule", "reminders")
    return service.create_reminder(payload.model_dump())


@app.get(
    "/api/v1/seniors/{senior_id}/reminders",
    response_model=list[ReminderOut],
    tags=["Reminders"],
)
def list_reminders(
    senior_id: int,
    current_user: CurrentUser,
    target_date: date | None = Query(default=None, alias="date"),
    reminder_status: Literal[
        "pending", "snoozed", "completed", "missed", "cancelled"
    ]
    | None = Query(default=None, alias="status"),
    limit: int = Query(default=100, ge=1, le=200),
):
    service.authorize_senior_access(current_user, senior_id, "schedule", "reminders")
    result = service.list_reminders(senior_id, target_date, reminder_status, limit)
    service.record_data_access(current_user, senior_id, "reminders")
    return result


@app.patch(
    "/api/v1/reminders/{reminder_id}",
    response_model=ReminderOut,
    tags=["Reminders"],
)
def update_reminder(
    reminder_id: int,
    payload: ReminderAction,
    current_user: CurrentUser,
):
    service.authorize_reminder(current_user, reminder_id)
    return service.update_reminder(reminder_id, payload.model_dump(exclude_none=True))


@app.get(
    "/api/v1/seniors/{senior_id}/reminder-notifications",
    response_model=list[ReminderNotificationOut],
    tags=["Reminders"],
)
def list_reminder_notifications(
    senior_id: int,
    current_user: CurrentUser,
    pending_only: bool = Query(default=False),
    target_date: date | None = Query(default=None, alias="date"),
    limit: int = Query(default=100, ge=1, le=200),
):
    service.authorize_senior_access(
        current_user, senior_id, "schedule", "reminder_notifications"
    )
    service.process_due_reminders()
    result = service.list_reminder_notifications(
        senior_id, pending_only, target_date, limit, viewer=current_user
    )
    service.record_data_access(current_user, senior_id, "reminder_notifications")
    return result


@app.patch(
    "/api/v1/reminder-notifications/{notification_id}",
    response_model=ReminderNotificationOut,
    tags=["Reminders"],
)
def update_reminder_notification(
    notification_id: int,
    payload: ReminderNotificationAction,
    current_user: CurrentUser,
):
    service.authorize_reminder_notification(current_user, notification_id)
    return service.update_reminder_notification(notification_id, payload.status)


@app.post(
    "/api/v1/life-statuses",
    response_model=LifeStatusOut,
    status_code=201,
    tags=["Life Status"],
)
def create_life_status(payload: LifeStatusCreate, current_user: CurrentUser):
    if current_user.role != "senior" or current_user.profile_id != payload.senior_id:
        raise AuthorizationError("生活狀態只能由長者本人回報")
    return service.create_life_status(payload.model_dump())


@app.get("/api/v1/seniors/{senior_id}/water-intake", tags=["Life Status"])
def get_water_intake(senior_id: int, current_user: CurrentUser):
    return service.water_intake(current_user, senior_id)


@app.delete("/api/v1/seniors/{senior_id}/water-intake/{record_id}", tags=["Life Status"])
def undo_water_intake(senior_id: int, record_id: int, current_user: CurrentUser):
    return service.water_intake(current_user, senior_id, record_id)


@app.get(
    "/api/v1/seniors/{senior_id}/life-statuses",
    response_model=list[LifeStatusOut],
    tags=["Life Status"],
)
def list_life_statuses(
    senior_id: int,
    current_user: CurrentUser,
    target_date: date | None = Query(default=None, alias="date"),
    category: Literal["hydration", "meal", "sleep", "discomfort"]
    | None = None,
    limit: int = Query(default=100, ge=1, le=200),
):
    service.authorize_senior_access(current_user, senior_id, "life_status", "life_statuses")
    result = service.list_life_statuses(senior_id, target_date, category, limit)
    service.record_data_access(current_user, senior_id, "life_statuses")
    return result


@app.post(
    "/api/v1/check-ins",
    response_model=CheckInOut,
    status_code=201,
    tags=["Safety"],
)
def create_check_in(payload: CheckInCreate, current_user: CurrentUser):
    if current_user.role != "senior" or current_user.profile_id != payload.senior_id:
        raise AuthorizationError("平安回報只能由長者本人送出")
    return service.create_check_in(payload.model_dump())


@app.get(
    "/api/v1/seniors/{senior_id}/check-ins",
    response_model=list[CheckInOut],
    tags=["Safety"],
)
def list_check_ins(
    senior_id: int,
    current_user: CurrentUser,
    target_date: date | None = Query(default=None, alias="date"),
    limit: int = Query(default=100, ge=1, le=200),
):
    service.authorize_senior_access(current_user, senior_id, "safety", "check_ins")
    result = service.list_check_ins(senior_id, target_date, limit)
    service.record_data_access(current_user, senior_id, "check_ins")
    return result


@app.post(
    "/api/v1/alerts", response_model=AlertOut, status_code=201, tags=["Alerts"]
)
def create_alert(payload: AlertCreate, current_user: CurrentUser):
    service.authorize_senior_access(current_user, payload.senior_id, "alerts", "alerts")
    return service.create_alert(payload.model_dump())


@app.get(
    "/api/v1/seniors/{senior_id}/alerts",
    response_model=list[AlertOut],
    tags=["Alerts"],
)
def list_alerts(
    senior_id: int,
    current_user: CurrentUser,
    alert_status: Literal["open", "acknowledged", "resolved"] | None = Query(
        default=None, alias="status"
    ),
):
    service.authorize_senior_access(current_user, senior_id, "alerts", "alerts")
    result = service.list_alerts(senior_id, alert_status)
    service.record_data_access(current_user, senior_id, "alerts")
    return result


@app.patch("/api/v1/alerts/{alert_id}", response_model=AlertOut, tags=["Alerts"])
def update_alert(alert_id: int, payload: AlertUpdate, current_user: CurrentUser):
    service.authorize_alert_update(current_user, alert_id, payload.family_member_id)
    return service.update_alert(alert_id, payload.model_dump())


@app.post(
    "/api/v1/messages", response_model=MessageOut, status_code=201, tags=["Messages"]
)
def create_message(payload: MessageCreate, current_user: CurrentUser):
    return service.create_message(payload.model_dump(), submitted_by=current_user)

@app.get("/api/v1/messages/data-consent", response_model=MessageConsentOut, tags=["Messages"])
def get_message_data_consent(current_user: CurrentUser, senior_id: int = Query(gt=0),
                             family_member_id: int = Query(gt=0)):
    return service.message_data_consent(current_user, senior_id, family_member_id)


@app.patch("/api/v1/messages/data-consent", response_model=MessageConsentOut, tags=["Messages"])
def update_message_data_consent(payload: MessageConsentPatch, current_user: CurrentUser,
                                senior_id: int = Query(gt=0), family_member_id: int = Query(gt=0)):
    return service.message_data_consent(current_user, senior_id, family_member_id,
                                        payload.model_dump(exclude_unset=True))


@app.get("/api/v1/messages/conversation-profile", response_model=ConversationProfileOut, tags=["Messages"])
def get_conversation_profile(current_user: CurrentUser, senior_id: int = Query(gt=0),
                             family_member_id: int = Query(gt=0)):
    return service.conversation_profile(current_user, senior_id, family_member_id)


@app.post("/api/v1/messages/conversation-profile", response_model=ConversationProfileOut, tags=["Messages"])
def analyze_conversation(current_user: CurrentUser, senior_id: int = Query(gt=0),
                         family_member_id: int = Query(gt=0)):
    return service.conversation_profile(current_user, senior_id, family_member_id, recompute=True)


@app.get("/api/v1/messages/persona-agent/{senior_id}/{family_member_id}", tags=["Messages"])
def persona_agent_status(senior_id: int,family_member_id: int,current_user: CurrentUser,response: Response):
    from app.persona_agent_api import dispatch
    response.headers["Cache-Control"]="no-store"
    return dispatch(service,settings,current_user,(senior_id,family_member_id))


@app.post("/api/v1/messages/persona-agent/{senior_id}/{family_member_id}", tags=["Messages"])
def persona_agent_action(senior_id: int,family_member_id: int,payload: AgentAction,current_user: CurrentUser,response: Response):
    from app.persona_agent_api import dispatch
    response.headers["Cache-Control"]="no-store"
    try:
        return dispatch(service,settings,current_user,(senior_id,family_member_id),payload)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc


@app.post("/api/v1/messages/reply-preview", response_model=ReplyPreviewOut, tags=["Messages"])
async def preview_family_reply(payload: ReplyPreviewRequest, current_user: CurrentUser, response: Response):
    from starlette.concurrency import run_in_threadpool
    from app.reply_preview import generate

    if not settings.reply_preview_enabled:
        raise HTTPException(404, "尚未開放回覆預覽")
    options = {
        "recent": max(0, min(settings.reply_preview_recent, 50)),
        "examples": max(0, min(settings.reply_preview_examples, 5)),
        "search": max(0, min(settings.reply_preview_search, 500)),
    }
    params = (current_user, payload.senior_id, payload.family_member_id, payload.message_id)
    context = await run_in_threadpool(service.reply_preview_context, *params, **options)

    async def revalidate():
        await run_in_threadpool(service.reply_preview_context, *params, **options, expected_token=context["token"])

    await revalidate()
    result = await generate(context, revalidate=revalidate)
    await revalidate()
    response.headers["Cache-Control"] = "no-store"
    return result


@app.get("/api/v1/messages", response_model=list[MessageOut], tags=["Messages"])
def list_messages(
    current_user: CurrentUser,
    senior_id: int = Query(gt=0),
    family_member_id: int = Query(gt=0),
):
    service.authorize_message_participant(
        current_user, senior_id, family_member_id
    )
    result = service.list_messages(senior_id, family_member_id)
    service.record_data_access(current_user, senior_id, "messages")
    return result


@app.patch(
    "/api/v1/messages/{message_id}/read",
    response_model=MessageOut,
    tags=["Messages"],
)
def mark_message_read(message_id: int, current_user: CurrentUser):
    return service.mark_message_read(current_user, message_id)



def _memory_storage_required() -> None:
    if not memory_storage.available:
        raise HTTPException(503, "回憶圖片儲存服務目前未啟用")


@app.get("/api/v1/seniors/{senior_id}/memory-moments", response_model=list[MemoryMomentRead], tags=["Memory Moments"])
def list_memory_moments(senior_id: int, current_user: CurrentUser, limit: int = Query(default=50, ge=1, le=100)):
    return service.list_memories(current_user, senior_id, limit)


@app.post("/api/v1/seniors/{senior_id}/memory-moments", response_model=MemoryMomentRead, status_code=201, tags=["Memory Moments"])
def create_memory_moment(senior_id: int, payload: MemoryMomentCreate, current_user: CurrentUser):
    _memory_storage_required()
    return service.create_memory(current_user, senior_id, payload.model_dump())


@app.patch("/api/v1/memory-moments/{memory_id}", response_model=MemoryMomentRead, tags=["Memory Moments"])
def update_memory_moment(memory_id: int, payload: MemoryMomentUpdate, current_user: CurrentUser):
    return service.update_memory(current_user, memory_id, payload.model_dump(exclude_unset=True))


@app.put("/api/v1/memory-moments/{memory_id}/image", response_model=MemoryMomentRead, tags=["Memory Moments"])
async def upload_memory_image(memory_id: int, request: Request, current_user: CurrentUser):
    _memory_storage_required()
    memory = service.get_memory(current_user, memory_id, manage=True)
    if memory["image_status"] != "pending":
        raise HTTPException(409, "回憶圖片已完成上傳")
    declared_mime = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if declared_mime not in {"image/jpeg", "image/png", "image/webp"}:
        raise HTTPException(415, "僅支援 JPEG、PNG 或 WEBP 圖片")
    descriptor, input_name = tempfile.mkstemp(prefix="vocare-memory-input-")
    os.close(descriptor)
    input_path = Path(input_name)
    normalized = None
    try:
        received = 0
        with input_path.open("wb") as output:
            async for chunk in request.stream():
                received += len(chunk)
                if received > settings.memory_image_max_bytes:
                    raise MemoryImageTooLarge("圖片超過允許大小")
                output.write(chunk)
        if received == 0:
            raise InvalidMemoryImage("圖片內容不可為空")
        normalized = await run_in_threadpool(
            normalize_memory_image,
            input_path,
            declared_mime,
            max_pixels=settings.memory_image_max_pixels,
            max_dimension=settings.memory_image_max_dimension,
        )
        key = f"memory-moments/{memory['senior_id']}/{uuid4()}.{normalized.extension}"
        try:
            await run_in_threadpool(memory_storage.put_file, key, normalized.path, normalized.mime_type)
        except Exception as exc:
            logger.warning("memory_storage_write_failed")
            raise HTTPException(503, "回憶圖片目前無法儲存") from exc
        try:
            return service.mark_memory_image_ready(current_user, memory_id, {
                "storage_key": key,
                "image_mime_type": normalized.mime_type,
                "image_size_bytes": normalized.size_bytes,
                "image_width": normalized.width,
                "image_height": normalized.height,
                "image_sha256": normalized.sha256,
            })
        except Exception:
            try:
                await run_in_threadpool(memory_storage.delete, key)
            except Exception:
                logger.warning("memory_storage_compensation_failed")
            raise
    except MemoryImageTooLarge as exc:
        raise HTTPException(413, str(exc)) from exc
    except InvalidMemoryImage as exc:
        raise HTTPException(422, str(exc)) from exc
    finally:
        input_path.unlink(missing_ok=True)
        if normalized is not None:
            normalized.path.unlink(missing_ok=True)


@app.get("/api/v1/memory-moments/{memory_id}/image", tags=["Memory Moments"])
async def read_memory_image(memory_id: int, current_user: CurrentUser):
    _memory_storage_required()
    memory = service.get_memory(current_user, memory_id)
    if memory["image_status"] != "ready" or not memory["storage_key"]:
        raise HTTPException(404, "回憶圖片尚未提供")
    try:
        content = await run_in_threadpool(memory_storage.read_bytes, memory["storage_key"])
    except StorageObjectNotFound as exc:
        raise HTTPException(404, "回憶圖片不存在") from exc
    except StorageUnavailableError as exc:
        raise HTTPException(503, "回憶圖片儲存服務目前未啟用") from exc
    except Exception as exc:
        logger.warning("memory_storage_read_failed")
        raise HTTPException(503, "回憶圖片目前無法讀取") from exc
    return Response(content=content, media_type=memory["image_mime_type"], headers={"Cache-Control": "private"})


@app.post("/api/v1/memory-moments/{memory_id}/visual-description", response_model=MemoryVisualDescriptionDraft, tags=["Memory Moments"])
async def draft_memory_visual_description(memory_id: int, payload: MemoryVisualDescriptionRequest, current_user: CurrentUser):
    """Send one stored photo, after consent, to the Agent's vision model and return an unsaved draft.

    Only someone who may edit the photo can ask. Nothing is stored here: the person reads the draft,
    may edit it, and saves it with PATCH as visual_description.
    """
    _memory_storage_required()
    memory = service.get_memory(current_user, memory_id, manage=True)
    if memory["image_status"] != "ready" or not memory["storage_key"]:
        raise HTTPException(409, "照片還沒上傳完成，請稍後再試")
    try:
        content = await run_in_threadpool(memory_storage.read_bytes, memory["storage_key"])
    except StorageObjectNotFound as exc:
        raise HTTPException(404, "回憶圖片不存在") from exc
    except Exception as exc:
        logger.warning("memory_storage_read_failed")
        raise HTTPException(503, "回憶圖片目前無法讀取") from exc
    from app.agent_client import agent_request
    try:
        response = await agent_request("/photo-description", content=content, content_type=memory["image_mime_type"] or "")
    except HTTPException as exc:
        if exc.status_code == 422:
            raise HTTPException(422, "這張照片暫時無法可靠描述，沒有產生草稿；可以自己填寫照片內容。") from None
        raise HTTPException(503, "照片描述暫時無法完成，可能是連線或模型暫時無法使用；照片內容沒有改變，可以稍後再試或自己填寫。") from None
    description = response.json().get("description")
    if not isinstance(description, str) or not description.strip():
        raise HTTPException(422, "這張照片暫時無法可靠描述，沒有產生草稿；可以自己填寫照片內容。")
    return {"description": description.strip()[:1000]}


@app.delete("/api/v1/memory-moments/{memory_id}", status_code=204, tags=["Memory Moments"])
async def delete_memory_moment(memory_id: int, current_user: CurrentUser):
    memory = service.delete_memory(current_user, memory_id)
    if memory.get("storage_key"):
        try:
            await run_in_threadpool(memory_storage.delete, memory["storage_key"])
        except Exception:
            logger.warning("memory_storage_delete_failed")
    return Response(status_code=204)


@app.get(
    "/api/v1/seniors/{senior_id}/daily-summary",
    response_model=DailySummary,
    tags=["Dashboard"],
)
def daily_summary(
    senior_id: int, current_user: CurrentUser, target_date: date = Query(alias="date")
):
    service.authorize_senior_access(current_user, senior_id, "daily_summary", "daily_summary")
    visibility = service.summary_visibility(current_user, senior_id)
    result = service.daily_summary(senior_id, target_date, visibility)
    service.record_data_access(current_user, senior_id, "daily_summary")
    return result


@app.get(
    "/api/v1/seniors/{senior_id}/weekly-trend",
    response_model=WeeklyTrendSummary,
    tags=["Dashboard"],
)
def weekly_trend(
    senior_id: int,
    current_user: CurrentUser,
    end_date: date | None = Query(default=None),
):
    service.authorize_senior_access(current_user, senior_id, "daily_summary", "weekly_trend")
    visibility = service.summary_visibility(current_user, senior_id)
    result = service.weekly_trend(senior_id, end_date, visibility)
    service.record_data_access(current_user, senior_id, "weekly_trend")
    return result


# Contacts and Demo calls share the existing messages permission and identity.
from app.contact_calls import ContactCalls  # noqa: E402
from app.contact_schemas import ContactCreate, ContactUpdate, ContactOut, CallCreate, CallUpdate, CallOut  # noqa: E402


@app.get("/api/v1/seniors/{senior_id}/contacts", response_model=list[ContactOut], tags=["Contacts"])
def list_contacts(senior_id: int, current_user: CurrentUser, include_inactive: bool = False):
    return ContactCalls(service).contacts(current_user, senior_id, include_inactive)


@app.post("/api/v1/seniors/{senior_id}/contacts", response_model=ContactOut, status_code=201, tags=["Contacts"])
def create_contact(senior_id: int, payload: ContactCreate, current_user: CurrentUser):
    return ContactCalls(service).create_contact(current_user, senior_id, payload.model_dump())


@app.patch("/api/v1/contacts/{contact_id}", response_model=ContactOut, tags=["Contacts"])
def update_contact(contact_id: int, payload: ContactUpdate, current_user: CurrentUser):
    return ContactCalls(service).update_contact(current_user, contact_id, payload.model_dump(exclude_unset=True))


@app.delete("/api/v1/contacts/{contact_id}", response_model=ContactOut, tags=["Contacts"])
def deactivate_contact(contact_id: int, current_user: CurrentUser):
    return ContactCalls(service).update_contact(current_user, contact_id, {"is_active": False})


@app.get("/api/v1/seniors/{senior_id}/call-records", response_model=list[CallOut], tags=["Demo Calls"])
def list_call_records(senior_id: int, current_user: CurrentUser, limit: int = Query(default=20, ge=1, le=100), before_id: int | None = Query(default=None, gt=0)):
    return ContactCalls(service).calls(current_user, senior_id, limit, before_id)


@app.post("/api/v1/seniors/{senior_id}/call-records", response_model=CallOut, status_code=201, tags=["Demo Calls"])
def create_call_record(senior_id: int, payload: CallCreate, current_user: CurrentUser):
    return ContactCalls(service).create_call(current_user, senior_id, payload.model_dump())


@app.patch("/api/v1/call-records/{call_id}", response_model=CallOut, tags=["Demo Calls"])
def update_call_record(call_id: int, payload: CallUpdate, current_user: CurrentUser):
    return ContactCalls(service).update_call(current_user, call_id, payload.model_dump())


@app.post("/api/v1/auth/register", response_model=PasswordResetRequested, status_code=201, tags=["Authentication"])
def register(payload: RegisterRequest, request: Request, response: Response):
    csrf_guard(request)
    limit_requests(service, "register", request.client.host, settings.registration_limit)
    mailer.validate_mail_settings()
    values = payload.model_dump(exclude={"role"})
    if payload.role == "senior":
        values.pop("relationship_label")
        account = service.register_senior(values)
    else:
        account = service.register_family(values)
    return _registration_email(account)


@app.post("/api/v1/auth/logout-all", status_code=204, tags=["Authentication"])
def logout_all(request: Request, current_user: CurrentUser):
    csrf_guard(request)
    service.revoke_all_auth_sessions(current_user.account_id)
    response = Response(status_code=204)
    clear_refresh_cookie(response)
    return response


@app.get("/api/v1/auth/config", tags=["Authentication"])
def auth_config():
    config = {"demo_mode": settings.demo_mode and settings.app_env == "development"}
    if settings.prescription_pickup_enabled:
        config["prescription_pickup_enabled"] = True
    return config


@app.post("/api/v1/auth/demo", response_model=TokenResponse, tags=["Authentication"])
def demo_login(payload: DemoLoginRequest, request: Request, response: Response):
    csrf_guard(request)
    if not settings.demo_mode or settings.app_env != "development":
        raise HTTPException(404, "展示模式未開啟")
    limit_requests(service, "demo", request.client.host, settings.login_request_limit)
    with transaction(service.session_factory) as db:
        account = db.scalar(select(UserAccount).where(UserAccount.email == f"{payload.role}@vocare.demo", UserAccount.is_active.is_(True)))
        if not account:
            raise AuthenticationError("展示帳號尚未完成 setup")
        identity = service._account_dict(account, db)
    return _token_response(identity, response, service.create_auth_session(identity["account_id"], is_demo=True))


@app.exception_handler(mailer.MailDeliveryError)
async def mail_failure(request: Request, exc: mailer.MailDeliveryError):
    return error_response(request, status_code=503, code="mail_unavailable", message=str(exc))


def _registration_email(account):
    account_recovery.issue_token(service, account["email"], "verify_email")
    return {"message": "驗證信已寄出，請驗證 Email 後登入。"}


def _request_account_email(payload, request, purpose):
    csrf_guard(request)
    source = request.client.host
    # Both address and source are bucketed for existing and unknown accounts.
    limit_requests(service, "mail-source", source, settings.account_email_source_limit)
    limit_requests(service, "mail-address", str(payload.email).strip().lower(), settings.account_email_limit)
    account_recovery.issue_token(service, str(payload.email), purpose)
    return {"message": account_recovery.MESSAGE}


@app.post("/api/v1/auth/email-verification/request", status_code=202, response_model=PasswordResetRequested)
def request_verification(payload: PasswordResetRequest, request: Request):
    return _request_account_email(payload, request, "verify_email")


@app.post("/api/v1/auth/email-verification/confirm", status_code=204)
def confirm_verification(payload: EmailVerificationConfirm, request: Request):
    csrf_guard(request)
    limit_requests(service, "account-confirm", request.client.host, settings.login_request_limit)
    account_recovery.confirm_token(service, payload.token, "verify_email")
    return Response(status_code=204)


@app.post("/api/v1/auth/password-reset/request", status_code=202, response_model=PasswordResetRequested)
def request_reset(payload: PasswordResetRequest, request: Request):
    return _request_account_email(payload, request, "reset_password")


@app.post("/api/v1/auth/password-reset/confirm", status_code=204)
def confirm_reset(payload: PasswordResetConfirm, request: Request):
    return reset_password(payload, request)


@app.get("/metrics", include_in_schema=False)
def metrics(request: Request):
    # Disabled by default; every enabled deployment requires an independent
    # secret. Forwarded IP headers cannot bypass this guard.
    if not settings.metrics_enabled:
        raise HTTPException(404, "Not found")
    supplied = request.headers.get("Authorization", "")
    if len(settings.metrics_token) < 32 or not compare_digest(supplied.encode("utf-8"), ("Bearer " + settings.metrics_token).encode("utf-8")):
        raise HTTPException(403, "Metrics access denied")
    return Response(content=metrics_bytes(), media_type="text/plain; version=0.0.4", headers={"Cache-Control": "no-store"})


@app.post("/api/v1/seniors/{senior_id}/locations", response_model=LocationOut, status_code=201, tags=["Telemetry"])
def create_location(senior_id: int, payload: LocationCreate, current_user: CurrentUser):
    return service.create_telemetry(current_user, senior_id, payload.model_dump(), location=True)


@app.get("/api/v1/seniors/{senior_id}/locations", response_model=list[LocationOut], tags=["Telemetry"])
def list_locations(senior_id: int, current_user: CurrentUser, limit: int = Query(default=20, ge=1, le=100)):
    return service.list_locations(current_user, senior_id, limit)


@app.post("/api/v1/seniors/{senior_id}/device-status", response_model=DeviceStatusOut, status_code=201, tags=["Telemetry"])
def create_device_status(senior_id: int, payload: DeviceStatusCreate, current_user: CurrentUser):
    return service.create_telemetry(current_user, senior_id, payload.model_dump(), location=False)


@app.get("/api/v1/seniors/{senior_id}/device-status/latest", response_model=DeviceStatusOut | None, tags=["Telemetry"])
def latest_device_status(senior_id: int, current_user: CurrentUser):
    return service.latest_device_status(current_user, senior_id)
