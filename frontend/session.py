"""仅保留当前页面的导航、最近会话和未确认消息。对话记录由后端提供。"""

from collections import Counter
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from .api import Api, ApiError


def display_names(names: dict[str, str]) -> dict[str, str]:
    """同名空间、助手或模型附加编号，避免下拉框选错对象。"""
    counts = Counter(names.values())
    return {key: name if counts[name] == 1 else f"{name} · {key}" for key, name in names.items()}


@dataclass
class Thread:
    """网络中断时保留原请求，重试由后端通过 message_id 去重。"""

    id: str
    title: str = "新对话"
    pending: dict | None = None

    def send(self, api: Api, root: str, text: str, model: str, *, notify=None) -> dict:
        """先固定编号、正文和模型，再提交消息。只允许原样重试未知结果。"""
        if self.pending is None:
            self.pending = {"message_id": str(uuid4()), "text": text, "model_id": model}
        elif (self.pending["text"], self.pending["model_id"]) != (text, model):
            raise ApiError(409, "上一条消息的结果还未确认，请先重试。")
        try:
            path = f"{root}/conversations/{self.id}/messages"
            if notify:
                reply = api.post(path + "/stream", _on_event=notify, **self.pending)
            else:
                reply = api.post(path, **self.pending)
        except ApiError as exc:
            if 400 <= exc.status < 500 and exc.status != 408:
                self.pending = None
            raise
        self.pending = None
        return reply


@dataclass
class Inbox:
    """每个空间成员拥有独立的最近会话列表，切换账号后整个丢弃。"""

    current: str | None = None
    recent: dict[str, Thread] = field(default_factory=dict)

    def sync(self, rows):
        """以后端顺序刷新会话列表，保留重试所需的原始请求。"""
        recent = {}
        for row in reversed(rows):
            cid = row["id"]
            thread = self.recent.get(cid) or Thread(cid)
            thread.title = row["title"] or "新对话"
            recent[cid] = thread
        for cid, thread in self.recent.items():
            if thread.pending or cid == self.current:
                recent.setdefault(cid, thread)
        self.recent = recent

    def open(self, cid: str, title: str = "") -> Thread:
        """记录已成功创建或读取的会话，用首条消息作为标题。"""
        self.current = str(UUID(cid))
        thread = self.recent.pop(self.current, None) or Thread(self.current)
        if title:
            line = " ".join(title.split())
            thread.title = line[:18] + ("…" if len(line) > 18 else "")
        self.recent[self.current] = thread
        return thread

    def forget(self) -> None:
        """后端已丢失这个会话时移除本地入口。"""
        self.recent.pop(self.current, None)
        self.current = None
