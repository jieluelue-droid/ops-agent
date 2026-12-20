"""按业务配置采集工具观测。领域校验由调用方显式传入。"""

from collections.abc import Sequence
from copy import deepcopy
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .types import (
    EvidenceAdapter, EvidenceBatch, EvidenceValidator, Label, Observation, ValidationResult,
)

if TYPE_CHECKING:
    from desk.agent import Call


class ToolMapping(BaseModel):
    """一个工具对应一份输出映射。字段名只读取当前对象的直接属性。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    source: Label | None = None
    items_field: Label | None = None
    observed_at: Label | None = None
    scope_mapping: dict[Label, Label] = Field(default_factory=dict)

    def extract(self, call: "Call", data: JsonValue) -> list[Observation]:
        """默认保留完整结果，配置列表字段时按原始顺序逐条提取。"""
        if data is None:
            return []
        rows = [data]
        if self.items_field is not None:
            if not isinstance(data, dict):
                raise ValueError("expected an object with a list field")
            rows = data[self.items_field]
        if not isinstance(rows, list):
            raise ValueError("expected a list of observations")
        observations = []
        for row in rows:
            if row is None or ((self.scope_mapping or self.observed_at) and not isinstance(row, dict)):
                raise ValueError("invalid observation row")
            scope = {key: row[field] for key, field in self.scope_mapping.items()}
            # 只解析明确的日期时间，拒绝自动猜测秒、毫秒或本地时区。
            observed_at = datetime.fromisoformat(row[self.observed_at]) if self.observed_at else None
            observations.append(Observation(source=self.source or call.name, data=row,
                                            scope=scope, observed_at=observed_at))
        return observations


class EvidencePolicy(BaseModel):
    """省略工具清单时采集所有成功的业务调用，指定清单后只采集列出的工具。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    mode: Literal["disabled", "optional", "required"] = "optional"
    tools: dict[Label, ToolMapping] | None = None


class EvidenceManager:
    """通用证据插件。同步适配和校验运行在 Runtime 的工作线程内。"""

    def __init__(self, *, mode="optional", tools=None, adapter: EvidenceAdapter | None = None,
                 validator: EvidenceValidator | None = None):
        """保存采集策略和可信扩展。自定义适配器接管入选工具的字段提取。"""
        self.policy = EvidencePolicy(mode=mode, tools=tools)
        self.adapter = adapter
        self.validator = validator

    def process(self, call: "Call", result: dict, task_context: dict) -> EvidenceBatch | dict:
        """只处理选中的工具。任何一条观测未通过校验时，拦截整次调用的原文。"""
        tools = self.policy.tools
        if (self.policy.mode == "disabled" or result["status"] != "ok"
                or (tools is not None and call.name not in tools)):
            return result

        adapter = self.adapter
        if adapter is None:
            adapter = tools[call.name] if tools is not None else ToolMapping()
        try:
            observations = adapter.extract(call, deepcopy(result["data"]))
        except (KeyError, TypeError, ValueError):
            return {"status": "error", "code": "evidence_mapping"}
        if not isinstance(observations, Sequence) or isinstance(observations, (str, bytes)):
            return {"status": "error", "code": "evidence_protocol"}
        if not observations:
            if self.policy.mode == "required":
                return {"status": "error", "code": "evidence_missing"}
            return result

        items = []
        for observation in observations:
            if not isinstance(observation, Observation):
                return {"status": "error", "code": "evidence_protocol"}
            validation = ValidationResult()
            if self.validator is not None:
                validation = self.validator.validate(observation.model_copy(deep=True), deepcopy(task_context))
                if not isinstance(validation, ValidationResult):
                    return {"status": "error", "code": "evidence_protocol"}
            if validation.status == "invalid":
                return {"status": "error", "code": "evidence_invalid"}
            items.append((observation, validation))
        return EvidenceBatch(items=tuple(items))
