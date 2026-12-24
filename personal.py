import os
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from agent import Agent
from auth import AuthService, AuthSettings, mount_auth
from conversations.routes import mount_conversations
from conversations.store import MemoryStore
from database import Database, DatabaseSettings
from plugins import DEFAULT_PROFILE, load_profile
from plugins.builtin import DEFAULT_MODEL_CONFIG

__all__ = ["DEFAULT_MODEL_CONFIG", "build_personal_app", "create_app", "create_auth_app"]


def create_auth_app(
    *, database_settings: DatabaseSettings | None = None, auth_settings: AuthSettings | None = None
) -> FastAPI:
    """单独启动认证、Swagger 和健康检查，不加载模型或工具。"""

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        """在当前服务事件循环内管理连接池，供路由通过 request.state.database 访问。"""
        database = Database(database_settings or DatabaseSettings())
        try:
            auth = AuthService(database, auth_settings or AuthSettings())
            yield {"database": database, "auth": auth}
        finally:
            await database.close()

    app = FastAPI(title="个人 Agent", redoc_url=None, lifespan=lifespan)

    @app.get("/health")
    def health():
        """报告服务进程是否可用。"""
        return {"status": "ok", "service": "agent"}

    @app.get("/ready", responses={503: {"description": "数据库不可用或版本不符"}})
    async def ready(request: Request):
        """使用应用账号验证数据库就绪状态，响应中不暴露连接信息。"""
        if not await request.state.database.ready():
            return JSONResponse({"status": "unavailable", "database": "unavailable"}, status_code=503)
        return {"status": "ok", "database": "ok"}

    mount_auth(app)
    return app


def build_personal_app(
    model,
    tools,
    *,
    instructions="",
    scope_resolver=None,
    plugins=None,
    max_steps=8,
    max_seconds=20,
    max_tool_calls=None,
    parallel_tools=None,
    database_settings: DatabaseSettings | None = None,
    auth_settings: AuthSettings | None = None,
):
    """每个任务创建独立 Agent，共用模型、工具清单和任务插件工厂。"""
    app = create_auth_app(database_settings=database_settings, auth_settings=auth_settings)
    app.state.agent_factory = partial(
        Agent,
        model,
        tools,
        instructions=instructions,
        scope_resolver=scope_resolver,
        plugins=plugins,
        max_steps=max_steps,
        max_seconds=max_seconds,
        max_tool_calls=max_tool_calls,
        parallel_tools=getattr(model, "parallel_tool_calls", False)
        if parallel_tools is None
        else parallel_tools,
    )
    mount_conversations(app, MemoryStore(), app.state.agent_factory)
    return app


def create_app(
    *,
    local_tools=(),
    scope_resolver=None,
    profile_path=None,
    registry=None,
    mcp_stdio=None,
    database_settings: DatabaseSettings | None = None,
    auth_settings: AuthSettings | None = None,
):
    """按配置装配应用，只有宿主在 mcp_stdio 登记的进程才可由 MCP 插件启动。"""
    path = Path(profile_path or os.getenv("AGENT_PROFILE") or DEFAULT_PROFILE)
    options = load_profile(path, registry=registry, local_tools=local_tools, mcp_stdio=mcp_stdio)
    return build_personal_app(
        **options,
        instructions=os.getenv("AGENT_P0_INSTRUCTIONS", ""),
        scope_resolver=scope_resolver,
        database_settings=database_settings,
        auth_settings=auth_settings,
    )
