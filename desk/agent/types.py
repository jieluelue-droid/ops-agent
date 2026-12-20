"""核心消息、模型决策与运行状态，独立于 FastAPI 和模型供应商。"""

from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, TypedDict

from .context import TaskContext


class Message(TypedDict, total=False):
    role: Literal["system", "user", "assistant", "tool"]
    content: str | None
    tool_calls: list[dict]
    tool_call_id: str
    provider_items: list[dict]


@dataclass(frozen=True)
class Reply:
    text: str


@dataclass(frozen=True)
class Call:
    id: str
    name: str
    arguments: dict


@dataclass(frozen=True)
class ToolCalls:
    calls: tuple[Call, ...]
    content: str | None = None
    # 某些模型需要原样回传同一轮的输出项，具体格式由适配器处理。
    provider_items: list[dict] | None = field(default=None, repr=False)

    def __post_init__(self):
        """检查这批工具调用是否为空或有重复编号，确保每个结果都能找到对应的调用。"""
        if not self.calls or len({c.id for c in self.calls}) != len(self.calls):
            raise ValueError("expected nonempty tool calls with unique IDs")


class ModelError(Exception):
    """模型适配器报告的可公开错误代码。"""


@dataclass(frozen=True)
class Hooks:
    transform_context: Callable | None = None
    before_tool_call: Callable | None = None
    after_tool_call: Callable | None = None


@dataclass
class State:
    task_id: str
    messages: list[Message] = field(default_factory=list)
    trace: list[dict] = field(default_factory=list)
    step: int = 0
    phase: Literal["running", "waiting_input", "succeeded", "failed", "aborted"] = "running"
    reply: str = ""
    problem: str = ""
    steering: deque[str] = field(default_factory=deque)
    follow_ups: deque[str] = field(default_factory=deque)
    task_context: TaskContext = field(default_factory=lambda: TaskContext("", ""))
