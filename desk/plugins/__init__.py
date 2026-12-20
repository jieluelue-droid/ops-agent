"""允许宿主显式注册业务插件，按配置选择运行策略。"""

from desk.agent.contracts import (
    ContextPlugin, EvidencePlugin, LoopPlugin, ModelPlugin, RuntimePlugins, SkillPlugin,
)
from desk.agent.types import ModelRequest, Turn

from .profile import DEFAULT_PROFILE, load_profile
from .registry import PluginRegistry, ToolProvider

__all__ = [
    "ContextPlugin", "EvidencePlugin", "LoopPlugin", "ModelPlugin", "RuntimePlugins",
    "SkillPlugin", "ModelRequest", "Turn", "DEFAULT_PROFILE", "load_profile",
    "PluginRegistry", "ToolProvider",
]
