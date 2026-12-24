"""允许宿主显式注册业务插件，按配置选择运行策略。"""

from agent.contracts import (
    ContextPlugin,
    EvidencePlugin,
    LoopPlugin,
    ModelPlugin,
    RuntimePlugins,
    SkillPlugin,
    ToolSkillPlugin,
)
from agent.types import ModelRequest, Turn
from tools import SessionToolProvider

from .profile import DEFAULT_PROFILE, load_profile
from .registry import PluginRegistry, ToolProvider

__all__ = [
    "DEFAULT_PROFILE",
    "ContextPlugin",
    "EvidencePlugin",
    "LoopPlugin",
    "ModelPlugin",
    "ModelRequest",
    "PluginRegistry",
    "RuntimePlugins",
    "SessionToolProvider",
    "SkillPlugin",
    "ToolProvider",
    "ToolSkillPlugin",
    "Turn",
    "load_profile",
]
