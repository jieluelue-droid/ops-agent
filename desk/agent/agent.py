"""一个 Agent 持有一个活动任务。所有控制方法在同一事件循环调用。"""

import asyncio
from copy import deepcopy
from time import monotonic
from uuid import uuid4

from .context import TaskContext
from .events import Events
from .loop import AgentLoop, SYSTEM
from .types import Hooks, Message, State


class Agent:
    def __init__(self, model, tools, *, instructions="", hooks=None, parallel_tools=False,
                 max_steps=8, max_seconds=20, clock=monotonic, scope_resolver=None):
        """配置模型、工具和运行限制，可由宿主提供可信的任务范围解析函数。"""
        self.events = Events()
        self.loop = AgentLoop(model, tools, self.events, hooks or Hooks(), parallel_tools,
                              max_steps, max_seconds, clock, scope_resolver)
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
        ], task_context=TaskContext(text, text))
        return await self._run(text)

    async def resume(self, text: str) -> State:
        """把用户的补充信息交给正在等待回答的任务，沿用原来的工具结果和剩余步数。"""
        self._idle()
        if not self.state or self.state.phase != "waiting_input":
            raise RuntimeError("No pending question")
        return await self._run(text)

    async def continue_run(self) -> State:
        """重试中断的模型请求。步数耗尽或新输入无法通过范围检查时，必须重新发起任务。"""
        self._idle()
        if not self.state or self.state.phase != "failed" or not self.state.messages:
            raise RuntimeError("No interrupted model request")
        if self.state.problem in ("scope_conflict", "scope_resolution_error"):
            raise RuntimeError("Cannot retry with unverified scope")
        if (self.state.step >= self.loop.max_steps
                or self.state.messages[-1]["role"] not in ("user", "tool")):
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
        """启动一次执行，处理取消请求，并在结束时通知订阅者。返回的状态副本不受后续执行影响。"""
        state = self.state
        state.phase = "running"
        state.reply = ""
        self.loop.started = self.loop.clock()
        self._running = asyncio.create_task(self.loop.run(state, text))
        try:
            await self._running
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            self.loop.finish(state, "aborted", "任务已取消。", "aborted")
        finally:
            try:
                await self.events.emit(state, "agent_end")
            finally:
                self._running = None
        return deepcopy(state)
