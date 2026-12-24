"""从 TOML 加载模型，并选择与服务端匹配的通信协议。"""

import os
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field

from transport.http import apost_json

from .base import ModelClient


class ModelSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    api: Literal["openai-completions", "openai-responses"] | None = None
    url: AnyHttpUrl
    name: str = Field(min_length=1)
    parallel_tool_calls: bool = False
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, gt=0)
    request_timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    trust_env: bool = False


def load_chat_model(path: Path, *, post=apost_json) -> ModelClient:
    """按 TOML 中的模型协议和网络设置创建客户端，按需从环境变量获取 API Key。"""
    with path.open("rb") as file:
        settings = ModelSettings.model_validate(tomllib.load(file).get("model"))
    token = None
    if settings.api_key_env:
        token = os.getenv(settings.api_key_env)
        if not token:
            raise ValueError(f"模型 API Key 环境变量 {settings.api_key_env} 未设置")
    from .chat_completions import ChatModel
    from .responses import ResponsesModel

    api = settings.api
    if api is None and (settings.url.path or "").rstrip("/").endswith("/responses"):
        api = "openai-responses"
    client = ResponsesModel if api == "openai-responses" else ChatModel
    return client(
        str(settings.url),
        settings.name,
        token,
        temperature=settings.temperature,
        parallel_tool_calls=settings.parallel_tool_calls,
        max_tokens=settings.max_tokens,
        request_timeout_seconds=settings.request_timeout_seconds,
        trust_env=settings.trust_env,
        post=post,
    )
