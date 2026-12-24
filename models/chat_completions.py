"""Chat Completions 的请求与响应转换。"""

from agent.types import Call as Call
from agent.types import ModelError as ModelError
from agent.types import Reply, ToolCalls

from .base import ModelClient, parse_function
from .config import ModelSettings as ModelSettings
from .config import load_chat_model as load_chat_model
from .streaming import chat_chunks


def parse_call(call):
    """提取 Chat Completions 嵌套在 function 里的工具名称和参数。"""
    if call["type"] != "function":
        raise ValueError("invalid tool call")
    fn = call["function"]
    return parse_function(call["id"], fn["name"], fn["arguments"])


class ChatModel(ModelClient):
    chunks = staticmethod(chat_chunks)
    include_usage = True

    def build_payload(self, messages, tools):
        """用 messages 和嵌套的 function 字段构造 Chat Completions 请求。"""
        payload = {"model": self.model, "messages": messages}
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
        if tools:
            payload["tools"] = [{"type": "function", "function": item} for item in tools]
        return payload

    def parse_response(self, body):
        """检查第一条候选回复，避免执行被截断的工具调用。"""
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
