"""公开的会话和消息结构。协议项、工具原文和检查点都留在后端。"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints, model_validator

from tenants.models import Code

HISTORY_LIMIT = 8
MESSAGE_LIMIT = 2000
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00-\x1f]+$")]


class NewConversation(BaseModel):
    """开启私聊时可以选择助手、模型和标题。"""

    model_config = ConfigDict(extra="forbid")
    agent_code: Code = "default"
    model_id: Code = "default"
    title: Title | None = None


class EditConversation(BaseModel):
    """允许重命名、归档和恢复会话。"""

    model_config = ConfigDict(extra="forbid")
    title: Title | None = None
    status: Literal["active", "archived"] | None = None

    @model_validator(mode="after")
    def present(self):
        """拒绝没有修改项的请求。"""
        if self.title is None and self.status is None:
            raise ValueError("缺少修改内容")
        return self


class Message(BaseModel):
    """消息编号由客户端生成，重试必须使用同一编号和内容。"""

    model_config = ConfigDict(extra="forbid")
    message_id: UUID
    model_id: Code | None = None
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MESSAGE_LIMIT,
                                          pattern=r"^[^\x00]+$")]


def usage(trace):
    """汇总模型已报告的用量，不把未返回的 Token 数量误报为零。"""
    counts = {}
    for key in ("input_tokens", "output_tokens"):
        values = [item[key] for item in trace if item.get(key) is not None]
        if values:
            counts[key] = sum(values)
    return counts


def answer_for(result, model_id):
    """生成可原样重放的助手回复和证据引用。"""
    answer = {
        "role": "assistant", "task_id": result.task_id, "model_id": model_id,
        "at": datetime.now(UTC).isoformat(timespec="seconds"), "trace": result.trace,
        "text": result.reply, "phase": result.phase, "task_context": result.task_context.snapshot(),
    }
    if refs := result.evidence_store.metadata():
        answer["evidence"] = refs
    if counts := usage(result.trace):
        answer["usage"] = counts
    return answer
