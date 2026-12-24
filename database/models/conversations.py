"""会话、任务与消息请求。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from database.base import MutableRecord, TenantRecord, tenant_reference


class Conversation(MutableRecord, TenantRecord):
    """属于一位成员和一个助手的私有会话。"""

    __tablename__ = "conversations"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'archived')"),
        CheckConstraint("next_seq > 0"),
        CheckConstraint("model_id ~ '^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$'"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "id", "agent_id", "owner_member_id"),
        tenant_reference("owner_member_id", "tenant_members"),
        tenant_reference("agent_id", "agents"),
        Index(
            "conversations_by_owner",
            "tenant_id",
            "owner_member_id",
            text("last_message_at DESC NULLS LAST"),
            "id",
        ),
    )

    owner_member_id: Mapped[UUID]
    model_id: Mapped[str] = mapped_column(server_default="default")
    agent_id: Mapped[UUID]
    title: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="active")
    last_message_at: Mapped[datetime | None]
    next_seq: Mapped[int] = mapped_column(BigInteger, server_default="1")
    archived_at: Mapped[datetime | None]


class Task(MutableRecord, TenantRecord):
    """一次执行的状态、预算、授权范围和执行租约。"""

    __tablename__ = "tasks"
    __table_args__ = (
        CheckConstraint("phase IN ('running', 'waiting_input', 'succeeded', 'failed', 'aborted')"),
        CheckConstraint("request_no > 0"),
        CheckConstraint("attempt_no > 0"),
        CheckConstraint("step_count >= 0"),
        CheckConstraint("model_id ~ '^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$'"),
        CheckConstraint("tool_call_count >= 0"),
        CheckConstraint("jsonb_typeof(task_context) = 'object'"),
        CheckConstraint("lock_version >= 0"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "conversation_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id", "agent_id", "initiator_member_id"],
            [
                "conversations.tenant_id",
                "conversations.id",
                "conversations.agent_id",
                "conversations.owner_member_id",
            ],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "agent_id", "agent_version_id"],
            ["agent_versions.tenant_id", "agent_versions.agent_id", "agent_versions.id"],
        ),
        CheckConstraint("(lease_owner IS NULL) = (lease_until IS NULL)"),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id", "id", "last_reply_message_id"],
            ["messages.tenant_id", "messages.conversation_id", "messages.task_id", "messages.id"],
            name="tasks_last_reply_fk",
            use_alter=True,
        ),
        Index(
            "tasks_one_active_per_conversation",
            "tenant_id",
            "conversation_id",
            unique=True,
            postgresql_where=text("phase IN ('running', 'waiting_input')"),
        ),
    )

    conversation_id: Mapped[UUID]
    agent_id: Mapped[UUID]
    agent_version_id: Mapped[UUID]
    model_id: Mapped[str] = mapped_column(server_default="default")
    initiator_member_id: Mapped[UUID]
    phase: Mapped[str] = mapped_column(server_default="running")
    request_no: Mapped[int] = mapped_column(server_default="1")
    attempt_no: Mapped[int] = mapped_column(server_default="1")
    step_count: Mapped[int] = mapped_column(server_default="0")
    tool_call_count: Mapped[int] = mapped_column(server_default="0")
    task_context: Mapped[dict[str, Any]]
    problem_code: Mapped[str | None]
    finish_reason: Mapped[str | None]
    last_reply_message_id: Mapped[UUID | None]
    lock_version: Mapped[int] = mapped_column(BigInteger, server_default="0")
    lease_owner: Mapped[str | None]
    lease_until: Mapped[datetime | None]
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[datetime | None]


class Message(TenantRecord):
    """按会话序号排列的用户可见消息。"""

    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("seq > 0"),
        CheckConstraint("role IN ('user', 'assistant')"),
        CheckConstraint("jsonb_typeof(metadata) = 'object'"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "conversation_id", "seq"),
        UniqueConstraint("tenant_id", "conversation_id", "task_id", "id"),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id", "task_id"],
            ["tasks.tenant_id", "tasks.conversation_id", "tasks.id"],
        ),
        tenant_reference("author_member_id", "tenant_members"),
        CheckConstraint("(role = 'user') = (author_member_id IS NOT NULL)"),
    )

    conversation_id: Mapped[UUID]
    task_id: Mapped[UUID]
    seq: Mapped[int] = mapped_column(BigInteger)
    role: Mapped[str]
    content: Mapped[str]
    author_member_id: Mapped[UUID | None]
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", server_default="{}")


class MessageRequest(MutableRecord, TenantRecord):
    """客户端提交的幂等记录，保留首次返回的答复。"""

    __tablename__ = "message_requests"
    __table_args__ = (
        CheckConstraint("status IN ('processing', 'completed', 'failed')"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "conversation_id", "client_message_id"),
        Index("requests_by_input", "tenant_id", "conversation_id", "input_message_id"),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id", "task_id", "input_message_id"],
            ["messages.tenant_id", "messages.conversation_id", "messages.task_id", "messages.id"],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id", "task_id", "answer_message_id"],
            ["messages.tenant_id", "messages.conversation_id", "messages.task_id", "messages.id"],
        ),
        CheckConstraint(
            "status <> 'completed' OR (answer_message_id IS NOT NULL AND response_snapshot IS NOT NULL AND finished_at IS NOT NULL)"
        ),
        Index(
            "requests_one_processing_per_conversation",
            "tenant_id",
            "conversation_id",
            unique=True,
            postgresql_where=text("status = 'processing'"),
        ),
    )

    conversation_id: Mapped[UUID]
    client_message_id: Mapped[UUID]
    payload_hash: Mapped[str]
    task_id: Mapped[UUID]
    input_message_id: Mapped[UUID]
    answer_message_id: Mapped[UUID | None]
    status: Mapped[str] = mapped_column(server_default="processing")
    response_snapshot: Mapped[dict[str, Any] | None]
    finished_at: Mapped[datetime | None]
