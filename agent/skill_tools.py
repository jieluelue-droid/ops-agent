"""在单次请求内注册技能工具，并将技能资料与可复用的对话历史分开。"""

import json
from copy import deepcopy

from tools import AgentTool, ToolRegistry

from .contracts import ToolSkillPlugin
from .events import invoke_adapter
from .types import Call, Message


class SkillTools:
    def __init__(self, skills, business_tools):
        """创建独立注册表，拒绝覆盖业务工具或借技能入口添加受限业务操作。"""
        self.registry = ToolRegistry()
        self.owners: dict[str, ToolSkillPlugin] = {}
        self.outputs: dict[int, str] = {}
        for skill in skills:
            provide = getattr(skill, "skill_tools", None)
            if provide is None:
                continue
            if not callable(getattr(skill, "on_skill_result", None)):
                raise TypeError("技能工具需要声明结果处理方法")
            for item in provide():
                if not isinstance(item, AgentTool) or item.read_only is not True or item.scope_bindings:
                    raise ValueError("技能只允许提供只读的资料加载工具")
                self.registry.register(item)
                self.owners[item.name] = skill
        self.check_names(business_tools)

    def check_names(self, business_tools):
        """同时核对静态工具和连接建立后新发现的工具，禁止技能覆盖业务入口。"""
        if self.owners and any(t["name"] in self.owners for t in business_tools.definitions()):
            raise ValueError("技能工具与业务工具重名")

    def __contains__(self, name: str) -> bool:
        """判断这个名称是否属于本次请求的技能工具。"""
        return name in self.owners

    async def confirm(self, call: Call, result: dict) -> tuple[dict, str | None]:
        """宿主接受后再通知技能插件。拒绝时丢弃回调可能保留的原文，只回填错误码。"""
        if result["status"] == "error":
            return {"status": "error", "code": result["code"]}, None
        plugin = self.owners[call.name]
        try:
            json.dumps(result, allow_nan=False)
            label = await invoke_adapter(plugin.on_skill_result, deepcopy(call), deepcopy(result.get("data")))
            if label is not None and (not isinstance(label, str) or not 1 <= len(label) <= 64):
                raise ValueError("无效的技能名")
            return result, label
        except Exception:  # noqa: BLE001  隔离插件异常，不向模型暴露内部数据。
            return {"status": "error", "code": "skill_protocol"}, None

    def receipt(self, name: str, result: dict, index: int) -> str:
        """成功的技能调用只在历史中留回执，完整结果按消息位置保存，避免不同轮次的编号冲突。"""
        content = json.dumps(result, ensure_ascii=False)
        if name in self and result["status"] == "ok":
            self.outputs[index] = content
            return '{"status":"ok"}'
        return content

    async def restore(self, history: list[Message], indexes: list[int]):
        """按原顺序从已授权目录重新加载成功的技能调用，快照只保存回执位置。"""
        calls = {}
        targets = set(indexes)
        for position, message in enumerate(history):
            if "tool_calls" in message:
                calls = {item["id"]: item["function"] for item in message["tool_calls"]}
            if position not in targets:
                continue
            call_id = message["tool_call_id"]
            spec = calls[call_id]
            call = Call(call_id, spec["name"], json.loads(spec["arguments"]))
            if call.name not in self:
                raise ValueError("技能已不可用")
            result = await self.registry.aexecute_call(call, 5, None)
            result, _ = await self.confirm(call, result)
            if result["status"] != "ok":
                raise ValueError("技能恢复失败")
            self.receipt(call.name, result, position)
        if set(self.outputs) != targets:
            raise ValueError("技能位置无效")

    def messages(self, history: list[Message]) -> list[Message]:
        """仅在当前请求的消息副本中回填技能内容。新的请求不会复用上次的文件。"""
        messages = deepcopy(history)
        for index, content in self.outputs.items():
            messages[index]["content"] = content
        return messages
