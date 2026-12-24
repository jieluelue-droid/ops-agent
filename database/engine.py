"""为每个服务进程创建独立的异步连接池。"""

from asyncpg import Connection
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from .config import DatabaseSettings
from .models import Tenant

# 从映射中取得租户表清单，新增业务表时也会自动进入检查范围。
_TENANT_TABLES = tuple(
    table.name
    for table in Tenant.metadata.tables.values()
    if table.name == Tenant.__tablename__ or "tenant_id" in table.c
)


class UnsafeDatabaseRole(RuntimeError):
    """当前数据库角色不满足运行时的权限边界。"""


async def _verify_role(connection: Connection) -> None:
    """每次取出连接都检查角色及租户表，防止旧连接在隔离配置失效后继续工作。"""
    allowed = await connection.fetchval(
        """
        SELECT current_schema() = 'agent'
           AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb)
           AND NOT has_schema_privilege(current_user, 'agent', 'CREATE')
           AND NOT has_any_column_privilege(current_user, 'agent.users', 'SELECT')
           AND NOT has_any_column_privilege(current_user, 'agent.login_sessions', 'SELECT')
           AND NOT EXISTS (
               SELECT FROM unnest($1::text[]) AS expected(name)
               LEFT JOIN pg_class AS c ON c.relnamespace = 'agent'::regnamespace
                                      AND c.relname = expected.name::name
               WHERE c.oid IS NULL OR NOT c.relrowsecurity OR NOT c.relforcerowsecurity
                  OR NOT row_security_active(c.oid)
           )
        FROM pg_roles WHERE rolname = current_user
        """,
        _TENANT_TABLES,
    )
    if not allowed:
        raise UnsafeDatabaseRole("应用账号权限过高或数据库隔离未生效")


async def _verify_auth_role(connection: Connection) -> None:
    """认证账号只处理全局身份和限流，不能读对话、授权租户或改变用户状态。"""
    allowed = await connection.fetchval("""
        SELECT current_schema() = 'agent'
           AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb)
           AND NOT has_schema_privilege(current_user, 'agent', 'CREATE')
           AND NOT has_any_column_privilege(current_user, 'agent.conversations', 'SELECT')
           AND NOT has_any_column_privilege(current_user, 'agent.tenant_members', 'UPDATE')
           AND NOT has_column_privilege(current_user, 'agent.users', 'status', 'UPDATE')
           AND has_column_privilege(current_user, 'agent.users', 'password_hash', 'SELECT')
           AND has_column_privilege(current_user, 'agent.login_sessions', 'token_hash', 'SELECT')
        FROM pg_roles WHERE rolname = current_user
    """)
    if not allowed:
        raise UnsafeDatabaseRole("认证账号权限不符合要求")


def create_engine(settings: DatabaseSettings, *, authentication: bool = False) -> AsyncEngine:
    """认证与业务分别使用受限账号和独立连接池，首次使用时才连接。"""
    engine = create_async_engine(
        settings.auth_url() if authentication else settings.url(),
        pool_size=settings.auth_pool_size if authentication else settings.pool_size,
        max_overflow=0 if authentication else settings.max_overflow,
        pool_timeout=settings.pool_timeout,
        pool_recycle=settings.pool_recycle,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={
            "timeout": settings.connect_timeout,
            "command_timeout": settings.command_timeout,
            "ssl": settings.ssl,
            "server_settings": {
                "application_name": "ops-agent-auth" if authentication else "ops-agent",
                "search_path": "agent",
                "timezone": "UTC",
            },
        },
    )

    @event.listens_for(engine.sync_engine, "checkout")
    def verify_login(connection, _record, _proxy):
        """使用原生驱动检查登录权限，避免留下未提交的初始化事务。"""
        connection.run_async(_verify_auth_role if authentication else _verify_role)

    return engine
