"""短事务和数据库就绪探测，不依赖 HTTP 请求或模型状态。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import cache

import asyncpg
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, async_sessionmaker

from .config import ROOT, DatabaseSettings
from .engine import UnsafeDatabaseRole, create_engine
from .tenant import TenantContext, bind_tenant

# 对应 sql/008_auth.sql。就绪探测逐列核对完整授权，正常请求只检查连接的角色边界。
_AUTH_READY = text("""
    SELECT NOT EXISTS (
        SELECT FROM (VALUES
            ('agent.users', 'SELECT', 'id,email_normalized,display_name,status,password_hash'),
            ('agent.users', 'INSERT', 'email_normalized,display_name,password_hash'),
            ('agent.users', 'UPDATE', 'last_login_at,updated_at,password_hash'),
            ('agent.login_sessions', 'SELECT', 'id,user_id,token_hash,expires_at,revoked_at,last_seen_at'),
            ('agent.login_sessions', 'INSERT', 'user_id,token_hash,expires_at,last_seen_at'),
            ('agent.login_sessions', 'UPDATE', 'revoked_at,last_seen_at,updated_at')
        ) AS required(relation, action, fields)
        CROSS JOIN LATERAL string_to_table(fields, ',') AS field(name)
        WHERE has_column_privilege(current_user, relation, name, action) IS NOT TRUE
    ) AND NOT EXISTS (
        SELECT FROM unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE']) AS required(action)
        WHERE has_table_privilege(current_user, 'agent.auth_rate_limits', action) IS NOT TRUE
    )
""")


_WORKSPACE_TRIGGERS = text("""
    SELECT NOT EXISTS (
        SELECT FROM (VALUES
            ('agent.users', 'create_personal_workspace'),
            ('agent.tenant_members', 'guard_membership'),
            ('agent.tenant_members', 'seed_workspace_agent')
        ) AS expected(rel, trigger_name)
        WHERE NOT EXISTS (
            SELECT FROM pg_catalog.pg_trigger t
            WHERE t.tgrelid = to_regclass(expected.rel) AND t.tgname = expected.trigger_name
              AND t.tgenabled IN ('O', 'A') AND NOT t.tgisinternal
        )
    )
""")


class AuthenticationUnavailable(RuntimeError):
    """认证存储不可用，调用方不能把基础设施异常当成凭据错误。"""


@cache
def _head_revision() -> str:
    """从随应用发布的迁移目录取得期望版本，避免在代码里重复填写版本号。"""
    scripts = ScriptDirectory.from_config(Config(str(ROOT / "alembic.ini")))
    return scripts.get_current_head()


class Database:
    """连接池由应用持有，每次业务操作独立创建会话与事务。"""

    def __init__(self, settings: DatabaseSettings):
        """禁止事务外隐式发起 SQL，也禁止复用已经离开作用域的旧会话。"""
        self.engine = create_engine(settings)
        self._auth_engine = create_engine(settings, authentication=True)
        self._sessions = async_sessionmaker(
            self.engine,
            expire_on_commit=False,
            autobegin=False,
            close_resets_only=False,
        )

    @asynccontextmanager
    async def authentication(self) -> AsyncIterator[AsyncConnection]:
        """仅供认证模块在选定租户前访问全局账号，关闭时自动提交或回滚。"""
        try:
            async with self._auth_engine.begin() as connection:
                yield connection
        except (
            OSError,
            SQLAlchemyError,
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            UnsafeDatabaseRole,
        ) as exc:
            raise AuthenticationUnavailable(type(exc).__name__) from exc

    @asynccontextmanager
    async def registration(self) -> AsyncIterator[AsyncConnection]:
        """在注册提交前检查空间初始化触发器，缺少任意一项就回滚用户和空间。"""
        async with self.authentication() as connection:
            yield connection
            if await connection.scalar(_WORKSPACE_TRIGGERS) is not True:
                raise AuthenticationUnavailable("WorkspaceInitializationUnavailable")

    @asynccontextmanager
    async def transaction(self, identity: TenantContext) -> AsyncIterator[AsyncSession]:
        """先核实成员，再交出会话。正常退出时提交，异常或取消时回滚。"""
        async with self._sessions.begin() as session:
            await bind_tenant(session, identity)
            yield session

    async def ready(self) -> bool:
        """核对业务库迁移版本、空间初始化和认证连接权限，不写入数据。"""
        try:
            async with self.engine.connect() as connection:
                result = await connection.execute(text("SELECT version_num FROM agent.alembic_version"))
                if result.scalar_one_or_none() != _head_revision():
                    return False
                if await connection.scalar(_WORKSPACE_TRIGGERS) is not True:
                    return False
            async with self._auth_engine.connect() as connection:
                return await connection.scalar(_AUTH_READY) is True
        except (
            OSError,
            SQLAlchemyError,
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            UnsafeDatabaseRole,
        ):
            return False

    async def close(self) -> None:
        """服务关闭时释放两个连接池。"""
        try:
            await self._auth_engine.dispose()
        finally:
            await self.engine.dispose()
