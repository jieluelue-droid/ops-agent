"""基于会话 Cookie 的访问校验。"""

import hashlib
import secrets

from fastapi import HTTPException, Request, Response

SESSION_COOKIE = "ops_session"
SESSION_MAX_AGE = 30 * 24 * 60 * 60


def _owner(cookie: str) -> str:
    return hashlib.sha256(cookie.encode()).hexdigest()


def request_owner(request: Request) -> str:
    cookie = request.cookies.get(SESSION_COOKIE)
    if not cookie:
        raise HTTPException(401, "需要有效的用户凭证")
    owner = _owner(cookie)
    asserted = request.headers.get("X-User-Id")
    if asserted is not None and asserted != owner:
        raise HTTPException(403, "userId 与已认证主体不一致")
    return owner


def ensure_session(request: Request, response: Response) -> str:
    cookie = request.cookies.get(SESSION_COOKIE) or secrets.token_urlsafe(32)
    response.set_cookie(
        SESSION_COOKIE, cookie, httponly=True, samesite="strict", max_age=SESSION_MAX_AGE
    )
    return _owner(cookie)
