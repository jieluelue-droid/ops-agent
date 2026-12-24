"""一个 Agent 持有一个活动任务。所有控制方法在同一事件循环调用。"""

import asyncio
from copy import deepcopy
from time import monotonic
from uuid import uuid4

from .events import Events
from .runtime import SYSTEM, AgentRuntime
from .types import Hooks, Message, State


class Agent:
    def __init__(self, model, tools, *, instructions="", hooks=None, parallel_tools=False,
                 max_steps=8, max_seconds=20, clock=monotonic, scope_resolver=None,
                 plugins=None, max_tool_calls=None):
        """装配运行内核、任务插件和预算，保留直接传入模型与工具的调用方式。"""
        self.events = Events()
        self.runtime = AgentRuntime(model, tools, self.events, hooks or Hooks(), parallel_tools,
                                    max_steps, max_seconds, clock, scope_resolver,
                                    plugins=plugins, max_tool_calls=max_tool_calls)
        self.loop = self.runtime  # 兼容已有的 agent.loop.tools 等访问方式。
        self.instructions = SYSTEM + "\n" + instructions
        self.state: State | None = None
        self._running: asyncio.Task | None = None

    def subscribe(self, listener):
        """注册一个接收运行进度的函数，返回一个可随时取消订阅的函数。"""
        return self.events.subscribe(listener)

    def _idle(self):
        """检查 Agent 是否空闲。如果已有任务在运行，就拒绝同时启动另一个任务。"""
        if self._running is not None:
            raise RuntimeError("Agent is running, use steer or follow_up")

    async def prompt(self, text: str, *, task_id=None, history: list[Message] | None = None) -> State:
        """为本次提问创建独立上下文，历史对话只供模型参考，不继承旧任务的授权。"""
        self._idle()
        if self.state and self.state.phase == "waiting_input":
            raise RuntimeError("Use resume to answer the pending question")
        self.state = State(task_id or str(uuid4()), [
            {"role": "system", "content": self.instructions}, *deepcopy(history or []),
        ])
        return await self._run(text)

    async def resume(self, text: str) -> State:
        """把用户的补充信息交给正在等待回答的任务，沿用原来的工具结果和剩余步数。"""
        self._idle()
        if not self.state or self.state.phase != "waiting_input":
            raise RuntimeError("No pending question")
        return await self._run(text)

    async def recover(self) -> State:
        """从已校验的运行中检查点继续，避免再次写入用户输入。"""
        self._idle()
        if self.state is None or self.state.phase != "running" or not self.runtime.recovery:
            raise RuntimeError("没有可恢复的运行状态")
        return await self._run(None)

    async def continue_run(self) -> State:
        """在原插件状态上重试模型请求，不能重置预算或绕过范围检查。"""
        self._idle()
        if not self.state or self.state.phase != "failed" or not self.state.messages:
            raise RuntimeError("No interrupted model request")
        if self.state.step >= self.runtime.max_steps or self.runtime.pending_model is None:
            raise RuntimeError("Cannot retry a completed response")
        return await self._run(None)

    def _enqueue(self, text, *, follow_up):
        """运行期间收到新消息时，按用途放进当前任务的补充队列或后续请求队列。"""
        if not self._running or self._running.done() or self.state.phase != "running":
            raise RuntimeError("No active run")
        queue = self.state.follow_ups if follow_up else self.state.steering
        queue.append(text)

    def steer(self, text: str):
        """让模型在下一次推理时参考用户补充的要求。已经开始的工具调用会继续执行。"""
        self._enqueue(text, follow_up=False)

    def follow_up(self, text: str):
        """把新请求排到队尾，等当前问题回答完再处理。"""
        self._enqueue(text, follow_up=True)

    def abort(self):
        """请求取消正在运行的任务。已经完成的外部操作不会撤销。"""
        if self._running and not self._running.done():
            self._running.cancel()

    async def _run(self, text):
        """交给内核执行，结束时处理取消、通知订阅者并返回任务快照。"""
        state = self.state
        state.phase = "running"
        state.reply = ""
        self._running = asyncio.create_task(self.runtime.run(state, text))
        try:
            await self._running
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            self.runtime.finish(state, "aborted", "任务已取消。", "aborted")
        finally:
            try:
                await self.events.emit(state, "agent_end")
            finally:
                self._running = None
        return deepcopy(state)
