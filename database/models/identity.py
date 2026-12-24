"""账号、登录和成员关系。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, ForeignKey, Index, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from database.base import Base, MutableRecord, TenantRecord


class Tenant(MutableRecord, Base):
    """企业租户，保存全局唯一的短名和租户级设置。"""

    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("btrim(slug) <> ''"),
        CheckConstraint("status IN ('active', 'suspended', 'closed')"),
        CheckConstraint("jsonb_typeof(settings) = 'object'"),
    )

    slug: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="active")
    settings: Mapped[dict[str, Any]] = mapped_column(server_default="{}")


class User(MutableRecord, Base):
    """全局登录账号，同一账号可以加入多家企业。"""

    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("btrim(email_normalized) <> ''"),
        CheckConstraint("status IN ('active', 'disabled')"),
    )

    email_normalized: Mapped[str] = mapped_column(unique=True)
    display_name: Mapped[str]
    password_hash: Mapped[str]
    status: Mapped[str] = mapped_column(server_default="active")
    last_login_at: Mapped[datetime | None]


class TenantMember(MutableRecord, TenantRecord):
    """用户在一家企业内的角色和成员状态。"""

    __tablename__ = "tenant_members"
    __table_args__ = (
        CheckConstraint("role IN ('owner', 'admin', 'member')"),
        CheckConstraint("status IN ('active', 'suspended', 'revoked')"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "user_id"),
        CheckConstraint("(status = 'revoked') = (revoked_at IS NOT NULL)"),
        Index("tenant_members_by_user", "user_id", "status", "tenant_id"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    role: Mapped[str] = mapped_column(server_default="member")
    status: Mapped[str] = mapped_column(server_default="active")
    joined_at: Mapped[datetime] = mapped_column(server_default=func.now())
    revoked_at: Mapped[datetime | None]


class LoginSession(MutableRecord, Base):
    """浏览器登录会话，只保存令牌摘要。"""

    __tablename__ = "login_sessions"
    __table_args__ = (
        CheckConstraint("expires_at > created_at"),
        Index(
            "login_sessions_by_user", "user_id", "expires_at", postgresql_where=text("revoked_at IS NULL")
        ),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    token_hash: Mapped[str] = mapped_column(unique=True)
    expires_at: Mapped[datetime]
    revoked_at: Mapped[datetime | None]
    last_seen_at: Mapped[datetime | None]


class AuthRateLimit(MutableRecord, Base):
    """登录和注册在多个进程间共享的短期限流窗口。"""

    __tablename__ = "auth_rate_limits"
    __table_args__ = (
        CheckConstraint("attempts > 0"),
        Index("auth_rate_limits_expiry", "expires_at"),
    )

    bucket_hash: Mapped[str] = mapped_column(unique=True)
    attempts: Mapped[int]
    expires_at: Mapped[datetime]
