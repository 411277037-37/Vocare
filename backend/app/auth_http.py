from fastapi import HTTPException, Request, Response
from app.config import settings


def csrf_guard(request: Request):
    # A required custom header forces CORS preflight. Also reject foreign
    # Origins explicitly; SameSite alone is not our CSRF protection.
    origin = request.headers.get("origin")
    if request.headers.get("x-vocare-csrf") != "1" or (origin and origin not in settings.allowed_origins):
        raise HTTPException(403, "請從允許的 VoCare 網頁操作")


def set_refresh_cookie(response: Response, token: str, max_age: int):
    response.set_cookie(settings.refresh_cookie_name, token, max_age=max_age, httponly=True, secure=settings.refresh_cookie_secure or settings.app_env in {"production", "staging"}, samesite=settings.refresh_cookie_samesite, path=settings.refresh_cookie_path, domain=settings.refresh_cookie_domain or None)
    response.headers["Cache-Control"] = "no-store"


def clear_refresh_cookie(response: Response):
    response.delete_cookie(settings.refresh_cookie_name, path=settings.refresh_cookie_path, domain=settings.refresh_cookie_domain or None, httponly=True, secure=settings.refresh_cookie_secure or settings.app_env in {"production", "staging"}, samesite=settings.refresh_cookie_samesite)
    response.headers["Cache-Control"] = "no-store"
