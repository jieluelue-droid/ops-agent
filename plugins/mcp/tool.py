"""将 MCP 工具适配为项目已有的只读 AgentTool。"""

import asyncio
import json

import httpx
from mcp import ClientSession, types

from tools import AgentTool, ToolContext, ToolError

from .config import ServerSettings, public_name

RESULT_LIMIT = 64 * 1024


def result_data(result: types.CallToolResult):
    """优先取结构化对象，否则合并文本。拒绝错误、超大内容和不支持的媒体。"""
    if result.isError:
        raise ToolError("mcp_tool_error")
    data = result.structuredContent
    if data is None:
        if not result.content or any(not isinstance(part, types.TextContent) for part in result.content):
            raise ToolError("tool_protocol")
        data = "\n".join(part.text for part in result.content)
    try:
        encoded = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        raise ToolError("tool_protocol") from None
    if len(encoded) > RESULT_LIMIT:
        raise ToolError("tool_result_too_large")
    return data


class McpTool(AgentTool):
    """绑定一个已经过授权检查的远程工具，模型只能传递其业务参数。"""

    source_kind = "mcp"

    def __init__(self, server: str, settings: ServerSettings, session: ClientSession, item: types.Tool,
                 worker: asyncio.Task):
        """保留远端工具名，复用宿主的参数校验、范围检查、调用预算和证据链路。"""
        self.name = public_name(server, item.name)
        self.description = (item.description or "").strip() or self.name
        self.parameters = item.inputSchema
        self.scope_bindings = settings.scope_bindings.get(item.name)
        self.execution_mode = settings.execution_mode
        self._session = session
        self._worker = worker
        self._remote = item.name
        self._timeout = settings.timeout_seconds

    async def execute(self, arguments: dict, *, context: ToolContext):
        """在工具和任务的剩余时限内调用一次，不把原始服务异常或会话信息返回给模型。"""
        if self._worker.done():
            raise ToolError("tool_service_error")
        request = asyncio.create_task(self._session.call_tool(self._remote, arguments))
        try:
            async with asyncio.timeout(min(context.timeout, self._timeout)):
                await asyncio.wait((request, self._worker), return_when=asyncio.FIRST_COMPLETED)
                if not request.done() or request.cancelled():
                    raise ToolError("tool_service_error")
                result = request.result()
        except (TimeoutError, httpx.TimeoutException):
            raise ToolError("tool_timeout") from None
        except Exception:  # noqa: BLE001  只允许受控错误码离开工具边界。
            raise ToolError("tool_service_error") from None
        finally:
            if not request.done():
                request.cancel()
            await asyncio.gather(request, return_exceptions=True)
        return result_data(result)
