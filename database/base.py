"""数据库的通用字段和类型。数据库结构由 sql/ 和 Alembic 管理。"""

from datetime import datetime
from typing import Any, ClassVar
from uuid import UUID

from sqlalchemy import DateTime, Double, ForeignKey, ForeignKeyConstraint, Text, func
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """主键与创建时间均由 PostgreSQL 生成，时间统一带时区。"""

    type_annotation_map: ClassVar[dict] = {
        str: Text,
        float: Double,
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB(none_as_null=True),
        list[str]: ARRAY(Text),
    }

    id: Mapped[UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), sort_order=100)


class MutableRecord:
    """通过 ORM 更新可变记录时一起刷新更新时间。"""

    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(),
        onupdate=func.now(),
        sort_order=101,
    )


class TenantRecord(Base):
    """所有租户内的记录都显式保存租户 ID。"""

    __abstract__ = True

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"))


def tenant_reference(column: str, target: str) -> ForeignKeyConstraint:
    """把租户 ID 一并放入外键，避免引用另一家企业的记录。"""
    return ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{target}.tenant_id", f"{target}.id"],
    )
