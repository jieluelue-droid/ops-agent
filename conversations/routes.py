import asyncio
from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, StringConstraints

from auth.routes import AuthRoute
from conversations.store import MemoryStore
from tenants.execution import (
    AssistantInfo,
    WorkspaceSession,
    personal_session,
    scoped_session,
)
from tenants.models import Code, ModelInfo
from tenants.schemas import SPACE_RESPONSES

HISTORY_LIMIT = 8
MESSAGE_LIMIT = 2000


class NewConversation(BaseModel):
    """用户可选助手和模型，省略时由平台提供默认项。"""

    model_config = ConfigDict(extra="forbid")
    agent_code: Code = "default"
    model_id: Code = "default"


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message_id: UUID
    model_id: Code | None = None
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MESSAGE_LIMIT)]


async def deliver(
    row, msg: Message, store: MemoryStore, agent_factory=None, *, workspace: WorkspaceSession | None = None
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
    at = datetime.now(UTC).isoformat(timespec="seconds")
    answer = {
        "role": "assistant",
        "task_id": task,
        "at": at,
        "trace": result.trace,
        "text": result.reply,
        "phase": result.phase,
        "task_context": result.task_context.snapshot(),
    }
    answer["model_id"] = row["model_id"]
    if evidence := result.evidence_store.metadata():
        answer["evidence"] = evidence
    row["active"] = pending["agent"] if result.phase == "waiting_input" else None
    row["messages"].extend([{"role": "user", "text": msg.text, "at": at, "task_id": task}, answer])
    row["requests"][key] = {"payload": payload, "answer": answer, "version": row["version"]}
    row["inflight"] = None
    store.save(row)
    return answer


def mount_conversations(app: FastAPI, store: MemoryStore) -> None:
    """每条路由共享相同的归属校验，旧地址固定指向本人的个人空间。"""
    for prefix, dependency in (("/tenants/{tenant_id}", scoped_session), ("", personal_session)):
        app.include_router(_routes(store, dependency), prefix=prefix)


def _routes(store: MemoryStore, dependency) -> APIRouter:
    """以相同方式处理显式空间和旧版个人空间地址。"""
    router = APIRouter(tags=["空间会话"], route_class=AuthRoute, responses=SPACE_RESPONSES)
    Session = Annotated[WorkspaceSession, Depends(dependency)]

    @router.get("/models")
    async def models(session: Session) -> list[ModelInfo]:
        """只展示当前身份获准的模型编号和名称。"""
        for version in await session.versions():
            if version.ready:
                space = session.access.space.model_copy(update={"role": version.role})
                return session.models.available(space)
        return []

    @router.get("/agents")
    async def agents(session: Session) -> list[AssistantInfo]:
        """查看本人在此空间可以使用的已发布助手。"""
        return [AssistantInfo.model_validate(v, from_attributes=True) for v in await session.versions()]

    @router.post("/conversations")
    async def create(session: Session, data: NewConversation | None = None):
        """在当前空间开一段私聊，可指定助手和平台模型。"""
        config = data or NewConversation()
        await session.check(config.agent_code, config.model_id)
        row = store.create(session.access.identity)
        row.update(agent_code=config.agent_code, model_id=config.model_id)
        return {"id": row["id"], "tenant_id": session.access.space.id, **config.model_dump()}

    @router.get("/conversations/{cid}")
    async def history(cid: UUID, session: Session):
        """核对成员与私聊归属后，返回对话历史和上次使用的模型。"""
        async with store.access(str(cid), session.access.identity) as row:
            await session.confirm_member()
            return {
                "id": row["id"],
                "tenant_id": session.access.space.id,
                "messages": row["messages"],
                "resource": {},
                "model_id": row["model_id"],
                "agent_code": row["agent_code"],
            }

    @router.post("/conversations/{cid}/messages")
    async def send(cid: UUID, msg: Message, session: Session):
        """发起任务或回答追问。新任务可换模型，追问沿用原模型与助手版本。"""
        async with store.access(str(cid), session.access.identity) as row:
            return await deliver(row, msg, store, workspace=session)

    @router.get("/conversations/{cid}/tasks/{task}")
    async def task_status(cid: UUID, task: UUID, session: Session):
        """只查询同一空间内本人私聊的任务轨迹。"""
        async with store.access(str(cid), session.access.identity) as row:
            await session.confirm_member()
            for message in reversed(row["messages"]):
                if message["task_id"] == str(task) and message["role"] == "assistant":
                    return message
            raise HTTPException(404, "无此任务")

    return router
