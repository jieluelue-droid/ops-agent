"""所有已注册工具共用一套参数校验、执行和错误处理规则。"""

import asyncio
import inspect
import json
import re
from collections.abc import Iterable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from copy import deepcopy
from dataclasses import dataclass
from functools import partial
from typing import Protocol, runtime_checkable

from jsonschema import Draft202012Validator
from pydantic_core import to_jsonable_python

from transport.http import apost_json

from .base import AgentTool, ToolContext, ToolError, error
from .http import HttpTool, ToolSpec, validate_origin
from .schema import compile_parameters

__all__ = ["SessionToolProvider", "ToolRegistry", "ToolSpec"]


@runtime_checkable
class SessionToolProvider(Protocol):
    """带连接的工具提供方。宿主在同一个异步任务中打开和关闭它。"""

    def open_tools(self) -> AbstractAsyncContextManager[Iterable[AgentTool]]:
        """连接服务并返回本次执行可用的工具，退出上下文时释放连接。"""
        ...


@dataclass(frozen=True)
class RegisteredTool:
    tool: AgentTool
    validator: Draft202012Validator
    accepts_context: bool
    bindings: dict[str, str]


class ToolRegistry:
    def __init__(self, base_url=None, specs=(), *, post=apost_json):
        """保留 Agent 内部工具名称，并按需批量加载 HTTP 工具。"""
        self._entries: dict[str, RegisteredTool] = {}
        self._names = {"ask_user", "set_task_context"}
        self._providers: list[SessionToolProvider] = []
        if base_url is None:
            if specs:
                raise ValueError("HTTP 工具需要设置 AGENT_P0_TOOL_URL")
            return
        origin = validate_origin(base_url)
        for spec in specs:
            self.register(HttpTool(origin, spec, post))

    @property
    def has_providers(self) -> bool:
        """告知宿主本轮是否需要打开动态工具连接。"""
        return bool(self._providers)

    def add_provider(self, provider: SessionToolProvider):
        """登记连接工厂，应用装配期间不打开外部连接。"""
        self._providers.append(provider)

    async def bind_providers(self, stack: AsyncExitStack) -> "ToolRegistry":
        """把动态工具注册到独立副本。全部校验通过后才交给当前任务。"""
        if not self._providers:
            return self
        bound = ToolRegistry()
        bound._entries = self._entries.copy()
        bound._names = self._names.copy()
        for provider in self._providers:
            items = await stack.enter_async_context(provider.open_tools())
            bound.register_all(items)
        return bound

    def register_all(self, items: Iterable[AgentTool]):
        """按提供方给出的顺序检查工具实例，静态和动态工具使用相同规则。"""
        for item in items:
            if not isinstance(item, AgentTool):
                raise ValueError("工具提供方必须返回 AgentTool 实例")  # noqa: TRY004  保留插件配置错误类型。
            self.register(item)

    def register(self, tool: AgentTool):
        """注册只读工具时校验范围映射，防止配置错误导致限制失效。"""
        name = tool.name
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
            raise ValueError("invalid tool name")
        if name in self._names:
            raise ValueError(f"duplicate or reserved tool name: {name}")
        if tool.read_only is not True:
            self._names.add(name)
            return
        if not isinstance(tool.description, str) or not tool.description.strip():
            raise ValueError(f"missing tool description: {name}")
        if tool.execution_mode not in ("parallel", "sequential"):
            raise ValueError(f"invalid tool execution mode: {name}")
        signature = inspect.signature(tool.execute)
        accepts_context = "context" in signature.parameters
        signature.bind({}, **({"context": None} if accepts_context else {}))
        validator = compile_parameters(tool.parameters)
        bindings = getattr(tool, "scope_bindings", None)
        if bindings is None:
            bindings = {}
        properties = validator.schema.get("properties", {})
        if not isinstance(bindings, dict) or any(
            not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,63}", key)
            or not isinstance(arg, str) or arg not in properties
            or not isinstance(properties[arg], dict) or properties[arg].get("type") != "string"
            for key, arg in bindings.items()
        ):
            raise ValueError(f"invalid scope_bindings: {name}")
        self._entries[name] = RegisteredTool(tool, validator, accepts_context, bindings.copy())
        self._names.add(name)

    def scope_bindings(self):
        """按工具名返回任务字段和参数的映射副本，供 Agent 执行前检查。"""
        return {name: entry.bindings.copy() for name, entry in self._entries.items() if entry.bindings}

    def definitions(self):
        """在受限工具说明中标注范围要求，保留两种模型协议通用的函数格式。"""
        definitions = []
        for name, entry in self._entries.items():
            description = entry.tool.description
            if entry.bindings:
                description += "。调用前须确认任务范围（字段对应参数）" + json.dumps(entry.bindings)
            definitions.append({"name": name, "description": description,
                                "parameters": deepcopy(entry.validator.schema)})
        return definitions

    def kind(self, name):
        """给执行记录提供来源类别，不泄漏工具对象和连接配置。"""
        entry = self._entries.get(name)
        if not entry:
            return "unknown"
        return getattr(entry.tool, "source_kind", "python")

    def requires_sequential(self, name):
        """查询工具是否要求整批串行执行，未知工具留给执行阶段拒绝。"""
        entry = self._entries.get(name)
        return entry is not None and entry.tool.execution_mode == "sequential"

    def execute(self, name, arguments, timeout):
        """供同步代码调用工具并等待结果。异步代码直接使用 await aexecute(...)。"""
        return asyncio.run(self.aexecute(name, arguments, timeout))

    async def aexecute_call(self, call, timeout, on_update):
        """由 Agent Loop 调用，把模型的调用编号和进度通知交给工具。"""
        return await self.aexecute(call.name, call.arguments, timeout,
                                   call_id=call.id, on_update=on_update)

    async def aexecute(self, name, arguments, timeout, *, call_id=None, on_update=None):
        """按注册时的规则校验参数，在时限内执行工具，并返回统一的成功或失败结果。"""
        entry = self._entries.get(name)
        if entry is None:
            return error("tool_unavailable")
        try:
            if not isinstance(arguments, dict) or not entry.validator.is_valid(arguments):
                return error("invalid_arguments")
            json.dumps(arguments, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            return error("invalid_arguments")

        if timeout <= 0:
            return error("tool_timeout")
        context = ToolContext(call_id, timeout, on_update)
        try:
            async with asyncio.timeout(timeout):
                data = await self._invoke(entry, arguments, context)
        except TimeoutError:
            return error("tool_timeout")
        except ToolError as exc:
            return error(str(exc))
        except Exception:
            return error("tool_error")
        try:
            output = to_jsonable_python(data)
            json.dumps(output, allow_nan=False)
            return {"status": "ok", "data": output}
        except (ValueError, TypeError, RecursionError):
            return error("tool_protocol")

    async def _invoke(self, entry, arguments, context):
        """同步工具放入工作线程，异步工具直接等待。只有声明了 context 的工具才会收到它。"""
        execute = entry.tool.execute
        if entry.accepts_context:
            execute = partial(execute, context=context)
        if inspect.iscoroutinefunction(execute):
            return await execute(arguments)
        result = await asyncio.to_thread(execute, arguments)
        return await result if inspect.isawaitable(result) else result
