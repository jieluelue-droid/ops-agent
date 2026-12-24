"""只保存当前请求的观测，按模型发起调用的顺序登记。"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from .types import Evidence, EvidenceBatch

if TYPE_CHECKING:
    from agent import Call


class EvidenceStore:
    def __init__(self):
        """为新任务准备独立的内存记录和编号。"""
        self._records: dict[str, Evidence] = {}
        self._next_id = 1

    @classmethod
    def restore(cls, task_id: str, records: list[Evidence]) -> EvidenceStore:
        """按原编号重建本任务的证据和下一个可用编号。"""
        store = cls()
        for item in records:
            if item.task_id != task_id or item.id in store._records:
                raise ValueError("证据与任务不匹配")
            store._records[item.id] = item
            store._next_id = max(store._next_id, int(item.id[1:]) + 1)
        return store

    def reset(self):
        """排队请求开始时清空旧记录，保留编号进度，避免旧消息中的编号指向新数据。"""
        self._records.clear()

    def add_batch(self, task_id: str, call: "Call", collected_at: datetime,
                  batch: EvidenceBatch) -> list[dict]:
        """完整构造并序列化引用后再一次性写入，避免留下部分记录。"""
        records = []
        for index, (observation, validation) in enumerate(batch.items):
            records.append(Evidence(
                id=f"E{self._next_id + index}", task_id=task_id, tool_name=call.name,
                call_id=call.id, index=index, collected_at=collected_at,
                **observation.model_dump(), **validation.model_dump(),
            ))
        refs = [item.metadata() for item in records]
        self._records.update((item.id, item) for item in records)
        self._next_id += len(records)
        return refs

    def get(self, evidence_id: str) -> Evidence | None:
        """按编号取出独立副本，未知编号返回空值。"""
        item = self._records.get(evidence_id)
        return item.model_copy(deep=True) if item else None

    def list(self, *, tool_name: str | None = None, call_id: str | None = None) -> list[Evidence]:
        """按工具名和调用编号筛选，按登记顺序返回副本。"""
        return [item.model_copy(deep=True) for item in self._records.values()
                if (tool_name is None or item.tool_name == tool_name)
                and (call_id is None or item.call_id == call_id)]

    def metadata(self) -> list[dict]:
        """生成当前所有证据的引用快照，供策略和会话查看。"""
        return [item.metadata() for item in self._records.values()]
