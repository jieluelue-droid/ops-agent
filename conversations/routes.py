"""个人空间和企业空间共用会话、任务与流式接口。"""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse

from auth.routes import AuthRoute
from tenants.execution import (
    AssistantInfo,
    WorkspaceSession,
    personal_session,
    scoped_session,
)
from tenants.models import ModelInfo
from tenants.schemas import SPACE_RESPONSES

from .memory import MemoryService, deliver
from .postgres import PostgresStore
from .requests import interrupted
from .service import Runs
from .store import MemoryStore
from .stream import stream_response
from .views import EditConversation, Message, NewConversation

__all__ = ["Message", "deliver", "mount_conversations"]


def mount_conversations(app: FastAPI, store: MemoryStore | None = None) -> None:
    """服务默认使用 PostgreSQL，独立测试可以显式提供内存存储。"""
    app.state.runs = Runs()
    memory = store or MemoryStore()
    for prefix, dependency in (("/tenants/{tenant_id}", scoped_session), ("", personal_session)):
        app.include_router(_routes(memory, app.state.runs, dependency, store is not None), prefix=prefix)


def _routes(memory, runs, dependency, in_memory) -> APIRouter:
    """路径决定空间，存储方式只由服务端装配决定。"""
    router = APIRouter(tags=["空间会话"], route_class=AuthRoute, responses=SPACE_RESPONSES)
    Session = Annotated[WorkspaceSession, Depends(dependency)]

    def repository(session):
        """离线宿主没有数据库对象，真实连接异常时保留错误。"""
        if in_memory or session.access.db is None:
            return MemoryService(memory, session)
        return PostgresStore(session)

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
        """新建私聊，可以选择助手、模型和标题。"""
        return await repository(session).create(data or NewConversation())

    @router.get("/conversations")
    async def listing(session: Session, status: Literal["active", "archived", "all"] = "active",
                      limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
        """分页列出本人在当前空间的对话，默认隐藏已归档的记录。"""
        return await repository(session).listing(status, limit, offset)

    @router.patch("/conversations/{cid}")
    async def edit(cid: UUID, change: EditConversation, session: Session):
        """修改标题、归档或恢复会话。"""
        return await repository(session).edit(cid, change)

    @router.get("/conversations/{cid}")
    async def history(cid: UUID, session: Session, before: int | None = Query(None, ge=1, lt=2**63),
                      limit: int | None = Query(None, ge=1, le=200)):
        """读取历史消息和活动任务，结合 next_before 向前翻页。"""
        return await repository(session).history(cid, before, limit)

    async def dispatch(store, cid, msg, streaming):
        """普通与流式消息使用相同的任务认领和去重规则。"""
        if isinstance(store, MemoryService):
            return await store.send(cid, msg, streaming)
        ticket, run = await runs.start(store, cid, msg, streaming)
        if streaming:
            return stream_response(runs, ticket, run)
        return await runs.answer(ticket, run)

    @router.post("/conversations/{cid}/messages")
    async def send(cid: UUID, msg: Message, session: Session):
        """发起任务或回答追问，等待完整回复。"""
        return await dispatch(repository(session), cid, msg, False)

    @router.post("/conversations/{cid}/messages/stream", responses={
        200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}
    }, response_class=StreamingResponse)
    async def stream(cid: UUID, msg: Message, session: Session):
        """通过 SSE 依次返回任务编号、文字增量、工具进度以及最终结果。"""
        return await dispatch(repository(session), cid, msg, True)

    @router.get("/conversations/{cid}/tasks/{task}")
    async def task_status(cid: UUID, task: UUID, session: Session):
        """查询当前执行进度、追问或已完成的回答。"""
        return await repository(session).status(cid, task)

    @router.get("/conversations/{cid}/tasks/{task}/events")
    async def events(cid: UUID, task: UUID, session: Session, after: int = Query(0, ge=0, lt=2**63),
                     limit: int = Query(100, ge=1, le=500)):
        """按任务内序号增量读取执行记录，不返回原始数据和工具参数。"""
        return await repository(session).events(cid, task, after, limit)

    @router.post("/conversations/{cid}/tasks/{task}/cancel")
    async def stop(cid: UUID, task: UUID, session: Session):
        """取消运行中或正在等待回答的任务，重复取消返回相同结果。"""
        store = repository(session)
        if isinstance(store, MemoryService):
            return await store.stop(cid, task)
        return await runs.stop(store, cid, task)

    @router.post("/conversations/{cid}/tasks/{task}/resume")
    async def resume(cid: UUID, task: UUID, session: Session):
        """接管已中断的运行任务，等待用户回答时请使用消息接口。"""
        store = repository(session)
        if isinstance(store, MemoryService):
            raise HTTPException(409, "内存模式无法恢复进程中断的任务")
        return await dispatch(store, cid, await interrupted(store, cid, task), False)

    return router
