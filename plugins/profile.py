"""按 TOML 选择插件，应用共享无状态模型和工具，每个任务单独构建策略。"""

import tomllib
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from agent.contracts import RuntimePlugins
from tools import SessionToolProvider, ToolRegistry

from .builtin import builtin_registry
from .registry import PluginRegistry

DEFAULT_PROFILE = Path(__file__).resolve().parents[1] / "config" / "agent.toml"


class AgentSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    model: str = "configured"
    loop: str = "react"
    context: str = "structured"
    tools: list[str] = Field(default_factory=lambda: ["http", "python"])
    skills: list[str] = Field(default_factory=list)
    evidence: str | None = None
    max_steps: int = Field(default=8, gt=0)
    max_seconds: float = Field(default=20, gt=0, allow_inf_nan=False)
    max_tool_calls: int | None = Field(default=None, gt=0)


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent: AgentSettings
    plugins: dict[str, dict] = Field(default_factory=dict)


def load_profile(path: str | Path = DEFAULT_PROFILE, *, registry: PluginRegistry | None = None,
                 local_tools=(), mcp_stdio=None):
    """加载插件配置和宿主授权，返回可直接构建 Agent 的参数，暂不建立外部连接。"""
    path = Path(path).resolve()
    with path.open("rb") as file:
        profile = Profile.model_validate(tomllib.load(file))
    return assemble_profile(profile, path.parent, registry=registry, local_tools=local_tools, mcp_stdio=mcp_stdio)


def assemble_profile(profile: Profile, directory: Path, *, registry=None, local_tools=(), mcp_stdio=None,
                     selected_model=None):
    """用已校验的插件清单构建执行参数。平台选好模型后，空间配置只负责扩展。"""
    settings = profile.agent
    available = builtin_registry(directory, local_tools, mcp_stdio=mcp_stdio)
    if registry is not None:
        available.include(registry)
    selected = set()

    def bind(kind, name):
        """按完整插件名绑定参数，禁止同一插件在列表里重复启用。"""
        key = f"{kind}.{name}"
        if key in selected:
            raise ValueError(f"重复启用插件 {key}")
        selected.add(key)
        return available.bind(kind, name, profile.plugins.get(key, {}))

    model_factory = bind("model", settings.model) if selected_model is None else None
    providers = [bind("tools", name) for name in settings.tools]
    plugins = RuntimePlugins(
        loop=bind("loop", settings.loop),
        context=bind("context", settings.context),
        skills=tuple(bind("skills", name) for name in settings.skills),
        evidence=bind("evidence", settings.evidence) if settings.evidence is not None else None,
    )
    unused = profile.plugins.keys() - selected
    if unused:
        raise ValueError(f"配置了未启用的插件 {sorted(unused)}")
    tools = ToolRegistry()
    for provider in providers:
        supplied = provider()
        if isinstance(supplied, SessionToolProvider):
            tools.add_provider(supplied)
        else:
            tools.register_all(supplied)
    model = model_factory() if model_factory is not None else selected_model
    return {
        "model": model, "tools": tools, "plugins": plugins,
        "max_steps": settings.max_steps, "max_seconds": settings.max_seconds,
        "max_tool_calls": settings.max_tool_calls, "parallel_tools": getattr(model, "parallel_tool_calls", False),
    }
