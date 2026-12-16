import json
import os
from functools import partial
from pathlib import Path

from fastapi import FastAPI

from desk.agent import Agent
from desk.conversations.routes import mount_conversations
from desk.conversations.store import MemoryStore
from desk.models.chat_completions import load_chat_model
from desk.tools.registry import ToolRegistry, ToolSpec


DEFAULT_MODEL_CONFIG = Path(__file__).resolve().parents[1] / "config" / "model.toml"


def build_personal_app(model, tools, *, instructions=""):
    app = FastAPI(title="个人 Agent", docs_url=None, redoc_url=None)
    app.state.agent_factory = partial(
        Agent, model, tools, instructions=instructions,
        parallel_tools=getattr(model, "parallel_tool_calls", False),
    )

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "agent"}

    mount_conversations(app, MemoryStore(), app.state.agent_factory)
    return app


def create_app():
    path = Path(os.environ["AGENT_P0_TOOLS"])
    specs = [ToolSpec.model_validate(item) for item in json.loads(
        path.read_text(encoding="utf-8-sig")
    )]
    model_config = Path(os.getenv("AGENT_P0_MODEL_CONFIG") or DEFAULT_MODEL_CONFIG)
    model = load_chat_model(model_config)
    tools = ToolRegistry(os.environ["AGENT_P0_TOOL_URL"], specs)
    return build_personal_app(model, tools, instructions=os.getenv("AGENT_P0_INSTRUCTIONS", ""))
