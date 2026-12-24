"""租户的 Agent 版本和资源。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import CheckConstraint, Index, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from database.base import MutableRecord, TenantRecord, tenant_reference


class Agent(MutableRecord, TenantRecord):
    """租户内的助手身份与可用角色。"""

    __tablename__ = "agents"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'disabled', 'archived')"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "code"),
        tenant_reference("created_by_member_id", "tenant_members"),
        CheckConstraint("allowed_roles <@ ARRAY['owner', 'admin', 'member']"),
    )

    code: Mapped[str]
    name: Mapped[str]
    description: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="active")
    allowed_roles: Mapped[list[str]] = mapped_column(
        server_default=text("ARRAY['owner', 'admin', 'member']")
    )
    created_by_member_id: Mapped[UUID]


class AgentVersion(MutableRecord, TenantRecord):
    """任务绑定的配置版本、插件与执行预算。"""

    __tablename__ = "agent_versions"
    __table_args__ = (
        CheckConstraint("version_no > 0"),
        CheckConstraint("status IN ('draft', 'published', 'retired')"),
        CheckConstraint("jsonb_typeof(plugin_options) = 'object'"),
        CheckConstraint("max_steps > 0"),
        CheckConstraint("max_seconds > 0 AND max_seconds < 'Infinity'"),
        CheckConstraint("max_tool_calls > 0"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "agent_id", "id"),
        UniqueConstraint("tenant_id", "agent_id", "version_no"),
        tenant_reference("agent_id", "agents"),
        tenant_reference("created_by_member_id", "tenant_members"),
        CheckConstraint("status <> 'published' OR published_at IS NOT NULL"),
        Index(
            "agent_one_published_version",
            "tenant_id",
            "agent_id",
            unique=True,
            postgresql_where=text("status = 'published'"),
        ),
    )

    agent_id: Mapped[UUID]
    version_no: Mapped[int]
    status: Mapped[str] = mapped_column(server_default="draft")
    instructions: Mapped[str] = mapped_column(server_default="")
    loop_plugin: Mapped[str]
    context_plugin: Mapped[str]
    evidence_plugin: Mapped[str | None]
    plugin_options: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    max_steps: Mapped[int]
    max_seconds: Mapped[float]
    max_tool_calls: Mapped[int]
    created_by_member_id: Mapped[UUID]
    published_at: Mapped[datetime | None]


class TenantResource(MutableRecord, TenantRecord):
    """可供绑定的模型、工具、技能或 MCP 服务修订。"""

    __tablename__ = "tenant_resources"
    __table_args__ = (
        CheckConstraint("kind IN ('model', 'tool', 'mcp', 'skill')"),
        CheckConstraint("revision > 0"),
        CheckConstraint("jsonb_typeof(config) = 'object'"),
        CheckConstraint("status IN ('active', 'disabled')"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "kind", "code", "revision"),
        tenant_reference("created_by_member_id", "tenant_members"),
    )

    kind: Mapped[str]
    code: Mapped[str]
    revision: Mapped[int]
    display_name: Mapped[str]
    provider_key: Mapped[str]
    config: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    secret_ref: Mapped[str | None]
    content_hash: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="active")
    created_by_member_id: Mapped[UUID]


class AgentVersionResource(MutableRecord, TenantRecord):
    """指定版本的助手可以使用的资源及限制。"""

    __tablename__ = "agent_version_resources"
    __table_args__ = (
        CheckConstraint("sort_order >= 0"),
        CheckConstraint("jsonb_typeof(options) = 'object'"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "agent_version_id", "resource_id", "purpose"),
        tenant_reference("agent_version_id", "agent_versions"),
        tenant_reference("resource_id", "tenant_resources"),
        Index(
            "agent_one_primary_model",
            "tenant_id",
            "agent_version_id",
            unique=True,
            postgresql_where=text("purpose = 'primary_model'"),
        ),
    )

    agent_version_id: Mapped[UUID]
    resource_id: Mapped[UUID]
    purpose: Mapped[str]
    sort_order: Mapped[int] = mapped_column(server_default="0")
    options: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
