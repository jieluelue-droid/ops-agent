"""平台持有模型客户端和凭据。API 只接受注册过的编号，只返回可见名称。"""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from models.config import load_chat_model

from .schemas import Role, Workspace

DEFAULT_MENU = Path(__file__).resolve().parents[1] / "config" / "models.toml"
Code = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
ALL_ROLES = frozenset({"member", "admin", "owner"})


class ModelInfo(BaseModel):
    """用户可见的模型选项。"""

    id: Code
    name: str = Field(min_length=1, max_length=128)
    is_default: bool


@dataclass(frozen=True)
class ModelChoice:
    """平台登记一个现成的模型客户端，可限定有权使用的空间、角色。"""

    id: str
    name: str
    client: object = field(repr=False)
    tenant_ids: frozenset[UUID] | None = None
    roles: frozenset[Role] = ALL_ROLES

    def permits(self, space: Workspace) -> bool:
        """每次使用时按实际空间与最新角色判断。"""
        return space.role in self.roles and (self.tenant_ids is None or space.id in self.tenant_ids)

    def info(self) -> ModelInfo:
        """将平台客户端投影为不带连接信息的公开条目。"""
        return ModelInfo(id=self.id, name=self.name, is_default=self.id == "default")


class _Entry(BaseModel):
    """每项对应一份平台管理的模型配置，路径相对清单目录。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True, str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=128)
    path: str = Field(min_length=1)
    roles: frozenset[Role] = Field(default=ALL_ROLES, min_length=1)
    tenant_ids: frozenset[UUID] | None = Field(default=None, min_length=1)


class _Menu(BaseModel):
    """模型清单没有额外的运行时参数入口。"""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    models: dict[Code, _Entry]


def load_choices(path: str | Path) -> list[ModelChoice]:
    """启动时读取平台清单，模型配置沿用现有两种 OpenAI 协议和凭据读取方式。"""
    path = Path(path).resolve()
    with path.open("rb") as source:
        entries = _Menu.model_validate(tomllib.load(source)).models
    return [
        ModelChoice(
            code, entry.name, load_chat_model(path.parent / entry.path), entry.tenant_ids, entry.roles
        )
        for code, entry in entries.items()
    ]


class ModelMenu:
    """默认模型始终由宿主提供，显式选择无效时禁止静默替换。"""

    def __init__(self, default, choices):
        """保留 default 编号并拒绝重名，避免菜单覆盖已有凭据。"""
        name = getattr(default, "model", None)
        self.items = {
            "default": ModelChoice(
                "default", name if isinstance(name, str) and 0 < len(name) <= 128 else "默认模型", default
            )
        }
        for choice in choices:
            if (
                choice.id in self.items
                or not choice.roles
                or not choice.roles <= ALL_ROLES
                or choice.tenant_ids == frozenset()
            ):
                raise ValueError("模型编号重复或授权范围无效")
            choice.info()
            self.items[choice.id] = choice

    def available(self, space: Workspace) -> list[ModelInfo]:
        """按空间实际可访问的模型生成菜单。"""
        return [entry.info() for entry in self.items.values() if entry.permits(space)]

    def select(self, space: Workspace, key: str) -> ModelChoice:
        """新建会话、任务恢复和运行中使用同一套授权规则。"""
        entry = self.items.get(key)
        if not entry or not entry.permits(space):
            raise HTTPException(403, "此空间或角色不能使用所选模型")
        return entry
