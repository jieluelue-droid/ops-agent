"""无状态 Responses API 适配器，历史和工具结果由当前任务保存。"""

from agent.types import Reply, ToolCalls

from .base import ModelClient, parse_function
from .streaming import response_chunks


def input_items(messages):
    """按原顺序回放模型输出，并用 call_id 将每个工具结果配回对应的请求。"""
    items = []
    for message in messages:
        if message.get("provider_items"):
            items.extend(message["provider_items"])
        elif message["role"] == "tool":
            items.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                          "output": message["content"]})
        else:
            if message.get("content") is not None:
                items.append({"role": message["role"], "content": message["content"]})
            for call in message.get("tool_calls", []):
                items.append({"type": "function_call", "call_id": call["id"],
                              "name": call["function"]["name"],
                              "arguments": call["function"]["arguments"]})
    return items


class ResponsesModel(ModelClient):
    chunks = staticmethod(response_chunks)
    include_usage = False

    def build_payload(self, messages, tools):
        """用 input 和平铺的函数定义构造请求，保留工具参数的可选性。"""
        payload = {"model": self.model, "input": input_items(messages), "store": False,
                   "include": ["reasoning.encrypted_content"]}
        if self.max_tokens is not None:
            payload["max_output_tokens"] = self.max_tokens
        if tools:
            payload["tools"] = [{"type": "function", "strict": False, **tool} for tool in tools]
        return payload

    def parse_response(self, body):
        """检查完整响应，收集文字和调用。任意一个调用不完整时拒绝整批执行。"""
        output = body["output"]
        if (body.get("status", "completed") != "completed" or body.get("error")
                or not isinstance(output, list)):
            raise ValueError("incomplete response")
        texts, calls = [], []
        for item in output:
            if item.get("status", "completed") != "completed":
                raise ValueError("incomplete output item")
            if item["type"] == "reasoning":
                continue
            if item["type"] == "function_call":
                if len(calls) >= 16:
                    raise ValueError("too many tool calls")
                calls.append(parse_function(item["call_id"], item["name"], item["arguments"]))
            elif item["type"] == "message" and item.get("role", "assistant") == "assistant":
                for part in item["content"]:
                    if part["type"] == "output_text":
                        texts.append(part["text"])
                    elif part["type"] == "refusal":
                        texts.append(part["refusal"])
                    else:
                        raise ValueError("unexpected message content")
            else:
                raise ValueError("unexpected output item")
        text = "".join(texts).strip()
        if calls:
            return ToolCalls(tuple(calls), text or None, provider_items=output)
        if not text:
            raise ValueError("empty response")
        return Reply(text)
