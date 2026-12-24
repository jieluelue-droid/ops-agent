"""两种 OpenAI 兼容协议共用的连接、超时和错误处理。"""

import asyncio
import json
from abc import ABC, abstractmethod

import httpx

from agent.types import Call, ModelError
from transport.http import apost_json, send_request

from .streaming import usage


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
        trust_env=False,
        post=apost_json,
    ):
        """保存模型连接和生成参数，按模型决定是否使用环境代理和证书设置。"""
        self.url = url
        self.model = model
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.temperature = temperature
        self.parallel_tool_calls = parallel_tool_calls
        self.max_tokens = max_tokens
        self.request_timeout_seconds = request_timeout_seconds
        self.trust_env = trust_env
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

    def _request(self, messages, tools, timeout):
        """普通和流式请求使用相同的参数、工具选择和超时。"""
        payload = self.build_payload(messages, tools)
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.request_timeout_seconds is not None:
            timeout = min(timeout, self.request_timeout_seconds)
        if tools:
            payload.update(tool_choice="auto", parallel_tool_calls=self.parallel_tool_calls)
        return payload, timeout

    async def adecide(self, messages, tools, timeout):
        """保持直接调用时返回标准决策对象的接口。"""
        result, _ = await self.complete(messages, tools, timeout)
        return result

    async def complete(self, messages, tools, timeout):
        """内置传输按模型配置联网，自定义传输沿用原参数，决策和用量一起返回。"""
        payload, timeout = self._request(messages, tools, timeout)
        try:
            if self.post is apost_json:
                body = await apost_json(self.url, payload, timeout, headers=self.headers, trust_env=self.trust_env)
            else:
                body = await send_request(self.post, self.url, payload, timeout, headers=self.headers)
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ModelError("model_timeout") from exc
        except httpx.HTTPError as exc:
            raise ModelError("model_unavailable") from exc
        except ValueError as exc:
            raise ModelError("model_protocol") from exc
        try:
            return self.parse_response(body), usage(body)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
            raise ModelError("model_protocol") from exc

    async def astream(self, messages, tools, timeout):
        """按普通请求的网络设置读取流式回复，自定义 JSON 传输仍可一次性返回决策。"""
        if self.post is not apost_json:
            result, counts = await self.complete(messages, tools, timeout)
            if counts:
                yield counts
            yield result
            return
        payload, timeout = self._request(messages, tools, timeout)
        payload["stream"] = True
        if self.include_usage:
            payload["stream_options"] = {"include_usage": True}
        try:
            async with (
                asyncio.timeout(timeout),
                httpx.AsyncClient(follow_redirects=False, trust_env=self.trust_env) as client,
                client.stream("POST", self.url, headers=self.headers, json=payload, timeout=timeout) as response,
            ):
                response.raise_for_status()
                if "text/event-stream" not in response.headers.get("content-type", "").lower():
                    await response.aread()
                    body = response.json()
                    if item := usage(body):
                        yield item
                    yield self.parse_response(body)
                    return
                async for chunk in self.chunks(response):
                    yield self.parse_response(chunk) if isinstance(chunk, dict) else chunk
        except (TimeoutError, httpx.TimeoutException) as exc:
            raise ModelError("model_timeout") from exc
        except httpx.HTTPError as exc:
            raise ModelError("model_unavailable") from exc
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
            raise ModelError("model_protocol") from exc
