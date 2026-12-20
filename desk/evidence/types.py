"""观测来自工具，校验结论由宿主提供，证据编号和采集信息由运行内核补齐。"""

from collections.abc import Sequence
from typing import TYPE_CHECKING, Annotated, Literal, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue, StringConstraints

if TYPE_CHECKING:
    from desk.agent import Call

Label = Annotated[str, StringConstraints(pattern=r"\S")]


class Observation(BaseModel):
    """单条工具观测。只记录工具实际返回的范围和时间，缺失时留空。"""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    source: Label
    data: JsonValue
    scope: dict[Label, Label] = Field(default_factory=dict)
    observed_at: AwareDatetime | None = None


class ValidationResult(BaseModel):
    """未配置业务校验器时使用 unverified，不能由工具自行指定校验状态。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["unverified", "valid", "limited", "invalid"] = "unverified"
    limitations: tuple[Label, ...] = ()


class Evidence(Observation):
    """已登记的观测，编号在一次 Agent 运行中唯一。"""

    id: str
    task_id: str
    tool_name: str
    call_id: str
    index: int
    collected_at: AwareDatetime
    status: Literal["unverified", "valid", "limited"]
    limitations: tuple[str, ...]

    def metadata(self) -> dict:
        """生成模型与会话可见的引用信息，不重复传送观测原文。"""
        return self.model_dump(mode="json", exclude={"data"})


class EvidenceBatch(BaseModel):
    """一次调用待登记的观测与校验结果，整批通过后才分配编号。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[tuple[Observation, ValidationResult], ...] = Field(min_length=1)


class EvidenceAdapter(Protocol):
    def extract(self, call: "Call", data: JsonValue) -> Sequence[Observation]:
        """从工具数据副本提取零条或多条观测，按希望引用的顺序返回。"""
        ...


class EvidenceValidator(Protocol):
    def validate(self, observation: Observation, task_context: dict) -> ValidationResult:
        """依据任务上下文判断观测的适用性，只返回状态和可公开的限制说明。"""
        ...
