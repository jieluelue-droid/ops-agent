import json
import os
from functools import partial
from pathlib import Path

from fastapi import FastAPI

from desk.agent import Agent
from desk.conversations.routes import mount_conversations
from desk.conversations.store import MemoryStore
from desk.models.config import load_chat_model
from desk.tools import ToolRegistry, ToolSpec


DEFAULT_MODEL_CONFIG = Path(__file__).resolve().parents[1] / "config" / "model.toml"


def build_personal_app(model, tools, *, instructions="", scope_resolver=None):
    """每个任务使用独立的 Agent，共用模型、工具和可选的可信范围解析函数。"""
    app = FastAPI(title="个人 Agent", docs_url=None, redoc_url=None)
    app.state.agent_factory = partial(
        Agent, model, tools, instructions=instructions, scope_resolver=scope_resolver,
        parallel_tools=getattr(model, "parallel_tool_calls", False),
    )

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "agent"}

    mount_conversations(app, MemoryStore(), app.state.agent_factory)
    return app


def create_app(*, local_tools=(), scope_resolver=None):
    """加载 HTTP 工具和宿主提供的 Python 工具、范围解析函数。"""
    path = os.getenv("AGENT_P0_TOOLS")
    specs = []
    if path:
        items = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        if not isinstance(items, list):
            raise ValueError("HTTP 工具配置必须是 JSON 数组")
        specs = [ToolSpec.model_validate(item) for item in items]
    model_config = Path(os.getenv("AGENT_P0_MODEL_CONFIG") or DEFAULT_MODEL_CONFIG)
    model = load_chat_model(model_config)
    tools = ToolRegistry(os.getenv("AGENT_P0_TOOL_URL"), specs)
    for item in local_tools:
        tools.register(item)
    return build_personal_app(model, tools, instructions=os.getenv("AGENT_P0_INSTRUCTIONS", ""),
                              scope_resolver=scope_resolver)
