"""从配置创建只读的 HTTP 工具。"""

import httpx
from pydantic import BaseModel, ConfigDict, Field, model_validator

from transport.http import send_request

from .base import AgentTool, ToolContext, ToolError


class ToolSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    description: str = Field(min_length=1)
    path: str = Field(pattern=r"^/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$")
    fields: dict[str, list[str] | None] | None = None
    parameters: dict | None = None
    read_only: bool
    execution_mode: str = Field(default="parallel", pattern="^(parallel|sequential)$")
    scope_bindings: dict[str, str] | None = None

    @model_validator(mode="after")
    def check_parameters(self):
        """旧配置使用 fields，新配置使用 parameters，两者只能选一个。"""
        if (self.fields is None) == (self.parameters is None):
            raise ValueError("expected either fields or parameters")
        return self

    def schema_for_model(self):
        """把旧版字段转换成模型熟悉的必填字符串和枚举，空白值由执行端拦截。"""
        if self.parameters is not None:
            return self.parameters
        properties = {}
        for key, choices in self.fields.items():
            properties[key] = {"type": "string"}
            if choices is not None:
                properties[key]["enum"] = choices
        return {"type": "object", "properties": properties, "required": list(properties),
                "additionalProperties": False}


def validate_origin(base_url):
    """只接受 HTTP 服务根地址，工具路径必须来自配置文件。"""
    url = httpx.URL(base_url)
    if (url.scheme not in ("http", "https") or not url.host
            or url.userinfo or url.query or url.fragment or url.path not in ("", "/")):
        raise ValueError("expected an HTTP origin for the tool service")
    return str(url).rstrip("/")


class HttpTool(AgentTool):
    source_kind = "http"

    def __init__(self, origin, spec: ToolSpec, post):
        """从配置读取服务地址、固定路径和范围映射，模型只能提供请求参数。"""
        self.name = spec.name
        self.description = spec.description
        self.parameters = spec.schema_for_model()
        self.read_only = spec.read_only
        self.execution_mode = spec.execution_mode
        self.scope_bindings = spec.scope_bindings
        self.legacy_fields = spec.fields is not None
        self.url = origin + spec.path
        self.post = post

    async def execute(self, arguments, *, context: ToolContext):
        """在剩余时间内请求工具服务，分别报告超时和服务错误。"""
        if self.legacy_fields and any(not value.strip() for value in arguments.values()):
            raise ToolError("invalid_arguments")
        try:
            return await send_request(self.post, self.url, arguments, context.timeout)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ToolError("tool_timeout") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ToolError("tool_service_error") from exc
