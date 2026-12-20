import os
from functools import partial
from pathlib import Path

from fastapi import FastAPI

from desk.agent import Agent
from desk.conversations.routes import mount_conversations
from desk.conversations.store import MemoryStore
from desk.plugins import DEFAULT_PROFILE, load_profile
from desk.plugins.builtin import DEFAULT_MODEL_CONFIG as DEFAULT_MODEL_CONFIG


def build_personal_app(model, tools, *, instructions="", scope_resolver=None,
                       plugins=None, max_steps=8, max_seconds=20, max_tool_calls=None, parallel_tools=None):
    """每个任务创建独立 Agent，共用模型、工具清单和任务插件工厂。"""
    app = FastAPI(title="个人 Agent", docs_url=None, redoc_url=None)
    app.state.agent_factory = partial(
        Agent, model, tools, instructions=instructions, scope_resolver=scope_resolver,
        plugins=plugins, max_steps=max_steps, max_seconds=max_seconds, max_tool_calls=max_tool_calls,
        parallel_tools=getattr(model, "parallel_tool_calls", False) if parallel_tools is None else parallel_tools,
    )

    @app.get("/health")
    def health():
        """报告服务进程是否可用。"""
        return {"status": "ok", "service": "agent"}

    mount_conversations(app, MemoryStore(), app.state.agent_factory)
    return app


def create_app(*, local_tools=(), scope_resolver=None, profile_path=None, registry=None):
    """根据显式路径、AGENT_PROFILE 或默认配置选择已注册插件，沿用原有环境变量。"""
    path = Path(profile_path or os.getenv("AGENT_PROFILE") or DEFAULT_PROFILE)
    options = load_profile(path, registry=registry, local_tools=local_tools)
    return build_personal_app(**options, instructions=os.getenv("AGENT_P0_INSTRUCTIONS", ""),
                              scope_resolver=scope_resolver)
