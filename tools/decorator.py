"""从 Python 函数生成模型可见的参数说明。"""

import inspect
import json
from typing import get_type_hints

from pydantic import ConfigDict, ValidationError, create_model

from .base import AgentTool, ToolError


def argument_model(function):
    """从参数类型、默认值和 Annotated 中的说明生成严格的参数模型。"""
    hints = get_type_hints(function, include_extras=True)
    fields = {}
    for key, param in inspect.signature(function).parameters.items():
        if param.kind not in (param.POSITIONAL_OR_KEYWORD, param.KEYWORD_ONLY) or key not in hints:
            raise ValueError(f"工具参数 {key} 需要类型注解，且必须可以按名称传入")
        if key.startswith("_"):
            raise ValueError(f"工具参数 {key} 不能以下划线开头")
        default = ... if param.default is inspect.Parameter.empty else param.default
        fields[key] = (hints[key], default)
    return create_model(
        f"{function.__name__}Arguments",
        __config__=ConfigDict(extra="forbid", strict=True, validate_default=True),
        **fields,
    )


class FunctionTool(AgentTool):
    def __init__(self, function, *, name, description, read_only, execution_mode, scope_bindings=None):
        """保存函数、范围映射和参数说明，函数文档字符串默认用作工具描述。"""
        if inspect.isgeneratorfunction(function) or inspect.isasyncgenfunction(function):
            raise ValueError("工具函数需要返回最终结果，发送进度请使用 ToolContext.update")
        self.name = name if name is not None else function.__name__
        self.description = description if description is not None else inspect.getdoc(function)
        self.read_only = read_only
        self.execution_mode = execution_mode
        self.scope_bindings = scope_bindings
        self.function = function
        self.model = argument_model(function)
        self.parameters = self.model.model_json_schema()
        self.parameters.pop("title", None)

    def execute(self, arguments):
        """补齐默认值并构造嵌套的 Python 对象，然后按参数名调用原函数。"""
        try:
            values = self.model.model_validate_json(json.dumps(arguments, allow_nan=False))
        except ValidationError as exc:
            raise ToolError("invalid_arguments") from exc
        return self.function(**dict(values))


def tool(function=None, *, name=None, description=None, read_only=True, execution_mode="parallel",
         scope_bindings=None):
    """把带类型注解的函数变成可注册工具，可指定任务范围字段对应的函数参数。"""
    def decorate(fn):
        """把装饰器的设置和范围映射一起交给 FunctionTool。"""
        return FunctionTool(fn, name=name, description=description, read_only=read_only,
                            execution_mode=execution_mode, scope_bindings=scope_bindings)

    return decorate if function is None else decorate(function)
