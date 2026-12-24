"""显式注册可信工厂。配置只能引用注册名，不能导入模块或执行脚本。"""

import inspect
import re
from collections.abc import Callable, Iterable
from copy import deepcopy
from typing import Protocol

from tools import AgentTool, SessionToolProvider


class ToolProvider(Protocol):
    def __call__(self, **options) -> Iterable[AgentTool] | SessionToolProvider:
        """提供静态工具集合或按执行建立连接的工具提供方。"""
        ...


class PluginRegistry:
    def __init__(self):
        """每个应用使用独立的插件表，不向进程全局注册。"""
        self._factories: dict[str, Callable] = {}

    def register(self, key: str, factory: Callable):
        """以 类型.名称 注册工厂，拒绝重名、非法名称和非工厂对象。"""
        if not re.fullmatch(r"(loop|context|model|tools|skills|evidence)\.[A-Za-z_][\w-]*", key):
            raise ValueError(f"无效插件名 {key}")
        if key in self._factories:
            raise ValueError(f"重复注册插件 {key}")
        if not callable(factory) or inspect.iscoroutinefunction(factory) or inspect.isasyncgenfunction(factory):
            raise ValueError(f"插件工厂必须是同步可调用对象 {key}")
        self._factories[key] = factory

    def include(self, other: "PluginRegistry"):
        """合并调用方显式授权的插件，保留原注册表和内置插件。"""
        for key, factory in other._factories.items():
            self.register(key, factory)

    def bind(self, kind: str, name: str, options: dict):
        """检查所选类型和配置参数，为后续每次创建插件复制独立配置。"""
        key = f"{kind}.{name}"
        if key not in self._factories:
            raise ValueError(f"未注册插件 {key}")
        factory = self._factories[key]
        try:
            inspect.signature(factory).bind(**options)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"插件参数无效 {key}，请检查配置") from exc

        def build():
            """创建插件并检查所需入口，避免错误实现被静默忽略。"""
            plugin = factory(**deepcopy(options))
            methods = {"loop": ("next_step",), "context": ("prepare",), "skills": ("instructions",),
                       "evidence": ("process",), "model": ("adecide", "decide")}
            if kind == "tools":
                if not isinstance(plugin, (Iterable, SessionToolProvider)) or isinstance(plugin, (str, bytes, dict)):
                    raise ValueError(f"插件 {key} 需要提供工具集合或 open_tools 接口")
            elif not any(callable(getattr(plugin, method, None)) for method in methods[kind]):
                raise ValueError(f"插件 {key} 缺少所需接口")
            if kind == "context" and not isinstance(getattr(plugin, "structured", None), bool):
                raise ValueError(f"插件 {key} 需要声明 structured 布尔值")
            return plugin

        return build
