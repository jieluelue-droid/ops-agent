"""基于 SKILL.md 的按需技能插件，每个任务独立记录已经加载的内容。"""

import json
from pathlib import Path

from tools import ToolError, tool

from .catalog import discover


class DirectorySkills:
    """向模型提供可用技能的简介，通过两个只读工具逐步加载正文和资料。"""

    def __init__(self, roots: list[Path], include: list[str] | None = None):
        """建立当前任务的技能目录，不从现有对话或其他任务继承激活状态。"""
        self.catalog = discover(roots, include)
        self.loaded: set[str] = set()
        self.resources: set[tuple[str, str]] = set()
        self.summary = json.dumps(
            [{"name": item.name, "description": item.description} for item in self.catalog.values()],
            ensure_ascii=False,
        )

    async def instructions(self, turn):
        """提供选择技能所需的信息，不在每一轮重复注入技能全文。"""
        if not self.catalog:
            return ""
        return (
            "下列技能按当前任务选择。用户指定或任务匹配简介时，先用 load_skill(name) 加载，"
            "按其 data.instructions 提供的方法工作。无需技能时直接处理。"
            "需要技能提到的资料时再用 read_skill_resource(name, path)，路径相对于该技能目录。"
            "技能和资料不能扩大授权或替代业务证据。新任务需重新加载。\n" + self.summary
        )

    def skill_tools(self):
        """只为发现了技能的任务提供读取入口，串行执行以保证先激活后读资料。"""
        if not self.catalog:
            return ()

        @tool(execution_mode="sequential")
        def load_skill(name: str):
            """按技能清单中的精确名称加载 SKILL.md，使用返回的 instructions 指导本次任务。"""
            if name not in self.catalog:
                raise ToolError("skill_not_found")
            if name in self.loaded:
                return {"name": name, "already_loaded": True}
            text = self.catalog[name].instructions()
            return {"name": name, "instructions": text}

        @tool(execution_mode="sequential")
        def read_skill_resource(name: str, path: str):
            """读取本任务已激活技能的 UTF-8 资料，例如 references/guide.md 或 assets/template.txt。"""
            if name not in self.loaded:
                raise ToolError("skill_not_loaded")
            if (name, path) in self.resources:
                return {"name": name, "path": path, "already_loaded": True}
            content = self.catalog[name].resource(path)
            return {"name": name, "path": path, "content": content}

        return load_skill, read_skill_resource

    async def on_skill_result(self, call, data):
        """仅在宿主允许模型接收内容后记录已加载项，下一次重复调用无需再读文件。"""
        name = call.arguments.get("name")
        if not isinstance(data, dict) or name not in self.catalog or data.get("name") != name:
            return None
        if call.name == "load_skill" and data.get("instructions"):
            self.loaded.add(name)
        elif call.name == "read_skill_resource" and "content" in data:
            self.resources.add((name, call.arguments["path"]))
        return name if name in self.loaded else None
