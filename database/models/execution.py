"""任务恢复、工具调用和证据。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    ForeignKeyConstraint,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from database.base import MutableRecord, TenantRecord, tenant_reference


class TaskCheckpoint(TenantRecord):
    """按版本保存可恢复状态与数据引用。"""

    __tablename__ = "task_checkpoints"
    __table_args__ = (
        CheckConstraint("revision > 0"),
        CheckConstraint("request_no > 0"),
        CheckConstraint("schema_version > 0"),
        CheckConstraint("last_event_seq >= 0"),
        CheckConstraint("jsonb_typeof(state) = 'object'"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "task_id", "revision"),
        tenant_reference("task_id", "tasks"),
    )

    task_id: Mapped[UUID]
    revision: Mapped[int] = mapped_column(BigInteger)
    request_no: Mapped[int]
    schema_version: Mapped[int]
    last_event_seq: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[dict[str, Any]]
    expires_at: Mapped[datetime | None]


class ToolCall(MutableRecord, TenantRecord):
    """记录原始调用顺序和内部回执。"""

    __tablename__ = "tool_calls"
    __table_args__ = (
        CheckConstraint("request_no > 0"),
        CheckConstraint("step_no > 0"),
        CheckConstraint("call_index >= 0"),
        CheckConstraint("kind IN ('control', 'skill', 'python', 'http', 'mcp', 'unknown')"),
        CheckConstraint("jsonb_typeof(arguments) = 'object'"),
        CheckConstraint("status IN ('pending', 'running', 'ok', 'error', 'blocked', 'aborted', 'unknown')"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "task_id", "request_no", "id"),
        UniqueConstraint("tenant_id", "task_id", "step_no", "call_index"),
        UniqueConstraint("tenant_id", "task_id", "step_no", "provider_call_id"),
        tenant_reference("task_id", "tasks"),
        tenant_reference("resource_id", "tenant_resources"),
    )

    task_id: Mapped[UUID]
    request_no: Mapped[int]
    step_no: Mapped[int]
    call_index: Mapped[int]
    provider_call_id: Mapped[str]
    kind: Mapped[str]
    resource_id: Mapped[UUID | None]
    tool_name: Mapped[str]
    arguments: Mapped[dict[str, Any]]
    status: Mapped[str]
    result: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None]
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[datetime | None]


class TaskEvent(TenantRecord):
    """按任务顺序保存执行轨迹和用量。"""

    __tablename__ = "task_events"
    __table_args__ = (
        CheckConstraint("event_seq > 0"),
        CheckConstraint("request_no > 0"),
        CheckConstraint("attempt_no > 0"),
        CheckConstraint("step_no >= 0"),
        CheckConstraint("input_tokens >= 0"),
        CheckConstraint("output_tokens >= 0"),
        CheckConstraint("elapsed_ms >= 0"),
        CheckConstraint("jsonb_typeof(metadata) = 'object'"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "task_id", "event_seq"),
        tenant_reference("task_id", "tasks"),
        ForeignKeyConstraint(
            ["tenant_id", "task_id", "request_no", "tool_call_id"],
            ["tool_calls.tenant_id", "tool_calls.task_id", "tool_calls.request_no", "tool_calls.id"],
        ),
        tenant_reference("model_resource_id", "tenant_resources"),
    )

    task_id: Mapped[UUID]
    event_seq: Mapped[int] = mapped_column(BigInteger)
    request_no: Mapped[int]
    attempt_no: Mapped[int]
    step_no: Mapped[int]
    kind: Mapped[str]
    status: Mapped[str]
    reason: Mapped[str | None]
    tool_call_id: Mapped[UUID | None]
    model_resource_id: Mapped[UUID | None]
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    elapsed_ms: Mapped[int | None] = mapped_column(BigInteger)
    metadata_: Mapped[dict[str, Any]] = mapped_column("metadata", server_default="{}")


class EvidenceRecord(TenantRecord):
    """保存有明确来源的观测及其适用范围。"""

    __tablename__ = "evidence_records"
    __table_args__ = (
        CheckConstraint("request_no > 0"),
        CheckConstraint("evidence_no > 0"),
        CheckConstraint("item_index >= 0"),
        CheckConstraint("jsonb_typeof(scope) = 'object'"),
        CheckConstraint("validation_status IN ('unverified', 'valid', 'limited')"),
        UniqueConstraint("tenant_id", "id"),
        UniqueConstraint("tenant_id", "task_id", "evidence_no"),
        UniqueConstraint("tenant_id", "tool_call_id", "item_index"),
        ForeignKeyConstraint(
            ["tenant_id", "task_id", "request_no", "tool_call_id"],
            ["tool_calls.tenant_id", "tool_calls.task_id", "tool_calls.request_no", "tool_calls.id"],
        ),
    )

    task_id: Mapped[UUID]
    request_no: Mapped[int]
    evidence_no: Mapped[int]
    tool_call_id: Mapped[UUID]
    item_index: Mapped[int]
    source: Mapped[str]
    scope: Mapped[dict[str, Any]] = mapped_column(server_default="{}")
    observed_at: Mapped[datetime | None]
    collected_at: Mapped[datetime]
    data: Mapped[Any] = mapped_column(JSONB, nullable=False)
    validation_status: Mapped[str] = mapped_column(server_default="unverified")
    limitations: Mapped[list[str]] = mapped_column(server_default="{}")
