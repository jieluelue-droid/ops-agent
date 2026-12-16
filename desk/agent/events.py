"""订阅者观察运行进度，回调异常不影响工具执行。"""

import asyncio
import inspect
import logging
from copy import deepcopy
from dataclasses import dataclass

from .types import Message, State

logger = logging.getLogger("desk.agent")


@dataclass(frozen=True)
class Event:
    type: str
    task_id: str
    step: int
    phase: str
    message: Message | None = None
    tool: str | None = None
    call_id: str | None = None
    status: str | None = None
    update: str | dict | None = None


async def invoke(callback, *args):
    value = callback(*args)
    return await value if inspect.isawaitable(value) else value


async def invoke_adapter(callback, *args):
    """允许异步适配器直接运行，兼容已有阻塞式适配器。"""
    if inspect.iscoroutinefunction(callback) or inspect.isasyncgenfunction(callback):
        return await invoke(callback, *args)
    return await asyncio.to_thread(callback, *args)


class Events:
    def __init__(self):
        self.listeners = []

    def subscribe(self, callback):
        self.listeners.append(callback)

        def unsubscribe():
            if callback in self.listeners:
                self.listeners.remove(callback)

        return unsubscribe

    async def emit(self, state: State, kind: str, **data):
        event = Event(kind, state.task_id, state.step, state.phase, **data)
        for listener in tuple(self.listeners):
            try:
                await invoke(listener, deepcopy(event))
            except Exception:
                logger.exception("Agent event subscriber failed: %s", kind)
