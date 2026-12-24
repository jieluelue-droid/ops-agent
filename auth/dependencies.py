"""FastAPI 认证依赖。业务路由只能使用服务端验证过的当前用户。"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, Response
from fastapi.security import APIKeyCookie

from .schemas import UserProfile

SESSION_COOKIE = "ops_session"
_cookie = APIKeyCookie(name=SESSION_COOKIE, auto_error=False, scheme_name="LoginCookie")
_NO_STORE = {"Cache-Control": "no-store"}


def require_safe_request(request: Request) -> None:
    """核对 HTTPS 设置并拒绝浏览器跨站写入，允许无浏览器来源头的 API 客户端。"""
    if request.state.auth.settings.cookie_secure and request.url.scheme != "https":
        raise HTTPException(403, "请通过 HTTPS 访问", headers=_NO_STORE)
    if request.method in {"GET", "HEAD", "OPTIONS"}:
        return
    origins = request.headers.getlist("origin")
    expected = f"{request.url.scheme}://{request.url.netloc}"
    site = request.headers.get("sec-fetch-site")
    if (origins and origins != [expected]) or site not in (None, "same-origin", "none"):
        raise HTTPException(403, "不允许跨来源操作", headers=_NO_STORE)


async def current_user(
    request: Request, response: Response, token: Annotated[str | None, Depends(_cookie)]
) -> UserProfile:
    """每次访问都从数据库验证登录。外部传来的用户 ID 只可校对，不能代替登录。"""
    require_safe_request(request)
    user = await request.state.auth.current(token)
    if user is None:
        raise HTTPException(401, "请先登录或重新登录", headers=_NO_STORE)
    asserted = request.headers.getlist("x-user-id")
    if asserted and asserted != [str(user.id)]:
        raise HTTPException(403, "用户身份不一致", headers=_NO_STORE)
    response.headers.update(_NO_STORE)
    return user


CurrentUser = Annotated[UserProfile, Depends(current_user)]
