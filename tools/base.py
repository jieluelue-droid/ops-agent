"""工具对外声明用途和参数，执行时可以接收本次调用的上下文。"""

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ToolContext:
    """调用编号和时间预算由 Agent 提供，不允许模型通过参数指定。"""

    call_id: str | None
    timeout: float
    on_update: Callable[[dict], Awaitable[None]] | None = None

    async def update(self, progress: dict):
        """把中间进度发给订阅者，最终结果仍由 execute 返回。"""
        if self.on_update is not None:
            await self.on_update(progress)


class AgentTool(ABC):
    """自定义工具可继承此类，声明参数后实现同步或异步的 execute。"""

    name: str
    description: str
    parameters: dict
    read_only: bool = True
    execution_mode: Literal["parallel", "sequential"] = "parallel"
    scope_bindings: dict[str, str] | None = None

    @abstractmethod
    def execute(self, arguments: dict, **kwargs):
        """接收已校验的参数，返回业务数据。需要进度通知时可声明仅限关键字的 context 参数。"""


class ToolError(Exception):
    """工具主动报告的错误代码，会返回给模型。不要在其中放入密钥或原始异常。"""


def error(code):
    """把错误代码放入 Agent Loop 能识别的失败结果。"""
    return {"status": "error", "code": code}
