"""把可恢复状态、工具回执、证据和轨迹保存在同一任务的短事务中。"""

from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select, update

from agent.checkpoint import SCHEMA, restore, snapshot
from database.models import EvidenceRecord, TaskCheckpoint, TaskEvent, ToolCall
from evidence import Evidence

from .postgres import utcnow


async def append_event(session, task, kind, status, *, tool_id=None, details=None, trace=None):
    """调用者已锁定任务，按任务内序号追加记录，允许并行工具先后完成。"""
    trace = trace or {}
    last = await session.scalar(select(func.max(TaskEvent.event_seq)).where(TaskEvent.task_id == task.id))
    event = TaskEvent(
        tenant_id=task.tenant_id, task_id=task.id, request_no=task.request_no,
        attempt_no=task.attempt_no, step_no=trace.get("step", task.step_count), event_seq=(last or 0) + 1,
        kind=kind, status=status, tool_call_id=tool_id, reason=trace.get("reason"),
        input_tokens=trace.get("input_tokens"), output_tokens=trace.get("output_tokens"),
        elapsed_ms=trace.get("elapsed_ms"), metadata_=details or {},
    )
    session.add(event)
    return event.event_seq


async def latest(session, task):
    """只使用本任务最新检查点，不尝试用过时格式恢复。"""
    point = await session.scalar(select(TaskCheckpoint).where(
        TaskCheckpoint.task_id == task.id
    ).order_by(TaskCheckpoint.revision.desc()).limit(1))
    if point and point.schema_version != SCHEMA:
        raise HTTPException(409, "检查点版本不兼容")
    return point


async def evidence_for(session, task):
    """通过内部调用主键恢复证据，外部工具编号在不同步骤重复也不会串联。"""
    rows = await session.execute(
        select(EvidenceRecord, ToolCall).join(ToolCall, ToolCall.id == EvidenceRecord.tool_call_id)
        .where(EvidenceRecord.task_id == task.id, EvidenceRecord.request_no == task.request_no)
        .order_by(EvidenceRecord.evidence_no)
    )
    return [
        Evidence(id=f"E{item.evidence_no}", task_id=str(task.id), tool_name=tool.tool_name,
                 call_id=tool.provider_call_id, index=item.item_index, collected_at=item.collected_at,
                 data=item.data, source=item.source, scope=item.scope, observed_at=item.observed_at,
                 status=item.validation_status, limitations=item.limitations)
        for item, tool in rows
    ]


async def close_calls(session, task, status):
    """中止时标记尚未确认完成的工具，不改动已保存的结果。"""
    await session.execute(update(ToolCall).where(
        ToolCall.task_id == task.id, ToolCall.status.in_(("pending", "running"))
    ).values(status=status, finished_at=utcnow()))


class Journal:
    """每次认领任务创建一个记录器，保存位置随检查点一同前进。"""

    def __init__(self, ticket, agent):
        """关联任务和内核，不保存数据库连接。"""
        self.ticket = ticket
        self.agent = agent
        self.traced = 0
        self.recorded = 0

    async def load(self):
        """从等待输入或运行中断的位置恢复，离开数据库事务后再初始化插件。"""
        async with self.ticket.store.transaction() as session:
            task = await self.ticket.owned(session)
            point = await latest(session, task)
            if not point:
                if task.step_count:
                    raise HTTPException(409, "任务缺少检查点")
                return
            records = await evidence_for(session, task)
        self.traced = len(point.state["trace"])
        self.recorded = len(records)
        await restore(self.agent, task.id, point.state, records)

    async def save_execution(self, session, task, state, saved=None):
        """完整步骤的轨迹和证据与下一步检查点一起提交。"""
        task.step_count = state.step
        task.tool_call_count = state.tool_calls
        task.task_context = state.task_context.snapshot()
        task.problem_code = state.problem or None
        calls = (await session.scalars(select(ToolCall).where(ToolCall.task_id == task.id)
                                       .order_by(ToolCall.step_no, ToolCall.call_index))).all()
        by_step = {(call.step_no, call.provider_call_id): call for call in calls}
        last = None
        for event in state.trace[self.traced:]:
            tool_id = by_step.get((event["step"], event.get("call_id")))
            details = {key: event[key] for key in ("skill", "tool") if event.get(key)}
            if event["kind"] == "model":
                details["model_id"] = task.model_id
            last = await append_event(session, task, event["kind"], event["status"], trace=event,
                                      details=details, tool_id=tool_id.id if tool_id else None)
        records = state.evidence_store.list()
        for item in records[self.recorded:]:
            call = next(c for c in reversed(calls)
                        if c.provider_call_id == item.call_id and c.tool_name == item.tool_name)
            session.add(EvidenceRecord(
                tenant_id=task.tenant_id, task_id=task.id, request_no=task.request_no,
                evidence_no=int(item.id[1:]), tool_call_id=call.id, item_index=item.index,
                source=item.source, scope=item.scope, data=item.data, observed_at=item.observed_at,
                collected_at=item.collected_at, validation_status=item.status,
                limitations=list(item.limitations),
            ))
        if saved is not None:
            if last is None:
                last = await session.scalar(select(func.max(TaskEvent.event_seq)).where(
                    TaskEvent.task_id == task.id))
            task.lock_version += 1
            session.add(TaskCheckpoint(
                tenant_id=task.tenant_id, task_id=task.id, request_no=task.request_no,
                revision=task.lock_version, schema_version=SCHEMA, last_event_seq=last or 0, state=saved,
            ))

    async def __call__(self, state, kind, data):
        """关键点写入失败会阻止内核继续调用工具，避免跳过记录直接执行。"""
        if kind in ("model_start", "batch"):
            saved = await snapshot(self.agent, kind, data.get("batch") or data.get("request"))
            async with self.ticket.store.transaction() as session:
                task = await self.ticket.owned(session)
                await self.save_execution(session, task, state, saved)
                if kind == "model_start":
                    await append_event(session, task, "model_start", "running",
                                       details={"model_id": task.model_id})
            self.traced = len(state.trace)
            self.recorded = len(state.evidence_store.metadata())
            return
        call = data["call"]
        if kind == "tool_end":
            await self.ticket.check()
        async with self.ticket.store.transaction() as session:
            task = await self.ticket.owned(session)
            entry = await session.scalar(select(ToolCall).where(
                ToolCall.task_id == task.id, ToolCall.step_no == state.step,
                ToolCall.provider_call_id == call.id
            ))
            if kind == "tool_end":
                if entry is None:
                    raise HTTPException(409, "工具记录缺失")
                result = data["result"]
                entry.status = result["status"]
                entry.result = {"status": "ok"} if entry.kind == "skill" and entry.status == "ok" else result
                entry.error_code = result.get("code")
                entry.finished_at = data["collected_at"]
                await append_event(session, task, "tool_end", entry.status, tool_id=entry.id)
                return
            if entry:
                if entry.tool_name != call.name or entry.arguments != call.arguments:
                    raise HTTPException(409, "工具记录不匹配")
                if kind == "question" or entry.kind in ("control", "skill"):
                    return
                if entry.status == "running":
                    entry.status = "unknown"
                    entry.finished_at = utcnow()
                    entry.error_code = "outcome_unknown"
                    entry.result = {"status": "error", "code": "outcome_unknown"}
                    await append_event(session, task, "tool_end", "unknown", tool_id=entry.id)
                if not entry.result:
                    raise HTTPException(409, "工具回执不可用")
                return entry.result, entry.finished_at
            question = kind == "question"
            entry = ToolCall(
                id=uuid4(), tenant_id=task.tenant_id, task_id=task.id, request_no=task.request_no,
                step_no=state.step, call_index=data.get("index", 0), provider_call_id=call.id,
                kind=data.get("source", "control"), tool_name=call.name, arguments=call.arguments,
                status="ok" if question else "running", finished_at=utcnow() if question else None,
                result={"status": "ok"} if question else None,
            )
            session.add(entry)
            await session.flush()
            await append_event(session, task, "question" if question else "tool_start",
                               entry.status, tool_id=entry.id)
