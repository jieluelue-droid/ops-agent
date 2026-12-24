"""把消息结果、任务终态和幂等回执作为一个整体提交。"""

from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select

from agent.checkpoint import snapshot
from database.models import Message, MessageRequest

from .journal import append_event, close_calls
from .postgres import conversation, find_task, message, utcnow
from .views import answer_for


async def publish(session, row, task, request, answer):
    """将用户可见的回复和首次投递结果绑定，避免重试返回后续轮次的内容。"""
    now = utcnow()
    reply = Message(
        id=uuid4(), tenant_id=row.tenant_id, conversation_id=row.id, seq=row.next_seq,
        task_id=task.id, role="assistant", content=answer["text"], created_at=now,
        metadata_={k: v for k, v in answer.items() if k not in {"text", "role", "task_id", "at"}},
    )
    session.add(reply)
    row.next_seq += 1
    row.last_message_at = now
    row.model_id = task.model_id
    if not row.title and request is not None:
        original = await session.get(Message, request.input_message_id)
        row.title = " ".join(original.content.split())[:48] or "新对话"
    await session.flush()
    task.last_reply_message_id = reply.id
    task.lease_owner = task.lease_until = None
    task.phase = answer["phase"]
    task.finished_at = None if task.phase == "waiting_input" else now
    answer = message(reply)
    if request is not None:
        request.answer_message_id = reply.id
        request.status = "completed"
        request.finished_at = now
        request.response_snapshot = answer
    return answer


async def complete(ticket, journal, state):
    """只允许仍在执行本次投递的进程提交最终结果或等待输入的检查点。"""
    saved = await snapshot(journal.agent, "waiting_input") if state.phase == "waiting_input" else None
    await ticket.check()
    if state.problem == "access_denied":
        raise HTTPException(403, "任务执行权限已失效")
    async with ticket.store.transaction() as session:
        row, _ = await conversation(session, ticket.cid, lock=True)
        task = await ticket.owned(session)
        request = await session.get(MessageRequest, ticket.request_id)
        await journal.save_execution(session, task, state, saved)
        await close_calls(session, task, "unknown")
        task.finish_reason = state.trace[-1].get("reason") if state.trace else None
        return await publish(session, row, task, request, answer_for(state, task.model_id))


async def reject(ticket, reason):
    """授权失败等情况只记录停止原因和去重标记，不把结果写入私聊。"""
    async with ticket.store.transaction() as session:
        await conversation(session, ticket.cid, lock=True)
        task = await find_task(session, ticket.cid, ticket.task_id, lock=True)
        if task.lease_owner != ticket.owner or task.phase != "running":
            return
        request = await session.get(MessageRequest, ticket.request_id)
        request.status = "failed"
        request.finished_at = utcnow()
        task.phase = "failed"
        task.finished_at = request.finished_at
        task.lease_owner = task.lease_until = None
        task.problem_code = task.finish_reason = reason
        await close_calls(session, task, "unknown")
        await append_event(session, task, "finish", "failed", trace={"reason": reason})


async def cancel(store, cid, task_id):
    """取消运行或追问，先在库中收回执行权，迟到的结果不能覆盖取消记录。"""
    async with store.transaction() as session:
        row, _ = await conversation(session, cid, lock=True)
        task = await find_task(session, cid, task_id, lock=True)
        if task.phase == "aborted":
            return message(await session.get(Message, task.last_reply_message_id))
        if task.phase not in ("running", "waiting_input"):
            raise HTTPException(409, "任务已经结束")
        request = await session.scalar(select(MessageRequest).where(
            MessageRequest.task_id == task_id, MessageRequest.status == "processing"
        ))
        task.finish_reason = "aborted"
        await close_calls(session, task, "aborted")
        await append_event(session, task, "finish", "aborted", trace={"reason": "aborted"})
        return await publish(session, row, task, request, {
            "text": "任务已取消。", "phase": "aborted", "model_id": task.model_id,
            "trace": [{"kind": "finish", "status": "aborted", "reason": "aborted", "step": task.step_count}],
            "task_context": task.task_context,
        })
