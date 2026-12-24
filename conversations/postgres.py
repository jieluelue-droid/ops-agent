"""每个仓储绑定一次请求的空间身份，所有查询都经过 PostgreSQL 行级权限。"""

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import exists, or_, select

from database.models import (
    Agent,
    Conversation,
    Message,
    MessageRequest,
    Task,
    TaskEvent,
    ToolCall,
)

from .views import HISTORY_LIMIT, MESSAGE_LIMIT


def utcnow():
    """统一生成带时区的时间戳，便于接口和数据库比较。"""
    return datetime.now(UTC)


def summary(row, code):
    """返回私聊列表中的公开字段，标题为空时提供默认名称。"""
    return {
        "id": str(row.id), "tenant_id": str(row.tenant_id), "agent_code": code,
        "title": row.title or "新对话", "model_id": row.model_id, "status": row.status,
        "created_at": row.created_at, "last_message_at": row.last_message_at,
    }


def visible(cid):
    """仅已提交的投递参与历史和新任务上下文，过滤授权中止或仍在处理的输入。"""
    accepted = exists().where(
        MessageRequest.tenant_id == Message.tenant_id,
        MessageRequest.conversation_id == cid,
        MessageRequest.input_message_id == Message.id,
        MessageRequest.status == "completed",
    )
    return select(Message).where(Message.conversation_id == cid, or_(Message.role == "assistant", accepted))


async def context(session, cid, before):
    """从本次用户消息之前选取最近的对话，避免重试时重复追加输入。"""
    query = visible(cid).where(Message.seq < before).order_by(Message.seq.desc()).limit(HISTORY_LIMIT)
    rows = (await session.scalars(query)).all()
    return [{"role": item.role, "content": item.content[:MESSAGE_LIMIT]} for item in reversed(rows)]


async def conversation(session, cid, *, lock=False):
    """读取本人会话，写操作总是先锁会话再锁任务，保持锁顺序一致。"""
    statement = select(Conversation, Agent.code).join(Agent, Agent.id == Conversation.agent_id).where(
        Conversation.id == cid
    )
    if lock:
        statement = statement.with_for_update(of=Conversation)
    found = (await session.execute(statement)).one_or_none()
    if not found:
        raise HTTPException(404, "找不到此会话")
    return found


async def find_task(session, cid, task_id, *, lock=False):
    """任务编号和路径上的会话必须同时匹配。"""
    query = select(Task).where(Task.conversation_id == cid, Task.id == task_id)
    task = await session.scalar(query.with_for_update() if lock else query)
    if task is None:
        raise HTTPException(404, "无此任务")
    return task


async def active(session, cid):
    """一段私聊最多有一个运行中或正在等待补充的任务。"""
    return await session.scalar(select(Task).where(
        Task.conversation_id == cid, Task.phase.in_(("running", "waiting_input"))
    ))


def progress(task):
    """让客户端可以重新定位在途任务，并判断是否需要从断点恢复。"""
    return {
        "task_id": str(task.id), "phase": task.phase, "model_id": task.model_id,
        "step": task.step_count, "tool_calls": task.tool_call_count,
        "recoverable": task.phase == "running" and (not task.lease_until or task.lease_until <= utcnow()),
    }


def message(item):
    """按原接口格式返回消息，保留首次提交的时间和任务编号。"""
    return {"role": item.role, "task_id": str(item.task_id), "text": item.content,
            "at": item.created_at.isoformat(timespec="seconds"), **item.metadata_}


class PostgresStore:
    """在请求之间只传递标识和数据，不持有数据库会话。"""

    def __init__(self, workspace):
        """绑定经过认证的空间请求。"""
        self.workspace = workspace
        self.transaction = workspace.access.transaction
        self.identity = workspace.access.identity

    async def create(self, config):
        """只有当前角色可使用的已发布助手才可用于新建私聊。"""
        version = await self.workspace.check(config.agent_code, config.model_id)
        async with self.transaction() as session:
            row = Conversation(
                tenant_id=self.identity.tenant_id, owner_member_id=self.identity.member_id,
                agent_id=version.agent_id, title=config.title, model_id=config.model_id,
            )
            session.add(row)
            await session.flush()
            return summary(row, config.agent_code)

    async def listing(self, status, limit, offset):
        """按最近活动时间分页列出当前成员在此空间的私聊。"""
        async with self.transaction() as session:
            statement = select(Conversation, Agent.code).join(Agent, Agent.id == Conversation.agent_id)
            if status != "all":
                statement = statement.where(Conversation.status == status)
            rows = await session.execute(statement.order_by(
                Conversation.last_message_at.desc().nulls_last(), Conversation.created_at.desc(),
                Conversation.id
            ).offset(offset).limit(limit))
            return [summary(row, code) for row, code in rows]

    async def edit(self, cid, change):
        """修改标题或归档状态，避免归档隐藏还需要处理的任务。"""
        async with self.transaction() as session:
            row, code = await conversation(session, cid, lock=True)
            if change.title:
                row.title = change.title
            if change.status and row.status != change.status:
                if change.status == "archived" and await active(session, cid):
                    raise HTTPException(409, "请先完成或取消当前任务")
                row.status = change.status
                row.archived_at = utcnow() if change.status == "archived" else None
            return summary(row, code)

    async def history(self, cid, before=None, limit=None):
        """支持按序号向前翻页。默认完整返回，兼容原客户端。"""
        async with self.transaction() as session:
            row, code = await conversation(session, cid)
            query = visible(cid).order_by(Message.seq.desc())
            if before:
                query = query.where(Message.seq < before)
            if limit:
                query = query.limit(limit + 1)
            rows = (await session.scalars(query)).all()
            more = limit and len(rows) > limit
            shown = rows[:limit]
            task = await active(session, cid)
            return {
                **summary(row, code), "resource": {}, "messages": [message(m) for m in reversed(shown)],
                "next_before": shown[-1].seq if more else None, "active_task": progress(task) if task else None,
            }

    async def status(self, cid, task_id):
        """返回当前进度，完成或暂停后可直接取得最近一次回复。"""
        async with self.transaction() as session:
            task = await find_task(session, cid, task_id)
            if task.phase == "failed" and task.finish_reason in ("access_denied", "checkpoint_error"):
                return progress(task)
            if task.phase != "running" and task.last_reply_message_id:
                return message(await session.get(Message, task.last_reply_message_id))
            return progress(task)

    async def events(self, cid, task_id, after, limit):
        """按顺序增量查询执行记录，仅返回允许用户查看的进度和用量。"""
        async with self.transaction() as session:
            _, code = await conversation(session, cid)
            task = await find_task(session, cid, task_id)
            result = await session.execute(
                select(TaskEvent, ToolCall.tool_name, ToolCall.provider_call_id)
                .outerjoin(ToolCall, ToolCall.id == TaskEvent.tool_call_id)
                .where(TaskEvent.task_id == task_id, TaskEvent.event_seq > after)
                .order_by(TaskEvent.event_seq).limit(limit)
            )
            items = [
                {"seq": e.event_seq, "kind": e.kind, "step": e.step_no, "status": e.status,
                 "elapsed_ms": e.elapsed_ms, "reason": e.reason, "tool": name, "call_id": call_id,
                 "input_tokens": e.input_tokens, "output_tokens": e.output_tokens,
                 "attempt": e.attempt_no, "at": e.created_at, **e.metadata_}
                for e, name, call_id in result
            ]
        await self.workspace.check(code, task.model_id, task.agent_version_id)
        return items
