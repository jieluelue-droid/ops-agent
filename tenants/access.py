"""空间选择与有效成员校验。只使用通过登录依赖得到的真实用户。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from auth import CurrentUser
from database import Database, TenantAccessDenied, TenantContext
from database.engine import UnsafeDatabaseRole

from .schemas import Workspace


@asynccontextmanager
async def translate_errors():
    """把数据库拒绝、并发冲突和存储故障映射为公开错误，不回传 SQL 或凭据。"""
    try:
        yield
    except TenantAccessDenied:
        raise HTTPException(404, "空间不存在或已无访问权限") from None
    except (
        OSError,
        SQLAlchemyError,
        asyncpg.PostgresError,
        asyncpg.InterfaceError,
        UnsafeDatabaseRole,
    ) as exc:
        cause = exc.orig if isinstance(exc, DBAPIError) else exc
        code = getattr(cause, "sqlstate", None)
        status, detail = {
            "P2001": (404, "目标不存在或已失效"),
            "P2002": (409, "当前状态不允许此操作，请刷新后重试"),
            "23505": (409, "记录已存在"),
            "42501": (403, "没有操作权限"),
        }.get(code, (503, "空间服务暂时不可用"))
        raise HTTPException(status, detail) from None


@asynccontextmanager
async def directory(db: Database, user_id: UUID) -> AsyncIterator[AsyncConnection]:
    """还没有成员编号时，只绑定本次登录的全局身份，调用受限的空间目录函数。"""
    async with translate_errors(), db.engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.user_id', :user, true)"), {"user": str(user_id)})
        yield conn


async def lookup(conn: AsyncConnection, tenant_id: UUID | None) -> Workspace:
    """缺省路径只选个人空间，绝不把第一个可见企业当作默认值。"""
    result = await conn.execute(
        text("""SELECT * FROM agent.my_workspaces(CAST(:tenant AS uuid))
                WHERE CAST(:tenant AS uuid) IS NOT NULL OR is_default"""),
        {"tenant": tenant_id},
    )
    row = result.mappings().one_or_none()
    if row is None:
        raise TenantAccessDenied
    return Workspace.model_validate(row)


@dataclass(frozen=True)
class Access:
    """本次业务请求独立持有的可信身份，避免在登录态或全局变量中切换空间。"""

    db: Database
    space: Workspace
    identity: TenantContext

    @asynccontextmanager
    async def transaction(self):
        """按用户、空间、成员三项重新绑定和校验，事务退出后归还连接。"""
        async with translate_errors(), self.db.transaction(self.identity) as session:
            yield session


async def resolve(request: Request, user: CurrentUser, tenant_id: UUID) -> Access:
    """按路径上的空间编号取得有效成员。"""
    return await _resolve(request, user.id, tenant_id)


async def personal(request: Request, user: CurrentUser) -> Access:
    """旧版会话入口只使用本人的个人空间。"""
    return await _resolve(request, user.id, None)


async def _resolve(request: Request, user_id: UUID, tenant_id: UUID | None) -> Access:
    """从服务端路由选空间，忽略客户端对身份的主张，冲突的请求头直接拒绝。"""
    db = request.state.database
    async with directory(db, user_id) as conn:
        workspace = await lookup(conn, tenant_id)
    for header, expected in (("x-tenant-id", workspace.id), ("x-member-id", workspace.member_id)):
        values = request.headers.getlist(header)
        if values and values != [str(expected)]:
            raise HTTPException(403, "空间身份不一致")
    return Access(db, workspace, workspace.identity(user_id))


CurrentSpace = Annotated[Access, Depends(resolve)]
