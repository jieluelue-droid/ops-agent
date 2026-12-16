"""带请求时限的 JSON HTTP 传输。"""

import asyncio
import inspect

import httpx


async def apost_json(url, payload, timeout, *, headers=None, transport=None):
    async with asyncio.timeout(timeout):
        async with httpx.AsyncClient(
            transport=transport, follow_redirects=False, trust_env=False
        ) as client:
            response = await client.post(url, json=payload, headers=headers, timeout=timeout)
            response.raise_for_status()
            body = response.json()
            if not isinstance(body, dict):
                raise ValueError("expected a JSON object")
            return body


def post_json(*args, **kwargs):
    return asyncio.run(apost_json(*args, **kwargs))


async def send_request(post, *args, **kwargs):
    if inspect.iscoroutinefunction(post):
        return await post(*args, **kwargs)
    return await asyncio.to_thread(post, *args, **kwargs)
