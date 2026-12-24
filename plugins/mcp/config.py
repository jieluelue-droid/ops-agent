"""校验宿主允许的 MCP 端点、工具名和只读授权。"""

import os
import re
from typing import Literal

import httpx
from mcp import StdioServerParameters
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


class ServerSettings(BaseModel):
    """一个 MCP 服务的连接方式和经宿主审核的只读工具。"""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    transport: Literal["streamable_http", "stdio"] = "streamable_http"
    url: str | None = None
    token_env: str | None = Field(default=None, pattern=r"^[a-zA-Z_][a-zA-Z0-9_]*$")
    read_only_tools: list[str] = Field(min_length=1)
    scope_bindings: dict[str, dict[str, str]] = Field(default_factory=dict)
    execution_mode: Literal["sequential", "parallel"] = "sequential"
    timeout_seconds: float = Field(default=10, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_server(self):
        """只接受固定的服务端点，拒绝 URL 内的凭据和未经授权的范围配置。"""
        if self.scope_bindings.keys() - set(self.read_only_tools):
            raise ValueError("范围绑定必须对应已授权工具")
        if self.transport == "stdio":
            if self.url is not None or self.token_env is not None:
                raise ValueError("本地进程参数须由宿主提供")
            return self
        url = httpx.URL(self.url or "")
        local = url.host in {"localhost", "127.0.0.1", "::1"}
        if (not url.host or url.userinfo or url.query or url.fragment
                or not (url.scheme == "https" or (url.scheme == "http" and local))):
            raise ValueError("请使用可信 HTTPS 服务地址或本机 HTTP 回环地址")
        self.headers()
        return self

    def headers(self) -> dict[str, str]:
        """只从环境变量读取 Bearer 令牌，不保存在配置或工具说明里。"""
        if not self.token_env:
            return {}
        token = os.getenv(self.token_env, "")
        if not re.fullmatch(r"[!-~]+", token):
            raise ValueError("MCP 令牌未设置或格式无效")
        return {"Authorization": f"Bearer {token}"}


def public_name(server: str, tool: str) -> str:
    """把远端工具名变成两种模型协议都接受的带服务前缀的名称。"""
    return f"mcp_{server}__{tool.replace('.', '_')}"


def parse_servers(servers, stdio: dict[str, StdioServerParameters]):
    """在启动时拒绝无效配置、未注册的进程和归一化后重名的工具。"""
    if not isinstance(servers, dict) or not servers:
        raise ValueError("tools.mcp 需要至少一个服务")
    result = {}
    names = set()
    for name, raw in servers.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", name):
            raise ValueError("tools.mcp 服务名无效")
        try:
            settings = ServerSettings.model_validate(raw)
        except (ValidationError, httpx.InvalidURL):
            raise ValueError(f"tools.mcp 服务 {name} 配置无效，请检查地址、令牌、超时和授权清单") from None
        if settings.transport == "stdio" and not isinstance(stdio.get(name), StdioServerParameters):
            raise ValueError(f"tools.mcp 服务 {name} 需要宿主登记 stdio 进程")
        for remote in settings.read_only_tools:
            key = public_name(name, remote)
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", remote) or len(key) > 64 or key in names:
                raise ValueError(f"tools.mcp 服务 {name} 工具名无效、过长或重名")
            names.add(key)
        result[name] = settings
    return result
