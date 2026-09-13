from fastapi import HTTPException, Request, Response
from app.config import settings


def csrf_guard(request: Request):
    # A required custom header forces CORS preflight. Also reject foreign
    # Origins explicitly; SameSite alone is not our CSRF protection.
    origin = request.headers.get("origin")
    if request.headers.get("x-vocare-csrf") != "1" or (origin and origin not in settings.allowed_origins):
        raise HTTPException(403, "請從允許的 VoCare 網頁操作")


def set_refresh_cookie(response: Response, token: str, max_age: int):
    response.set_cookie(settings.refresh_cookie_name, token, max_age=max_age, httponly=True, secure=settings.app_env in {"production", "staging"}, samesite="strict", path="/api/v1/auth")
    response.headers["Cache-Control"] = "no-store"


def clear_refresh_cookie(response: Response):
    response.delete_cookie(settings.refresh_cookie_name, path="/api/v1/auth", httponly=True, secure=settings.app_env in {"production", "staging"}, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
