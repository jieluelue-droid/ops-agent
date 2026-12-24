"""解析两种上游 SSE 协议。只有完整结束的输出才能成为工具调用。"""

import json

from agent.types import Usage


def usage(body):
    """取供应商实际报告的用量，未提供的数据保持缺失。"""
    counts = body.get("usage") or {}
    values = []
    for first, second in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
        number = counts.get(first, counts.get(second))
        values.append(number if type(number) is int and 0 <= number < 2**63 else None)
    if any(number is not None for number in values):
        return Usage(*values)
    return None


async def frames(response):
    """跨网络分块拼接完整 SSE 帧，兼容注释心跳和多行数据。"""
    data = []
    size = 0
    async for line in response.aiter_lines():
        size += len(line)
        if size > 16 * 1024 * 1024:
            raise ValueError("response too large")
        if line.startswith("data:"):
            data.append(line[5:].removeprefix(" "))
        elif not line and data:
            value = "\n".join(data)
            data.clear()
            if value == "[DONE]":
                yield None
                return
            yield json.loads(value)
    if data:
        raise ValueError("truncated frame")


async def chat_chunks(response):
    """按 index 合并参数碎片，保留并行函数的原始顺序。"""
    texts, calls = [], {}
    finish = None
    async for frame in frames(response):
        if frame is None:
            if finish not in ("stop", "tool_calls") or (finish == "tool_calls") != bool(calls):
                raise ValueError("unfinished chat")
            if sorted(calls) != list(range(len(calls))):
                raise ValueError("missing call")
            message = {"content": "".join(texts) or None, "tool_calls": [calls[i] for i in sorted(calls)]}
            yield {"choices": [{"message": message, "finish_reason": finish}]}
            return
        if frame.get("error"):
            raise ValueError("model error")
        if item := usage(frame):
            yield item
        for choice in frame.get("choices", []):
            if choice.get("index", 0) != 0:
                continue
            if finish is not None:
                raise ValueError("extra output")
            delta = choice.get("delta") or {}
            if content := delta.get("content"):
                if not isinstance(content, str):
                    raise ValueError("invalid delta")
                texts.append(content)
                yield content
            for part in delta.get("tool_calls", []):
                index = part["index"]
                if type(index) is not int or not 0 <= index < 16 or part.get("type", "function") != "function":
                    raise ValueError("invalid call")
                call = calls.setdefault(index, {"id": "", "type": "function",
                                                "function": {"name": "", "arguments": ""}})
                call["id"] += part.get("id") or ""
                for key in ("name", "arguments"):
                    call["function"][key] += part.get("function", {}).get(key) or ""
            finish = choice.get("finish_reason")
    raise ValueError("missing done")


async def response_chunks(response):
    """只转发可见文字，函数和加密推理项从 completed 中一次性取出。"""
    async for frame in frames(response):
        if frame is None:
            break
        kind = frame["type"]
        if kind in ("response.output_text.delta", "response.refusal.delta"):
            if not isinstance(frame["delta"], str):
                raise ValueError("invalid delta")
            yield frame["delta"]
        elif kind == "response.completed":
            body = frame["response"]
            if item := usage(body):
                yield item
            yield body
            return
        elif kind in ("error", "response.failed", "response.incomplete", "response.cancelled"):
            raise ValueError("incomplete response")
    raise ValueError("missing completed")
