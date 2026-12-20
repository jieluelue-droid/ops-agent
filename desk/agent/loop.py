"""内置循环策略。Runtime 在每一轮应用策略的决定，并统一检查预算和权限。"""

from .types import ModelRequest, Turn


class ReactLoop:
    """由模型根据最新工具结果选择下一步，直到回复、暂停或预算耗尽。"""

    async def next_step(self, turn: Turn) -> ModelRequest:
        """每轮允许模型选择回答、追问或工具调用。"""
        return ModelRequest()


class SingleTurnLoop:
    """对当前输入只请求一次纯文本回答。"""

    async def next_step(self, turn: Turn) -> ModelRequest:
        """关闭本次推理的工具能力，内核也会拒绝意外的工具调用。"""
        return ModelRequest(use_tools=False)
