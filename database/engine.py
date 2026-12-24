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


def create_engine(settings: DatabaseSettings) -> AsyncEngine:
    """创建有容量上限和超时的连接池，首次使用时才连接数据库。"""
    engine = create_async_engine(
        settings.url(),
        pool_size=settings.pool_size,
        max_overflow=settings.max_overflow,
        pool_timeout=settings.pool_timeout,
        pool_recycle=settings.pool_recycle,
        pool_pre_ping=True,
        hide_parameters=True,
        connect_args={
            "timeout": settings.connect_timeout,
            "command_timeout": settings.command_timeout,
            "ssl": settings.ssl,
            "server_settings": {
                "application_name": "ops-agent",
                "search_path": "agent",
                "timezone": "UTC",
            },
        },
    )

    @event.listens_for(engine.sync_engine, "checkout")
    def verify_login(connection, _record, _proxy):
        """使用原生驱动检查登录权限，避免留下未提交的初始化事务。"""
        connection.run_async(_verify_role)

    return engine
