"""在短事务内分配消息序号、认领任务和处理重复请求。"""

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from uuid import UUID, uuid4, uuid5

from fastapi import HTTPException
from sqlalchemy import select

from agent.context import TaskContext
from database.models import Message, MessageRequest, Task
from tenants.execution import Version

from .postgres import PostgresStore, active, context, conversation, find_task, utcnow
from .views import Message as Input

LEASE = timedelta(seconds=12)
MAX_ATTEMPTS = 5


@dataclass
class Ticket:
    """一条消息的一次执行权。只有当前租约持有者可写入任务结果。"""

    store: PostgresStore
    cid: UUID
    request_id: UUID
    task_id: UUID
    code: str
    model: str
    version: Version
    owner: str | None = None
    text: str = ""
    history: list | None = None
    cached: dict | None = None

    async def check(self):
        """每次复用响应、发出结果或恢复任务前重新检查权限。"""
        return await self.store.workspace.check(self.code, self.model, self.version.id)

    async def owned(self, session):
        """拒绝过期工作进程、并发停止或已被接管的任务继续写入。"""
        task = await find_task(session, self.cid, self.task_id, lock=True)
        if (task.phase != "running" or task.lease_owner != self.owner
                or not task.lease_until or task.lease_until <= utcnow()):
            raise HTTPException(409, "任务已结束或执行权发生变化")
        task.lease_until = utcnow() + LEASE
        return task


def digest(msg):
    """一并比较正文和用户明确选择的模型，省略模型时仍保留原请求语义。"""
    body = json.dumps([msg.text, msg.model_id], ensure_ascii=False).encode()
    return hashlib.sha256(body).hexdigest()


async def existing(session, cid, key):
    """按会话内的客户端编号查找历史请求。"""
    return await session.scalar(select(MessageRequest).where(
        MessageRequest.conversation_id == cid, MessageRequest.client_message_id == key
    ))


async def lookup_delivery(session, cid, msg):
    """锁内外使用相同的规则确定模型和任务，恢复时固定版本。"""
    row, code = await conversation(session, cid)
    request = await existing(session, cid, msg.message_id)
    if request:
        if request.payload_hash != digest(msg):
            raise HTTPException(409, "消息编号已绑定其他内容")
        if request.status == "failed":
            raise HTTPException(409, "原请求已停止，请重新发起任务")
        task = await find_task(session, cid, request.task_id)
        return row, code, request, task, task.model_id
    if row.status == "archived":
        raise HTTPException(409, "请先恢复已归档的对话")
    task = await active(session, cid)
    if task and task.phase == "running":
        raise HTTPException(409, "上一条消息仍在处理，请稍后重试或恢复原任务")
    model = msg.model_id or row.model_id
    if task and task.model_id != model:
        raise HTTPException(409, "请用原模型完成当前追问，再切换模型")
    return row, code, None, task, model


async def reserve(store, cid, msg):
    """先授权，再串行分配本次投递。等待授权时不占用数据库连接。"""
    async with store.transaction() as session:
        _, code, _, current, selected = await lookup_delivery(session, cid, msg)
    pinned = current.agent_version_id if current else None
    version = await store.workspace.check(code, selected, pinned)
    async with store.transaction() as session:
        await conversation(session, cid, lock=True)
        row, code, request, task, model = await lookup_delivery(session, cid, msg)
        if model != selected or (task and task.agent_version_id != version.id) or (
            not request and (task and task.id) != (current and current.id)
        ):
            raise HTTPException(409, "当前会话状态已改变，请刷新后重试")
        if request:
            if request.status == "completed" or (task.lease_until and task.lease_until > utcnow()):
                return Ticket(store, cid, request.id, task.id, code, model, version,
                              cached=request.response_snapshot)
            task = await session.scalar(select(Task).where(Task.id == task.id).with_for_update()
                                        .execution_options(populate_existing=True))
            if task.phase != "running" or (task.lease_until and task.lease_until > utcnow()):
                return Ticket(store, cid, request.id, task.id, code, model, version)
            if task.attempt_no >= MAX_ATTEMPTS:
                raise HTTPException(409, "已达到恢复次数上限，请取消原任务后重新发起")
            task.attempt_no += 1
            incoming = await session.get(Message, request.input_message_id)
        else:
            if task is None:
                task = Task(
                    id=uuid5(cid, str(msg.message_id)), tenant_id=row.tenant_id,
                    conversation_id=cid, agent_id=row.agent_id, agent_version_id=version.id,
                    initiator_member_id=row.owner_member_id, phase="running", model_id=model,
                    task_context=TaskContext(msg.text, msg.text).snapshot(),
                )
                session.add(task)
                await session.flush()
            else:
                task.phase = "running"
                task.attempt_no = 1
            incoming = Message(
                id=uuid4(), tenant_id=row.tenant_id, conversation_id=cid, task_id=task.id,
                seq=row.next_seq, role="user", content=msg.text, author_member_id=row.owner_member_id,
                metadata_={"model_id": model, "client_message_id": str(msg.message_id)},
            )
            row.next_seq += 1
            session.add(incoming)
            await session.flush()
            request = MessageRequest(
                id=uuid4(), tenant_id=row.tenant_id, conversation_id=cid,
                client_message_id=msg.message_id, payload_hash=digest(msg),
                task_id=task.id, input_message_id=incoming.id,
            )
            session.add(request)
        task.lock_version += 1
        task.lease_owner = str(uuid4())
        task.lease_until = utcnow() + LEASE
        history = await context(session, cid, incoming.seq)
        return Ticket(store, cid, request.id, task.id, code, model, version, task.lease_owner,
                      incoming.content, history)


async def interrupted(store, cid, task_id):
    """恢复入口只接受任务编号，原始消息与模型选择由数据库重建。"""
    async with store.transaction() as session:
        task = await find_task(session, cid, task_id)
        if task.phase != "running":
            raise HTTPException(409, "只有运行中断的任务可以恢复")
        request = await session.scalar(select(MessageRequest).where(
            MessageRequest.task_id == task_id, MessageRequest.status == "processing"
        ))
        if not request:
            raise HTTPException(409, "缺少原始消息")
        item = await session.get(Message, request.input_message_id)
        msg = Input(message_id=request.client_message_id, text=item.content)
        if digest(msg) != request.payload_hash:
            msg.model_id = task.model_id
        return msg
