"""短事务和数据库就绪探测，不依赖 HTTP 请求或模型状态。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import cache

import asyncpg
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .config import ROOT, DatabaseSettings
from .engine import UnsafeDatabaseRole, create_engine
from .tenant import TenantContext, bind_tenant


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
        self._sessions = async_sessionmaker(
            self.engine,
            expire_on_commit=False,
            autobegin=False,
            close_resets_only=False,
        )

    @asynccontextmanager
    async def transaction(self, identity: TenantContext) -> AsyncIterator[AsyncSession]:
        """先核实成员，再交出会话。正常退出时提交，异常或取消时回滚。"""
        async with self._sessions.begin() as session:
            await bind_tenant(session, identity)
            yield session

    async def ready(self) -> bool:
        """验证应用可以读取已迁移到当前版本的数据库，不创建表、不改变数据。"""
        try:
            async with self.engine.connect() as connection:
                result = await connection.execute(text("SELECT version_num FROM agent.alembic_version"))
                return result.scalar_one_or_none() == _head_revision()
        except (
            OSError,
            SQLAlchemyError,
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            UnsafeDatabaseRole,
        ):
            return False

    async def close(self) -> None:
        """在应用退出时释放连接池中的空闲连接。"""
        await self.engine.dispose()
