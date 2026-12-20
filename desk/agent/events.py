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
    """调用回调函数。如果它返回的是需要等待的结果，就等它完成后再返回。"""
    value = callback(*args)
    return await value if inspect.isawaitable(value) else value


async def invoke_adapter(callback, *args):
    """在工作线程运行同步插件和适配器，若返回可等待对象则回到事件循环等待。"""
    if inspect.iscoroutinefunction(callback) or inspect.isasyncgenfunction(callback):
        return await invoke(callback, *args)
    value = await asyncio.to_thread(callback, *args)
    return await value if inspect.isawaitable(value) else value


class Events:
    def __init__(self):
        """创建空列表，用来保存订阅当前 Agent 运行事件的函数。"""
        self.listeners = []

    def subscribe(self, callback):
        """登记接收事件的函数，并返回对应的取消订阅方法。"""
        self.listeners.append(callback)

        def unsubscribe():
            """从订阅列表中移除这次登记的函数。"""
            if callback in self.listeners:
                self.listeners.remove(callback)

        return unsubscribe

    async def emit(self, state: State, kind: str, **data):
        """按订阅顺序把事件副本发送给各个监听器。某个监听器报错时记录日志，继续通知其他监听器。"""
        event = Event(kind, state.task_id, state.step, state.phase, **data)
        for listener in tuple(self.listeners):
            try:
                await invoke(listener, deepcopy(event))
            except Exception:
                logger.exception("Agent event subscriber failed: %s", kind)
