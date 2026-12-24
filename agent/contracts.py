"""任务插件接口及默认组合。宿主负责装配，插件无需持有 Agent 或 Runtime。"""

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Protocol

from evidence import EvidenceBatch
from tools import AgentTool

from .context import StructuredContext
from .loop import ReactLoop
from .types import Call, Message, ModelRequest, Reply, ToolCalls, Turn


class LoopPlugin(Protocol):
    def next_step(self, turn: Turn) -> ModelRequest | Call | ToolCalls | Reply | Awaitable:
        """依据本轮快照选择请求模型、直接调用工具或回答，支持异步返回。"""
        ...


class ContextPlugin(Protocol):
    structured: bool

    def prepare(self, turn: Turn) -> list[Message] | Awaitable[list[Message]]:
        """构建模型可见的消息副本，保留成对的工具调用和结果。"""
        ...


class SkillPlugin(Protocol):
    def instructions(self, turn: Turn) -> str | Awaitable[str]:
        """返回本轮需要的技能说明，不适用时返回空字符串。"""
        ...


class ToolSkillPlugin(SkillPlugin, Protocol):
    """需要按需读取资料的技能可额外提供任务内工具，原有静态技能无需修改。"""

    def skill_tools(self) -> Iterable[AgentTool]:
        """提供当前任务专用的只读加载工具，返回内容不会登记为业务证据。"""
        ...

    def on_skill_result(self, call: Call, data: object) -> str | None | Awaitable[str | None]:
        """宿主接受读取结果后再更新激活状态，可返回公开技能名用于执行轨迹。"""
        ...


class EvidencePlugin(Protocol):
    def process(
        self, call: Call, result: dict, task_context: dict,
    ) -> dict | EvidenceBatch | Awaitable[dict | EvidenceBatch]:
        """返回待登记的观测，或直接返回符合工具协议的结果。"""
        ...


class ModelPlugin(Protocol):
    def decide(self, messages: list[Message], tools: list[dict], timeout: float):
        """给出回答或调用，提供 adecide 时内核优先使用异步接口。"""
        ...


@dataclass(frozen=True)
class RuntimePlugins:
    """每个新请求调用一次工厂。追问、补充和重试沿用同一组插件。"""

    loop: Callable[[], LoopPlugin] = ReactLoop
    context: Callable[[], ContextPlugin] = StructuredContext
    skills: tuple[Callable[[], SkillPlugin], ...] = ()
    evidence: Callable[[], EvidencePlugin] | None = None

    def create(self):
        """创建本任务的插件，工厂只负责构造实例，不能修改正在运行的任务。"""
        return (self.loop(), self.context(), tuple(factory() for factory in self.skills),
                self.evidence() if self.evidence is not None else None)
