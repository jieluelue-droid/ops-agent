"""管理审计。"""

from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import CheckConstraint, Index, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from database.base import TenantRecord, tenant_reference


class AuditLog(TenantRecord):
    """只追加脱敏的管理操作摘要。"""

    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint("actor_type IN ('member', 'system')"),
        CheckConstraint("outcome IN ('success', 'denied', 'failed')"),
        CheckConstraint("jsonb_typeof(changes) = 'object'"),
        UniqueConstraint("tenant_id", "id"),
        tenant_reference("actor_member_id", "tenant_members"),
        CheckConstraint("(actor_type = 'member') = (actor_member_id IS NOT NULL)"),
        Index("audit_by_tenant_time", "tenant_id", text("created_at DESC"), "id"),
        {"implicit_returning": False},
    )

    # 普通成员可追加但不能查阅审计。预先分配主键，避免 INSERT RETURNING 触发读权限检查。
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4, server_default=func.gen_random_uuid())
    actor_member_id: Mapped[UUID | None]
    actor_type: Mapped[str]
    action: Mapped[str]
    target_type: Mapped[str]
    target_id: Mapped[UUID | None]
    request_id: Mapped[str]
    outcome: Mapped[str]
    changes: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    reason_code: Mapped[str | None]
