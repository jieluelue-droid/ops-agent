"""两种 OpenAI 兼容协议共用的连接、超时和错误处理。"""

import asyncio
import json
from abc import ABC, abstractmethod

import httpx

from desk.agent.types import Call, ModelError
from desk.transport.http import apost_json, send_request


def parse_function(call_id, name, arguments):
    """把两种协议中的函数名、关联编号和 JSON 参数转换成同一种工具调用。"""
    if not all(isinstance(value, str) and value.strip() for value in (call_id, name, arguments)):
        raise ValueError("invalid tool call")
    args = json.loads(arguments)
    if not isinstance(args, dict):
        raise ValueError("expected tool arguments object")
    return Call(call_id, name, args)


class ModelClient(ABC):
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
        """保存模型地址、鉴权信息、生成参数和超时设置，供后续每次请求使用。"""
        self.url = url
        self.model = model
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.temperature = temperature
        self.parallel_tool_calls = parallel_tool_calls
        self.max_tokens = max_tokens
        self.request_timeout_seconds = request_timeout_seconds
        self.post = post

    def decide(self, messages, tools, timeout):
        """供同步代码调用模型并等待结果。异步代码直接使用 await adecide(...)。"""
        return asyncio.run(self.adecide(messages, tools, timeout))

    @abstractmethod
    def build_payload(self, messages, tools):
        """将消息和工具定义转换为当前协议的请求体。"""

    @abstractmethod
    def parse_response(self, body):
        """把模型响应转换为回答或工具调用。"""

    async def adecide(self, messages, tools, timeout):
        """在剩余时间内请求模型，统一处理网络错误和不完整的响应。"""
        payload = self.build_payload(messages, tools)
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.request_timeout_seconds is not None:
            timeout = min(timeout, self.request_timeout_seconds)
        if tools:
            payload.update(tool_choice="auto", parallel_tool_calls=self.parallel_tool_calls)
        try:
            body = await send_request(self.post, self.url, payload, timeout, headers=self.headers)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ModelError("model_timeout") from exc
        except httpx.HTTPError as exc:
            raise ModelError("model_unavailable") from exc
        except ValueError as exc:
            raise ModelError("model_protocol") from exc
        try:
            return self.parse_response(body)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
            raise ModelError("model_protocol") from exc
