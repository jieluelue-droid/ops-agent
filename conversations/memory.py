"""供离线开发与独立测试使用的单进程会话服务。"""

import asyncio
from uuid import UUID, uuid5

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from tenants.execution import WorkspaceSession

from .store import MemoryStore
from .stream import frame
from .views import HISTORY_LIMIT, MESSAGE_LIMIT, Message, answer_for


async def deliver(
    row, msg: Message, store: MemoryStore, agent_factory=None, *, workspace: WorkspaceSession | None = None, on_start=None
):
    """接收一条会话消息，决定是启动新任务，还是用这条消息回答上次的追问。

    同一条消息重发时，复用已保存的回复、任务上下文和证据引用快照，或等待仍在运行的任务。
    如果同一个消息编号对应了不同内容，就返回 HTTP 409。
    """
    key = str(msg.message_id)
    payload = {"text": msg.text, "model_id": msg.model_id}
    cached = row["requests"].get(key)
    if cached:
        if cached["payload"] != payload:
            raise HTTPException(409, "消息编号已绑定其他内容")
        if "rejected" in cached:
            raise HTTPException(cached["rejected"], "该任务的授权已失效，请重新发起任务")
        if workspace:
            await workspace.check(row["agent_code"], cached["answer"]["model_id"], cached["version"])
        return cached["answer"]

    # 同一会话由 store.access 串行化。请求断开后，重发相同消息可接回原任务。
    pending = row.get("inflight")
    if pending:
        if pending["id"] != key or pending["payload"] != payload:
            raise HTTPException(409, "上一条消息正在恢复，请使用原消息编号重试")
    else:
        model_id = msg.model_id or row.get("model_id", "default")
        agent = row["active"]
        if agent and model_id != row.get("model_id", "default"):
            raise HTTPException(409, "请用原模型完成当前追问，再切换模型")
        version_id = None
        if workspace:
            version = await workspace.check(
                row["agent_code"], model_id, row.get("version") if agent else None
            )
            version_id = version.id
            if not agent:
                agent = await workspace.prepare(version, model_id)
        elif not agent:
            agent = agent_factory()
        if on_start:
            on_start(agent)
        if row["active"]:
            run = agent.resume(msg.text)
        else:
            history = [
                {"role": item["role"], "content": item["text"][:MESSAGE_LIMIT]}
                for item in row["messages"][-HISTORY_LIMIT:]
            ]
            run = agent.prompt(msg.text, task_id=str(uuid5(UUID(row["id"]), key)), history=history)
        pending = {"id": key, "payload": payload, "agent": agent, "run": asyncio.create_task(run)}
        row.update(inflight=pending, model_id=model_id, version=version_id)

    try:
        result = await asyncio.shield(pending["run"])
    except Exception:
        row["inflight"] = None
        raise

    if workspace:
        try:
            await workspace.check(row["agent_code"], row["model_id"], row["version"])
        except HTTPException as exc:
            # 拒绝的响应不得进入历史，也不能因客户端重试而重新触发工具。
            row["requests"][key] = {"payload": payload, "rejected": exc.status_code}
            row.update(active=None, inflight=None)
            store.save(row)
            raise
    task = result.task_id
    answer = answer_for(result, row["model_id"])
    at = answer["at"]
    row["title"] = row.get("title") or msg.text[:48]
    row["active"] = pending["agent"] if result.phase == "waiting_input" else None
    row["messages"].extend([{"role": "user", "text": msg.text, "at": at, "task_id": task}, answer])
    row["requests"][key] = {"payload": payload, "answer": answer, "version": row["version"]}
    row["inflight"] = None
    store.save(row)
    return answer


class MemoryService:
    """复用同一套消息校验和助手装配，进程退出后释放测试数据。"""

    def __init__(self, store, session):
        """绑定当前空间的私聊归属。"""
        self.store = store
        self.session = session
        self.owner = session.access.identity

    def info(self, row):
        """生成公开列表字段。"""
        return {key: row[key] for key in ("id", "status", "agent_code", "model_id", "title")} | {
            "tenant_id": str(self.owner.tenant_id)
        }

    async def create(self, config):
        """建立独立的会话和消息锁。"""
        await self.session.check(config.agent_code, config.model_id)
        row = self.store.create(self.owner)
        row.update(status="active", **config.model_dump())
        return self.info(row)

    async def listing(self, status, limit, offset):
        """按当前成员过滤本地测试会话。"""
        rows = [self.info(r) for r in reversed(self.store.rows.values())
                if r["owner"] == self.owner and status in ("all", r["status"])]
        return rows[offset:offset + limit]

    async def edit(self, cid, change):
        """离线更新会话标题和归档状态。"""
        async with self.store.access(str(cid), self.owner) as row:
            if change.status == "archived" and row["active"]:
                raise HTTPException(409, "请先完成或取消当前任务")
            row.update(change.model_dump(exclude_none=True))
            return self.info(row)

    async def history(self, cid, before, limit):
        """读取此成员的测试消息。"""
        async with self.store.access(str(cid), self.owner) as row:
            items = row["messages"][:before - 1 if before else None]
            more = limit and len(items) > limit
            return {**self.info(row), "resource": {}, "messages": items[-limit:] if more else items,
                    "next_before": len(items) - limit + 1 if more else None}

    async def status(self, cid, task):
        """读取指定私聊中的任务结果。"""
        row = self.store.rows.get(str(cid))
        if row and row["owner"] == self.owner:
            pending = row.get("inflight")
            if pending and pending["agent"].state and pending["agent"].state.task_id == str(task):
                return {"phase": "running", "task_id": str(task)}
            for item in reversed(row["messages"]):
                if item["task_id"] == str(task) and item["role"] == "assistant":
                    return item
        raise HTTPException(404, "无此任务")

    async def events(self, cid, task, after, limit):
        """以运行轨迹生成离线任务的事件序列。"""
        status = await self.status(cid, task)
        return [dict(item, seq=i + 1) for i, item in enumerate(status.get("trace", []))
                if i >= after][:limit]

    async def stop(self, cid, task):
        """取消测试模型或结束等待补充的任务。"""
        current = await self.status(cid, task)
        row = self.store.rows[str(cid)]
        if current["phase"] == "running":
            row["inflight"]["agent"].abort()
            async with self.store.access(str(cid), self.owner):
                return await self.status(cid, task)
        if current["phase"] == "waiting_input" and row["active"] and row["active"].state.task_id == str(task):
            row["active"] = None
            row["messages"].append(dict(current, phase="aborted", text="任务已取消。"))
            return row["messages"][-1]
        if current["phase"] == "aborted":
            return current
        raise HTTPException(409, "任务已经结束")

    async def send(self, cid, msg, streaming):
        """在本地锁内投递，流式测试使用同一内核运行事件。"""
        queue = asyncio.Queue()

        def notify(event):
            """离线时同样只向页面转发公开增量。"""
            if event.type == "agent_start":
                queue.put_nowait(frame("start", {"task_id": event.task_id}))
            elif event.type == "message_update":
                queue.put_nowait(frame("delta", {"text": event.update, "step": event.step}))
            elif event.type.startswith("tool_execution_"):
                queue.put_nowait(frame(event.type.replace("tool_execution_", "tool_"),
                                       {"tool": event.tool, "call_id": event.call_id, "status": event.status}))

        def start(agent):
            """在模型被调用之前订阅，结束后释放订阅。"""
            agent.runtime.streaming = streaming
            if streaming:
                subscriptions.append(agent.subscribe(notify))

        async def process():
            """在处理完本次请求后关闭增量通知。"""
            try:
                async with self.store.access(str(cid), self.owner) as row:
                    if row["status"] == "archived":
                        raise HTTPException(409, "请先恢复会话")
                    return await deliver(row, msg, self.store, workspace=self.session, on_start=start)
            finally:
                for remove in subscriptions:
                    remove()
                queue.put_nowait(None)

        subscriptions = []
        if not streaming:
            return await process()
        async with self.store.access(str(cid), self.owner):
            pass

        async def generate():
            """发送测试事件和终态，失败时返回公开错误。"""
            job = asyncio.create_task(process())
            while (item := await queue.get()) is not None:
                yield item
            try:
                yield frame("final", await job)
            except HTTPException as exc:
                yield frame("error", {"status": exc.status_code, "detail": exc.detail})

        return StreamingResponse(generate(), media_type="text/event-stream")
