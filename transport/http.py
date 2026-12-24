"""带请求时限的 JSON HTTP 传输。"""

import asyncio
import inspect

import httpx


async def apost_json(url, payload, timeout, *, headers=None, transport=None, trust_env=False):
    """限时发送 JSON 并校验响应。仅在调用方明确启用时读取环境代理和证书设置。"""
    async with asyncio.timeout(timeout):
        async with httpx.AsyncClient(
            transport=transport, follow_redirects=False, trust_env=trust_env
        ) as client:
            response = await client.post(url, json=payload, headers=headers, timeout=timeout)
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError("expected a JSON object")
            return body


def post_json(*args, **kwargs):
    """让同步代码也能发送 JSON 请求并直接拿到结果。"""
    return asyncio.run(apost_json(*args, **kwargs))


async def send_request(post, *args, **kwargs):
    """直接等待异步请求，把同步请求交给工作线程处理，避免阻塞其他网络请求。"""
    if inspect.iscoroutinefunction(post):
        return await post(*args, **kwargs)
    return await asyncio.to_thread(post, *args, **kwargs)
