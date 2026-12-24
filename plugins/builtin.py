"""将现有模型、工具和循环策略装配为可选择的内置插件。"""

import json
import os
from pathlib import Path

from agent.context import StructuredContext, TranscriptContext
from agent.loop import ReactLoop, SingleTurnLoop
from evidence import EvidenceManager
from models.config import load_chat_model
from tools import ToolSpec
from tools.http import HttpTool, validate_origin
from transport.http import apost_json

from .registry import PluginRegistry
from .skills import DirectorySkills

DEFAULT_MODEL_CONFIG = Path(__file__).resolve().parents[1] / "config" / "model.toml"


class MarkdownSkill:
    """只读加载宿主指定的本地技能说明，不发现或执行目录中的其他文件。"""

    def __init__(self, path: Path):
        """每个任务加载一次说明，追问时沿用同一份文本。"""
        self.text = path.read_text(encoding="utf-8-sig").strip()

    async def instructions(self, turn):
        """将启用的技能说明提供给当前模型请求。"""
        return self.text


def builtin_registry(directory: Path, local_tools=(), *, mcp_stdio=None):
    """以 TOML 所在目录为基准装配插件，可信本地工具和进程由宿主提供。"""
    registry = PluginRegistry()
    registry.register("loop.react", ReactLoop)
    registry.register("loop.single_turn", SingleTurnLoop)
    registry.register("context.structured", StructuredContext)
    registry.register("context.transcript", TranscriptContext)
    registry.register("tools.python", lambda: local_tools)

    def memory_evidence(mode="optional", tools=None):
        """配置只允许指定采集模式和字段映射，业务校验器由宿主代码单独注册。"""
        return EvidenceManager(mode=mode, tools=tools)

    def configured_model(path=None):
        """复用两种 OpenAI 协议的配置加载逻辑，保留原模型环境变量。"""
        config = directory / path if path else Path(os.getenv("AGENT_P0_MODEL_CONFIG") or DEFAULT_MODEL_CONFIG)
        return load_chat_model(config)

    def http_tools(path=None, base_url=None):
        """按需从工具清单生成 HTTP 工具，供统一注册表执行。"""
        config = directory / path if path else os.getenv("AGENT_P0_TOOLS")
        if not config:
            return []
        items = json.loads(Path(config).read_text(encoding="utf-8-sig"))
        if not isinstance(items, list):
            raise ValueError("HTTP 工具配置必须是 JSON 数组")
        if not items:
            return []
        origin = base_url or os.getenv("AGENT_P0_TOOL_URL")
        if not origin:
            raise ValueError("HTTP 工具需要设置 base_url 或 AGENT_P0_TOOL_URL")
        origin = validate_origin(origin)
        return [HttpTool(origin, ToolSpec.model_validate(item), apost_json) for item in items]

    def markdown(path):
        """只使用配置中指定的本地文件，模型不能指定加载路径。"""
        return MarkdownSkill(directory / path)

    def mcp_tools(servers):
        """仅在显式启用 MCP 时导入 SDK，配置不能自行指定本机启动命令。"""
        from .mcp import McpProvider

        return McpProvider(servers, mcp_stdio)

    def skill_directory(roots, include=None):
        """将技能根目录按当前 TOML 所在位置解析，每个请求重新发现可信技能。"""
        if not isinstance(roots, list) or not all(isinstance(p, str) and p.strip() for p in roots):
            raise ValueError("技能根目录必须是路径列表")
        return DirectorySkills([directory / path for path in roots], include)

    registry.register("model.configured", configured_model)
    registry.register("tools.http", http_tools)
    registry.register("tools.mcp", mcp_tools)
    registry.register("skills.markdown", markdown)
    registry.register("skills.directory", skill_directory)
    registry.register("evidence.memory", memory_evidence)
    return registry
