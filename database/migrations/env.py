"""Alembic 通过独立账号执行 PostgreSQL 迁移，不复用应用连接池。"""

import asyncio

from alembic import context
from sqlalchemy import Connection, pool, text
from sqlalchemy.ext.asyncio import create_async_engine

from database import models  # noqa: F401  注册所有表，供 alembic check 比对。
from database.base import Base
from database.config import MigrationSettings


def run_offline() -> None:
    """输出可供审阅的 SQL，不要求数据库可用，也不加载登录凭据。"""
    context.configure(
        dialect_name="postgresql",
        target_metadata=Base.metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.execute("SET LOCAL search_path = agent")
        context.run_migrations()


def run_migrations(connection: Connection) -> None:
    """使用单个事务执行 DDL 和版本登记，按数据库串行化并发迁移。"""
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        compare_type=True,
        compare_server_default=True,
    )
    with context.begin_transaction():
        connection.execute(text("SET LOCAL lock_timeout = '15s'"))
        connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('ops_agent:alembic'))"))
        if connection.scalar(text("SELECT current_schema()")) != "agent":
            raise RuntimeError("请先初始化 agent 模式并授权给迁移账号")
        context.run_migrations()


async def run_online() -> None:
    """连接迁移账号，迁移失败时也会释放连接。"""
    settings = MigrationSettings()
    engine = create_async_engine(
        settings.url(),
        poolclass=pool.NullPool,
        hide_parameters=True,
        connect_args={
            "timeout": settings.connect_timeout,
            "ssl": settings.ssl,
            "server_settings": {"search_path": "agent", "application_name": "ops-agent-migration"},
        },
    )
    try:
        async with engine.connect() as connection:
            await connection.run_sync(run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
