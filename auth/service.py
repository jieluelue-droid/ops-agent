"""全局账号认证。所有身份查询使用认证连接，不依赖租户或客户端提供的用户 ID。"""

import hashlib
import re
import secrets
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection

from database import Database
from database.models import LoginSession, User

from .config import AuthSettings
from .limits import check_rate
from .passwords import Passwords
from .schemas import Login, Registration, UserProfile

_PUBLIC = (User.id, User.email_normalized.label("email"), User.display_name)


@dataclass(frozen=True)
class LoginResult:
    """令牌只用于设置 Cookie，不进入资料响应和对象的日志表示。"""

    user: UserProfile
    token: str = field(repr=False)


def token_digest(token: str | None) -> str | None:
    """只接受宿主生成的 32 字节 URL 安全令牌，查询和存储都使用其摘要。"""
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    return hashlib.sha256(token.encode("ascii")).hexdigest()


async def _revoke(conn: AsyncConnection, digest: str) -> None:
    """在当前事务中撤销对应登录，其他设备和已撤销的记录保持不变。"""
    await conn.execute(
        update(LoginSession)
        .where(LoginSession.token_hash == digest, LoginSession.revoked_at.is_(None))
        .values(revoked_at=func.now())
    )


class AuthService:
    """负责一个应用实例中的注册、登录、身份核验和退出。"""

    def __init__(self, database: Database, settings: AuthSettings):
        """复用认证池和有上限的密码计算资源。"""
        self.db = database
        self.settings = settings
        self.passwords = Passwords(settings.hash_concurrency)

    async def register(self, data: Registration, source: str) -> UserProfile | None:
        """在同一事务注册账号、创建个人空间和默认助手。并发重复注册由唯一键处理。"""
        await check_rate(self.db, self.settings, source)
        encoded = await self.passwords.hash(data.password)
        statement = (
            insert(User)
            .values(
                email_normalized=data.email,
                display_name=data.display_name or data.email.split("@")[0],
                password_hash=encoded,
            )
            .on_conflict_do_nothing(index_elements=[User.email_normalized])
            .returning(*_PUBLIC)
        )
        async with self.db.registration() as conn:
            row = (await conn.execute(statement)).mappings().one_or_none()
        return UserProfile.model_validate(row) if row else None

    async def login(self, data: Login, source: str, previous: str | None) -> LoginResult | None:
        """校验输入后再次检查账号，原子更新登录时间、替换当前浏览器的旧令牌。"""
        await check_rate(self.db, self.settings, source, data.email)
        async with self.db.authentication() as conn:
            stored = await conn.scalar(
                select(User.password_hash).where(
                    User.email_normalized == data.email, User.status == "active"
                )
            )
        # 密码计算期间不占用数据库连接。未知、停用和密码错误的账号返回相同的失败结果。
        if not await self.passwords.verify(data.password, stored) or not stored:
            return None
        statement = (
            update(User)
            .where(
                User.email_normalized == data.email, User.password_hash == stored, User.status == "active"
            )
            .values(last_login_at=func.now())
            .returning(*_PUBLIC)
        )
        if self.passwords.needs_rehash(stored):
            statement = statement.values(password_hash=await self.passwords.hash(data.password))
        token = secrets.token_urlsafe(32)
        async with self.db.authentication() as conn:
            row = (await conn.execute(statement)).mappings().one_or_none()
            if row is None:
                return None
            if digest := token_digest(previous):
                await _revoke(conn, digest)
            await conn.execute(
                insert(LoginSession)
                .inline()
                .values(
                    user_id=row["id"],
                    token_hash=token_digest(token),
                    last_seen_at=func.now(),
                    expires_at=func.now() + timedelta(seconds=self.settings.session_ttl_seconds),
                )
            )
        return LoginResult(UserProfile.model_validate(row), token)

    async def current(self, token: str | None) -> UserProfile | None:
        """核验令牌、有效期、撤销和账号状态；按分钟更新活跃时间，不延长有效期。"""
        digest = token_digest(token)
        if not digest:
            return None
        stale = or_(
            LoginSession.last_seen_at.is_(None),
            LoginSession.last_seen_at < func.now() - timedelta(minutes=1),
        )
        valid = (
            LoginSession.token_hash == digest,
            LoginSession.revoked_at.is_(None),
            LoginSession.expires_at > func.now(),
        )
        async with self.db.authentication() as conn:
            statement = (
                select(*_PUBLIC, stale.label("touch"))
                .join(LoginSession, LoginSession.user_id == User.id)
                .where(*valid, User.status == "active")
            )
            row = (await conn.execute(statement)).mappings().one_or_none()
            if row is None:
                return None
            if row["touch"]:
                await conn.execute(
                    update(LoginSession).where(*valid, stale).values(last_seen_at=func.now())
                )
            return UserProfile.model_validate(row)

    async def logout(self, token: str | None) -> None:
        """撤销数据库中的当前登录。重复退出时不产生新记录。"""
        if digest := token_digest(token):
            async with self.db.authentication() as conn:
                await _revoke(conn, digest)
