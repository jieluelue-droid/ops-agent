"""按本次执行的时长管理 MCP 连接，仅开放宿主授权的工具。"""

import asyncio
import logging
import os
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from mcp import ClientSession, StdioServerParameters, stdio_client, types
from mcp.client.streamable_http import streamable_http_client

from .config import ServerSettings, parse_servers
from .tool import McpTool

MAX_LIST_PAGES = 64
HTTP_CLOSE_GRACE = 0.5
logger = logging.getLogger("agent.mcp")


async def discover(session: ClientSession, settings: ServerSettings) -> list[types.Tool]:
    """完成握手，逐页查找授权项，检查工具是否缺失、重复或与只读授权冲突。"""
    hello = await session.initialize()
    if hello.capabilities.tools is None:
        raise ValueError("MCP 服务没有提供工具能力")
    selected = {}
    allowed = set(settings.read_only_tools)
    seen = set()
    params = None
    for _ in range(MAX_LIST_PAGES):
        page = await session.list_tools(params=params)
        for item in page.tools:
            if item.name not in allowed:
                continue
            hints = item.annotations
            if item.name in selected or (hints and (hints.readOnlyHint is False or hints.destructiveHint is True)):
                raise ValueError("MCP 工具重名或与只读授权冲突")
            selected[item.name] = item
        cursor = page.nextCursor
        if cursor is None:
            if selected.keys() != allowed:
                raise ValueError("MCP 缺少已配置的工具")
            return [selected[name] for name in settings.read_only_tools]
        if not cursor or cursor in seen:
            raise ValueError("MCP 工具分页游标无效")
        seen.add(cursor)
        params = types.PaginatedRequestParams(cursor=cursor)
    raise ValueError("MCP 工具页数超限")


class McpProvider:
    """应用只共享经过校验的连接配置，各个任务不共享服务会话。"""

    def __init__(self, servers, stdio: dict[str, StdioServerParameters] | None = None):
        """检查服务配置，复制宿主提供的启动参数，不执行 TOML 或技能给出的命令。"""
        self.servers = parse_servers(servers, stdio or {})
        self.stdio = {name: stdio[name].model_copy(deep=True)
                      for name, settings in self.servers.items() if settings.transport == "stdio"}

    async def _connect(self, stack: AsyncExitStack, name: str, settings: ServerSettings):
        """用官方 SDK 建立独立会话，注册清理步骤，按相反顺序结束会话和传输。"""
        if settings.transport == "stdio":
            # 子进程的错误输出可能含敏感信息，不转发给服务日志。
            with open(os.devnull, "w") as errlog:  # noqa: ASYNC230  仅访问系统空设备。
                streams = await stack.enter_async_context(stdio_client(self.stdio[name], errlog=errlog))
        else:
            client = await stack.enter_async_context(httpx.AsyncClient(
                headers=settings.headers(), timeout=httpx.Timeout(
                    settings.timeout_seconds, read=settings.timeout_seconds + 1,
                ), trust_env=False,
            ))
            streams = await stack.enter_async_context(streamable_http_client(settings.url, http_client=client))
        return await stack.enter_async_context(ClientSession(streams[0], streams[1]))

    async def _serve(self, name, settings, ready, stop):
        """单独持有 SDK 的任务组，避免网络异常取消 Agent 或其他服务的请求。"""
        try:
            async with AsyncExitStack() as stack:
                session = await self._connect(stack, name, settings)
                items = await discover(session, settings)
                ready.set_result((session, items))
                await stop.wait()
        except Exception as exc:  # noqa: BLE001  SDK 的传输层也会抛出异常组。
            logger.warning("MCP 服务 %s 连接失败 (%s)", name, type(exc).__name__)
        finally:
            if not ready.done():
                ready.set_exception(RuntimeError("MCP 服务初始化失败"))

    @asynccontextmanager
    async def open_tools(self):
        """按配置顺序发现工具，退出时同时关闭所有连接，避免多个服务累积等待。"""
        tools = []
        stop = asyncio.Event()
        workers = {}
        try:
            for name, settings in self.servers.items():
                ready = asyncio.get_running_loop().create_future()
                worker = asyncio.create_task(self._serve(name, settings, ready, stop))
                workers[worker] = settings
                try:
                    # 由等待方计时，避免阻塞在 SDK 自己的断开流程中。
                    async with asyncio.timeout(settings.timeout_seconds):
                        session, items = await ready
                except (asyncio.CancelledError, TimeoutError):
                    worker.cancel()
                    raise
                tools.extend(McpTool(name, settings, session, item, worker) for item in items)
            yield tools
        finally:
            stop.set()
            try:
                await asyncio.wait(workers, timeout=HTTP_CLOSE_GRACE)
            finally:
                for worker, settings in workers.items():
                    # HTTP 关闭通知只做有限等待，stdio 交由 SDK 回收进程。
                    if not worker.done() and settings.transport == "streamable_http":
                        worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
