import asyncio
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid5

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from desk.conversations.auth import ensure_session, request_owner
from desk.conversations.store import MemoryStore

HISTORY_LIMIT = 8
MESSAGE_LIMIT = 2000
SessionOwner = Annotated[str, Depends(request_owner)]


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: UUID
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MESSAGE_LIMIT)
    ]


async def deliver(row, msg: Message, store: MemoryStore, agent_factory):
    """接收一条会话消息，决定是启动新任务，还是用这条消息回答上次的追问。

    同一条消息重发时，复用已保存的回复、任务上下文和证据引用快照，或等待仍在运行的任务。
    如果同一个消息编号对应了不同内容，就返回 HTTP 409。
    """
    key = str(msg.message_id)
    payload = {"text": msg.text}
    cached = row["requests"].get(key)
    if cached:
        if cached["payload"] != payload:
            raise HTTPException(409, "消息编号已绑定其他内容")
        return cached["answer"]

    # 同一会话由 store.access 串行化。请求断开后，重发相同消息可接回原任务。
    pending = row.get("inflight")
    if pending:
        if pending["id"] != key or pending["payload"] != payload:
            raise HTTPException(409, "上一条消息正在恢复，请使用原消息编号重试")
    else:
        agent = row["active"] or agent_factory()
        if row["active"]:
            run = agent.resume(msg.text)
        else:
            history = [
                {"role": item["role"], "content": item["text"][:MESSAGE_LIMIT]}
                for item in row["messages"][-HISTORY_LIMIT:]
            ]
            run = agent.prompt(msg.text, task_id=str(uuid5(UUID(row["id"]), key)), history=history)
        pending = {"id": key, "payload": payload, "agent": agent, "run": asyncio.create_task(run)}
        row["inflight"] = pending

    try:
        result = await asyncio.shield(pending["run"])
    except Exception:
        row["inflight"] = None
        raise

    task = result.task_id
    at = datetime.now(UTC).isoformat(timespec="seconds")
    answer = {"role": "assistant", "task_id": task, "at": at, "trace": result.trace,
              "text": result.reply, "phase": result.phase, "task_context": result.task_context.snapshot()}
    if evidence := result.evidence_store.metadata():
        answer["evidence"] = evidence
    row["active"] = pending["agent"] if result.phase == "waiting_input" else None
    row["messages"].extend(
        [{"role": "user", "text": msg.text, "at": at, "task_id": task}, answer]
    )
    row["requests"][key] = {"payload": payload, "answer": answer}
    row["inflight"] = None
    store.save(row)
    return answer


def mount_conversations(app: FastAPI, store: MemoryStore, agent_factory) -> None:
    """给应用注册创建会话、查看历史、发送消息和查询任务的接口。"""
    @app.post("/conversations")
    async def create(request: Request, response: Response):
        """为当前用户创建会话，并返回后续发消息时要用的会话编号。"""
        owner = ensure_session(request, response)
        return {"id": store.create(owner)["id"]}

    @app.get("/conversations/{cid}")
    async def history(cid: UUID, owner: SessionOwner):
        """核对会话归属后，返回用户和 Agent 已经发送的消息。"""
        async with store.access(str(cid), owner) as row:
            return {"id": row["id"], "messages": row["messages"], "resource": {}}

    @app.post("/conversations/{cid}/messages")
    async def send(cid: UUID, msg: Message, owner: SessionOwner):
        """在指定会话里处理用户消息。同一会话的请求依次处理，避免重复执行或打乱消息顺序。"""
        async with store.access(str(cid), owner) as row:
            return await deliver(row, msg, store, agent_factory)

    @app.get("/conversations/{cid}/tasks/{task}")
    async def task_status(cid: UUID, task: UUID, owner: SessionOwner):
        """从最新的消息往前查，返回指定任务最近一次的回复、状态和执行轨迹。"""
        async with store.access(str(cid), owner) as row:
            for message in reversed(row["messages"]):
                if message["task_id"] == str(task) and message["role"] == "assistant":
                    return message
            raise HTTPException(404, "无此任务")
