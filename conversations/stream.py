"""外部 SSE 仅承载可见的文字、进度和最终回复。"""

import asyncio
import json
from collections import deque
from contextlib import suppress

from fastapi import HTTPException
from fastapi.responses import StreamingResponse


def frame(kind, payload):
    """JSON 转义文本中的换行，防止输出改变事件边界。"""
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    return f"event: {kind}\ndata: {data}\n\n"


class Mailbox:
    """合并相邻文字，积压过多时明确提示读取最终回执。"""

    def __init__(self):
        """每个连接拥有独立缓存，互不阻塞。"""
        self.pending = deque()
        self.ready = asyncio.Event()
        self.overflow = False

    def push(self, kind, data):
        """合并同一轮的文字片段，保留工具事件边界。"""
        if self.overflow:
            return
        if (kind == "delta" and self.pending and self.pending[-1][0] == "delta"
                and self.pending[-1][1]["step"] == data["step"]):
            self.pending[-1][1]["text"].append(data["text"])
        elif len(self.pending) >= 256:
            self.overflow = True
        else:
            if kind == "delta":
                data["text"] = [data["text"]]
            self.pending.append((kind, data))
        self.ready.set()

    def drain(self):
        """每次只消费已经授权的这一批事件。"""
        if self.overflow:
            raise HTTPException(503, "客户端读取过慢，请按原消息编号获取完整回复")
        batch, self.pending = self.pending, deque()
        self.ready.clear()
        for kind, data in batch:
            if kind == "delta":
                data["text"] = "".join(data["text"])
            yield frame(kind, data)


def stream_response(runs, ticket, run):
    """先完成身份和投递校验再返回 200，传输中断后后台仍然可以完成任务。"""
    queue = Mailbox()
    if run:
        run.listeners.add(queue)

    async def generate():
        """按批复核权限，合并连续的文字增量，静默时发送保活注释。"""
        result = asyncio.create_task(runs.answer(ticket, run))
        read = None
        try:
            yield frame("start", {"task_id": str(ticket.task_id), "model_id": ticket.model})
            while not result.done() or queue.pending:
                read = asyncio.create_task(queue.ready.wait())
                ready, _ = await asyncio.wait({read, result}, timeout=1, return_when=asyncio.FIRST_COMPLETED)
                if not read.done():
                    read.cancel()
                if not ready:
                    yield ": keepalive\n\n"
                if queue.pending:
                    await ticket.check()
                    for item in queue.drain():
                        yield item
            yield frame("final", await result)
        except HTTPException as exc:
            yield frame("error", {"status": exc.status_code, "detail": exc.detail})
        except (ValueError, TypeError, RuntimeError):
            yield frame("error", {"status": 503, "detail": "连接中断，请按原消息编号重试"})
        finally:
            if run:
                run.listeners.discard(queue)
            for job in (read, result):
                if job:
                    job.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await job

    return StreamingResponse(generate(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})
