import asyncio
import json
import os
import tomllib
from pathlib import Path

import httpx
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field

from desk.agent.types import Call, ModelError, Reply, ToolCalls
from desk.transport.http import apost_json, send_request


def parse_call(call):
    fn = call["function"]
    args = json.loads(fn["arguments"])
    if (call["type"] != "function" or not isinstance(args, dict)
            or not isinstance(call["id"], str) or not call["id"]
            or not isinstance(fn["name"], str) or not fn["name"]):
        raise ValueError("invalid tool call")
    return Call(call["id"], fn["name"], args)


class ModelSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: AnyHttpUrl
    name: str = Field(min_length=1)
    parallel_tool_calls: bool = False
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, gt=0)
    request_timeout_seconds: float | None = Field(default=None, gt=0, allow_inf_nan=False)


def load_chat_model(path: Path, *, post=apost_json) -> "ChatModel":
    with path.open("rb") as file:
        settings = ModelSettings.model_validate(tomllib.load(file).get("model"))
    token = None
    if settings.api_key_env:
        token = os.getenv(settings.api_key_env)
        if not token:
            raise ValueError(f"模型 API Key 环境变量 {settings.api_key_env} 未设置")
    return ChatModel(
        str(settings.url),
        settings.name,
        token,
        temperature=settings.temperature,
        parallel_tool_calls=settings.parallel_tool_calls,
        max_tokens=settings.max_tokens,
        request_timeout_seconds=settings.request_timeout_seconds,
        post=post,
    )


class ChatModel:
    def __init__(
        self,
        url,
        model,
        token=None,
        *,
        temperature=None,
        parallel_tool_calls=False,
        max_tokens=None,
        request_timeout_seconds=None,
        post=apost_json,
    ):
        self.url = url
        self.model = model
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.temperature = temperature
        self.parallel_tool_calls = parallel_tool_calls
        self.max_tokens = max_tokens
        self.request_timeout_seconds = request_timeout_seconds
        self.post = post

    def decide(self, messages, tools, timeout):
        return asyncio.run(self.adecide(messages, tools, timeout))

    async def adecide(self, messages, tools, timeout):
        payload = {"model": self.model, "messages": messages}
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
        if self.request_timeout_seconds is not None:
            timeout = min(timeout, self.request_timeout_seconds)
        if tools:
            payload.update(
                tools=[{"type": "function", "function": item} for item in tools],
                tool_choice="auto",
                parallel_tool_calls=self.parallel_tool_calls,
            )
        try:
            body = await send_request(self.post, self.url, payload, timeout, headers=self.headers)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ModelError("model_timeout") from exc
        except httpx.HTTPError as exc:
            raise ModelError("model_unavailable") from exc
        except ValueError as exc:
            raise ModelError("model_protocol") from exc
        try:
            choice = body["choices"][0]
            if choice.get("finish_reason") in ("length", "content_filter"):
                raise ValueError("incomplete response")
            message = choice["message"]
            calls = message.get("tool_calls") or []
            if calls:
                if not isinstance(calls, list) or len(calls) > 16:
                    raise ValueError("invalid tool call batch")
                batch = ToolCalls(tuple(parse_call(call) for call in calls), message.get("content"))
                return batch.calls[0] if len(calls) == 1 and not batch.content else batch
            text = message["content"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("empty reply")
            return Reply(text.strip())
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
            raise ModelError("model_protocol") from exc
