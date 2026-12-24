"""邮箱注册、登录、当前用户与退出接口。"""

import logging

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from database.session import AuthenticationUnavailable

from .dependencies import SESSION_COOKIE, CurrentUser, require_safe_request
from .limits import RateLimited
from .schemas import AuthError, Login, Registration, UserProfile
from .service import AuthService

logger = logging.getLogger("agent.auth")
_NO_STORE = {"Cache-Control": "no-store"}


class AuthRoute(APIRoute):
    """隐藏认证错误中的请求原文，避免 FastAPI 在校验失败时回显密码。"""

    def get_route_handler(self):
        """为认证接口统一处理安全的校验提示和频率限制。"""
        handle = super().get_route_handler()

        async def protected(request: Request) -> Response:
            """只返回固定的字段提示，不向客户端返回校验异常中的 input 或上下文。"""
            try:
                require_safe_request(request)
                response = await handle(request)
            except RequestValidationError as exc:
                field = exc.errors()[0]["loc"][-1]
                hints = {
                    "email": "邮箱格式不正确",
                    "display_name": "显示名称需为 1 至 80 个可打印字符",
                    "password": "密码格式不正确，注册密码需为 12 至 128 个字符",
                }
                raise HTTPException(
                    422, hints.get(field, "请检查请求字段与格式"), headers=_NO_STORE
                ) from None
            except RateLimited as exc:
                raise HTTPException(
                    429, "请求过于频繁，请稍后重试", headers={**_NO_STORE, "Retry-After": str(exc.args[0])}
                ) from None
            except HTTPException as exc:
                exc.headers = {**(exc.headers or {}), **_NO_STORE}
                raise
            response.headers.update(_NO_STORE)
            return response

        return protected


router = APIRouter(
    prefix="/auth",
    tags=["用户认证"],
    route_class=AuthRoute,
    responses={
        403: {"model": AuthError, "description": "请求来源、连接方式或注册策略不允许此操作"},
        503: {"model": AuthError, "description": "认证服务暂时不可用"},
    },
)
_CREDENTIAL_ERRORS = {
    422: {"model": AuthError, "description": "邮箱、密码或请求格式不正确"},
    429: {
        "model": AuthError,
        "description": "请求过于频繁",
        "headers": {"Retry-After": {"description": "等待秒数", "schema": {"type": "integer"}}},
    },
}


def _source(request: Request) -> str:
    """使用服务端解析的客户端地址，不直接信任请求携带的转发头。"""
    return request.client.host if request.client else "unknown"


def _cookie_options(request: Request) -> dict:
    """HTTPS 始终使用 Secure，本地 HTTP 调试可以通过配置显式要求 Secure。"""
    return {
        "key": SESSION_COOKIE,
        "path": "/",
        "httponly": True,
        "samesite": "strict",
        "secure": request.url.scheme == "https" or request.state.auth.settings.cookie_secure,
    }


@router.post(
    "/register",
    status_code=201,
    responses={**_CREDENTIAL_ERRORS, 409: {"model": AuthError, "description": "邮箱已注册"}},
)
async def register(data: Registration, request: Request) -> UserProfile:
    """注册账号并创建本人的个人空间和默认助手。成功后请调用登录接口。"""
    service: AuthService = request.state.auth
    if not service.settings.allow_registration:
        raise HTTPException(403, "当前未开放注册")
    user = await service.register(data, _source(request))
    if user is None:
        raise HTTPException(409, "该邮箱已注册")
    return user


@router.post(
    "/login",
    responses={**_CREDENTIAL_ERRORS, 401: {"model": AuthError, "description": "邮箱或密码不正确"}},
)
async def login(data: Login, request: Request, response: Response) -> UserProfile:
    """登录并写入 HttpOnly Cookie。Swagger 在同一来源下会自动携带它。"""
    service: AuthService = request.state.auth
    result = await service.login(data, _source(request), request.cookies.get(SESSION_COOKIE))
    if result is None:
        raise HTTPException(401, "邮箱或密码不正确")
    response.set_cookie(
        value=result.token, max_age=service.settings.session_ttl_seconds, **_cookie_options(request)
    )
    return result.user


@router.get("/me", responses={401: {"model": AuthError, "description": "未登录或登录已失效"}})
async def me(user: CurrentUser) -> UserProfile:
    """查询当前登录账号，仅返回可公开的个人资料。"""
    return user


@router.post("/logout", status_code=204)
async def logout(request: Request) -> Response:
    """撤销当前登录并删除浏览器 Cookie。重复退出依旧成功。"""
    await request.state.auth.logout(request.cookies.get(SESSION_COOKIE))
    response = Response(status_code=204)
    response.delete_cookie(**_cookie_options(request))
    return response


def mount_auth(app: FastAPI) -> None:
    """挂载用户认证和认证存储的统一异常处理，覆盖需要登录的会话接口。"""
    app.include_router(router)

    @app.exception_handler(AuthenticationUnavailable)
    async def unavailable(_request: Request, exc: AuthenticationUnavailable):
        """数据库异常只记录类型，避免把凭据、连接信息或 SQL 暴露给客户端。"""
        logger.error("认证存储不可用 (%s)", exc)
        return JSONResponse({"detail": "认证服务暂时不可用"}, status_code=503, headers=_NO_STORE)
