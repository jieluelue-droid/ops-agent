"""一个 Agent 持有一个活动任务。所有控制方法在同一事件循环调用。"""

import asyncio
from copy import deepcopy
from time import monotonic
from uuid import uuid4

from .events import Events
from .loop import AgentLoop, SYSTEM
from .types import Hooks, Message, State


class Agent:
    def __init__(self, model, tools, *, instructions="", hooks=None, parallel_tools=False,
                 max_steps=8, max_seconds=20, clock=monotonic):
        self.events = Events()
        self.loop = AgentLoop(model, tools, self.events, hooks or Hooks(), parallel_tools,
                              max_steps, max_seconds, clock)
        self.instructions = SYSTEM + "\n" + instructions
        self.state: State | None = None
        self._running: asyncio.Task | None = None

    def subscribe(self, listener):
        return self.events.subscribe(listener)

    def _idle(self):
        if self._running is not None:
            raise RuntimeError("Agent is running, use steer or follow_up")

    async def prompt(self, text: str, *, task_id=None, history: list[Message] | None = None) -> State:
        self._idle()
        if self.state and self.state.phase == "waiting_input":
            raise RuntimeError("Use resume to answer the pending question")
        self.state = State(task_id or str(uuid4()), [
            {"role": "system", "content": self.instructions}, *deepcopy(history or []),
        ])
        return await self._run(text)

    async def resume(self, text: str) -> State:
        self._idle()
        if not self.state or self.state.phase != "waiting_input":
            raise RuntimeError("No pending question")
        return await self._run(text)

    async def continue_run(self) -> State:
        """仅重试尚未生成有效响应的模型请求，保留先前的工具结果。"""
        self._idle()
        if not self.state or self.state.phase != "failed" or not self.state.messages:
            raise RuntimeError("No interrupted model request")
        if (self.state.step >= self.loop.max_steps
                or self.state.messages[-1]["role"] not in ("user", "tool")):
            raise RuntimeError("Cannot retry a completed response")
        return await self._run(None)

    def _enqueue(self, text, *, follow_up):
        if not self._running or self._running.done() or self.state.phase != "running":
            raise RuntimeError("No active run")
        queue = self.state.follow_ups if follow_up else self.state.steering
        queue.append(text)

    def steer(self, text: str):
        self._enqueue(text, follow_up=False)

    def follow_up(self, text: str):
        self._enqueue(text, follow_up=True)

    def abort(self):
        if self._running and not self._running.done():
            self._running.cancel()

    async def _run(self, text):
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
