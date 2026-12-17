"""所有已注册工具共用一套参数校验、执行和错误处理规则。"""

import asyncio
import inspect
import json
import re
from copy import deepcopy
from dataclasses import dataclass
from functools import partial

from jsonschema import Draft202012Validator
from pydantic_core import to_jsonable_python

from desk.transport.http import apost_json

from .base import AgentTool, ToolContext, ToolError, error
from .http import HttpTool, ToolSpec as ToolSpec, validate_origin
from .schema import compile_parameters


@dataclass(frozen=True)
class RegisteredTool:
    tool: AgentTool
    validator: Draft202012Validator
    accepts_context: bool


class ToolRegistry:
    def __init__(self, base_url=None, specs=(), *, post=apost_json):
        """创建空注册表，或按旧版调用方式一次性加载多个 HTTP 工具。"""
        self._entries: dict[str, RegisteredTool] = {}
        self._names = {"ask_user"}
        if base_url is None:
            if specs:
                raise ValueError("HTTP 工具需要设置 AGENT_P0_TOOL_URL")
            return
        origin = validate_origin(base_url)
        for spec in specs:
            self.register(HttpTool(origin, spec, post))

    def register(self, tool: AgentTool):
        """启动时注册工具，拒绝重名和保留名。标记为可写的工具不会暴露给模型。"""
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
        self._entries[name] = RegisteredTool(tool, validator, accepts_context)
        self._names.add(name)

    def definitions(self):
        """只返回模型选择工具需要的说明和参数，不暴露函数、服务地址或执行上下文。"""
        return [
            {"name": name, "description": entry.tool.description,
             "parameters": deepcopy(entry.validator.schema)}
            for name, entry in self._entries.items()
        ]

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
