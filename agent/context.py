"""保存本次任务的目标和范围，区分模型描述、宿主解析和用户确认。"""

import json
from dataclasses import asdict, dataclass, field
from typing import Annotated, Literal

from pydantic import ConfigDict, StringConstraints, TypeAdapter, ValidationError
from typing_extensions import TypedDict


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Key = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z_][a-zA-Z0-9_.-]{0,63}$")]
# 资源名可能包含有意义的前后空格，只拒绝全空白，精确保留原值。
ScopeValue = Annotated[str, StringConstraints(pattern=r"\S", max_length=2000)]
Scope = dict[Key, ScopeValue]
SCOPE = TypeAdapter(Scope)


class ContextUpdate(TypedDict, total=False):
    """模型只可提交这些字段，原始请求、来源和确认状态由程序维护。"""

    __pydantic_config__ = ConfigDict(extra="forbid", strict=True)
    goal: Text
    scope: Scope
    constraints: dict[Key, bool]
    missing_fields: list[Key]
    expected_output: list[Text]


UPDATE = TypeAdapter(ContextUpdate)
SET_CONTEXT = {
    "name": "set_task_context",
    "description": (
        "单独调用，按需提交或补充本次任务。普通问答可直接回答。"
        "scope 用字段名和字符串值表示，只提取用户明确给出的信息，保留模糊时间原文。"
        "受限工具需要先确定对应范围，缺失时用 ask_user 追问，不能从历史任务或工具结果推断授权。"
        "constraints 只支持 read_only=true。"
    ),
    "parameters": {**UPDATE.json_schema(), "minProperties": 1},
}


def mismatch(key, expected, actual):
    """指出哪个字段与已确定的范围冲突，供模型修正调用。"""
    return {"status": "error", "code": "scope_mismatch", "field": key,
            "expected": expected, "actual": actual}


@dataclass
class TaskContext:
    """单个任务的上下文。只有宿主和用户确认的值能用于受限工具。"""

    original_request: str
    goal: str
    scope: dict[str, str] = field(default_factory=dict)
    constraints: dict[str, bool] = field(default_factory=lambda: {"read_only": True})
    missing_fields: list[str] = field(default_factory=list)
    expected_output: list[str] = field(default_factory=list)
    scope_sources: dict[str, Literal["host", "user", "model"]] = field(default_factory=dict)
    pending_scope: dict[str, str] = field(default_factory=dict)

    def snapshot(self):
        """生成独立快照，后续补充信息不会改变之前的回复。"""
        return asdict(self)

    def _save(self, values, source):
        """记录字段与来源，移除已经补齐的缺失项。"""
        self.scope.update(values)
        self.scope_sources.update(dict.fromkeys(values, source))
        self.missing_fields = [key for key in self.missing_fields if key not in values]

    def accept_input(self, text, resolver):
        """仅处理当前用户输入。只有对程序生成的确认问题明确回复确认，才采纳待定范围。"""
        if self.pending_scope:
            if text.strip() == "确认":
                self._save(self.pending_scope, "user")
                self.pending_scope.clear()
                return True
            self.pending_scope.clear()
        if resolver is not None:
            values = SCOPE.validate_python(resolver(text), strict=True)
            for key, value in values.items():
                if self.scope_sources.get(key) in ("user", "host") and self.scope[key] != value:
                    return False
            self._save(values, "host")
        return True

    def propose(self, arguments, protected):
        """先校验整份提议，再保存摘要。需要授权的字段单独等待用户确认。"""
        try:
            patch = UPDATE.validate_python(arguments)
        except ValidationError:
            return {"status": "error", "code": "invalid_task_context"}
        if not patch or patch.get("constraints", {}) not in ({}, {"read_only": True}):
            return {"status": "error", "code": "invalid_task_context"}

        descriptive, pending = {}, {}
        for key, value in patch.get("scope", {}).items():
            if self.scope_sources.get(key) in ("user", "host"):
                if self.scope[key] != value:
                    return mismatch(key, self.scope[key], value)
            elif key in protected:
                pending[key] = value
            else:
                descriptive[key] = value

        self.goal = patch.get("goal", self.goal)
        self.expected_output = patch.get("expected_output", self.expected_output)
        missing = patch.get("missing_fields", self.missing_fields)
        required = [key for key in self.missing_fields if key in protected]
        self.missing_fields = list(dict.fromkeys(
            key for key in [*required, *missing, *pending] if key not in self.scope
        ))
        self._save(descriptive, "model")
        self.pending_scope = pending
        return {"status": "ok", "data": self.snapshot()}

    def question(self):
        """用程序保存的确切候选值生成确认问题，不采用模型拟定的授权文案。"""
        values = json.dumps(self.pending_scope, ensure_ascii=False)
        return f"本次只读查询的范围为 {values}。同意请回复“确认”，否则请说明需要调整的范围。"

    def check_call(self, bindings, arguments):
        """逐项比对受限参数，缺失或不符时阻止工具执行。"""
        missing = [key for key in bindings if self.scope_sources.get(key) not in ("host", "user")]
        if missing:
            self.missing_fields = list(dict.fromkeys([*self.missing_fields, *missing]))
            return {"status": "error", "code": "missing_scope", "missing": missing,
                    "bindings": bindings, "message": "请先单独调用 set_task_context，信息不足时追问用户。"}
        for key, argument in bindings.items():
            if arguments.get(argument) != self.scope[key]:
                return mismatch(key, self.scope[key], arguments.get(argument))
        return None


class TranscriptContext:
    """只使用对话记录，不允许模型通过内置工具提议任务范围。"""

    structured = False

    async def prepare(self, turn):
        """按原顺序返回本轮消息副本，保留工具调用和结果的配对。"""
        return turn.messages


class StructuredContext(TranscriptContext):
    """保留完整的对话记录，同时开放由宿主校验的任务上下文工具。"""

    structured = True
