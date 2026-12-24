"""请求断开不取消后台任务。数据库租约负责跨进程互斥，内存只持有活跃协程。"""

import asyncio
import logging
import math
from contextlib import suppress
from dataclasses import replace

from fastapi import HTTPException

from database.models import MessageRequest

from .finish import cancel, complete, reject
from .journal import Journal
from .postgres import find_task, utcnow
from .requests import reserve

logger = logging.getLogger("agent.conversations")


class LiveRun:
    """按消息投递隔离进度，慢客户端可以通过最终快照追上结果。"""

    def __init__(self, ticket, streaming):
        """为一次认领建立观察通道，后台协程由应用持有。"""
        self.ticket = ticket
        self.streaming = streaming
        self.agent = None
        self.listeners = set()
        self.worker = None

    def notify(self, event):
        """只发送公开进度，避免把工具原文和模型协议项暴露在 SSE 中。"""
        if event.type == "message_update":
            kind, data = "delta", {"text": event.update}
        elif event.type in ("tool_execution_start", "tool_execution_end", "tool_execution_update"):
            kind = event.type.replace("tool_execution_", "tool_")
            data = {"tool": event.tool, "call_id": event.call_id, "status": event.status}
            if kind == "tool_update":
                update = event.update
                if isinstance(update, dict):
                    data["progress"] = {k: v for k, v in update.items()
                                        if k in ("progress", "total", "percent", "message", "current")
                                        and isinstance(v, (str, int, float)) and len(str(v)) <= 256
                                        and (not isinstance(v, float) or math.isfinite(v))}
        elif event.type == "turn_start":
            kind, data = "turn_start", {}
        else:
            return
        for queue in tuple(self.listeners):
            queue.push(kind, {"step": event.step, **data})

    async def run(self):
        """运行期间按任务编号续租。授权丢失、取消和异常都按实际数据库状态收尾。"""
        ticket = self.ticket
        watch = asyncio.create_task(self.watch())
        try:
            self.agent = await ticket.store.workspace.prepare(ticket.version, ticket.model)
            journal = Journal(ticket, self.agent)
            runtime = self.agent.runtime
            original = runtime.hooks.authorize

            async def authorize():
                """每次操作前同时确认资源权限和当前工作进程的执行权。"""
                if not await original():
                    return False
                async with ticket.store.transaction() as session:
                    await ticket.owned(session)
                return True

            runtime.hooks = replace(runtime.hooks, authorize=authorize, journal=journal)
            runtime.streaming = self.streaming
            self.agent.subscribe(self.notify)
            await journal.load()
            if self.agent.state is None:
                result = await self.agent.prompt(ticket.text, task_id=str(ticket.task_id), history=ticket.history)
            elif self.agent.state.phase == "waiting_input":
                result = await self.agent.resume(ticket.text)
            else:
                result = await self.agent.recover()
            return await complete(ticket, journal, result)
        except HTTPException as exc:
            if exc.status_code in (403, 404, 409):
                current = await ticket.store.status(ticket.cid, ticket.task_id)
                if current["phase"] == "aborted":
                    return current
                await reject(ticket, "access_denied")
            raise
        except Exception as exc:  # noqa: BLE001  对外隐藏插件和检查点中的内部信息。
            logger.error("任务恢复或持久化失败 (%s)", type(exc).__name__)
            await reject(ticket, "checkpoint_error")
            raise HTTPException(503, "任务状态保存或恢复失败") from None
        finally:
            watch.cancel()
            with suppress(asyncio.CancelledError):
                await watch

    async def watch(self):
        """持续检查其他进程提交的取消标记，并为长时间模型请求续租。"""
        try:
            while True:
                await asyncio.sleep(1)
                async with self.ticket.store.transaction() as session:
                    await self.ticket.owned(session)
        except HTTPException:
            if self.agent:
                self.agent.abort()


async def wait_remote(ticket):
    """重发落到另一工作进程时读取同一份回执，等待过程不占用连接。"""
    while True:
        async with ticket.store.transaction() as session:
            request = await session.get(MessageRequest, ticket.request_id)
            if not request or request.status == "failed":
                raise HTTPException(409, "原请求已失效")
            if request.status == "completed":
                answer = request.response_snapshot
                break
            task = await find_task(session, ticket.cid, ticket.task_id)
            if not task.lease_until or task.lease_until <= utcnow():
                raise HTTPException(409, "执行已中断，可恢复原任务")
        await asyncio.sleep(0.2)
    await ticket.check()
    return answer


class Runs:
    """每个应用实例只跟踪尚未结束的本地投递，所有权和最终结果以数据库为准。"""

    def __init__(self):
        """以投递编号区分同一任务前后两次追问。"""
        self.local = {}

    async def start(self, store, cid, msg, streaming=False):
        """重复投递加入原任务，只有领取新执行权的请求可启动模型。"""
        ticket = await reserve(store, cid, msg)
        if ticket.owner:
            run = LiveRun(ticket, streaming)
            self.local[ticket.request_id] = run
            run.worker = asyncio.create_task(run.run())

            def done(worker):
                """即使请求已经断线也要收回任务引用并取出后台异常。"""
                if self.local.get(ticket.request_id) is run:
                    self.local.pop(ticket.request_id)
                if not worker.cancelled():
                    worker.exception()

            run.worker.add_done_callback(done)
        else:
            run = self.local.get(ticket.request_id) if ticket.cached is None else None
        return ticket, run

    async def answer(self, ticket, run):
        """屏蔽客户端断开导致的取消，原样重试仍然可以读取结果。"""
        if ticket.cached is not None:
            await ticket.check()
            return ticket.cached
        if run:
            result = await asyncio.shield(run.worker)
            await ticket.check()
            return result
        return await wait_remote(ticket)

    async def stop(self, store, cid, task_id):
        """在数据库锁定取消结果后立即中断本机协程，远端协程由续租检查中断。"""
        answer = await cancel(store, cid, task_id)
        for run in self.local.values():
            if run.ticket.task_id == task_id and run.agent:
                run.agent.abort()
        return answer

    async def close(self):
        """退出应用前停止本机工作进程，释放执行权供下一次请求恢复。"""
        runs = list(self.local.values())
        for run in runs:
            run.worker.cancel()
        await asyncio.gather(*(run.worker for run in runs), return_exceptions=True)
        for run in runs:
            ticket = run.ticket
            with suppress(HTTPException):
                async with ticket.store.transaction() as session:
                    task = await ticket.owned(session)
                    task.lease_until = task.lease_owner = None
