"""每个 Streamlit 登录会话独占一个客户端，所有权限仍由 FastAPI 校验。"""

import json
import os
from typing import Any

import httpx


class ApiError(Exception):
    """只向界面传递状态码和安全的错误提示。"""

    def __init__(self, status: int, detail: str):
        """保留状态码，以便区分登录失效、访问被拒和结果未知。"""
        super().__init__(detail)
        self.status = status


class Api:
    """使用服务端指定的地址，凭据和会话 Cookie 不进入浏览器地址栏。"""

    def __init__(self) -> None:
        """仅在本次 Streamlit 会话中保留 Cookie，禁止跨站重定向。"""
        url = os.getenv("OPS_AGENT_API_URL", "http://127.0.0.1:8765").strip().rstrip("/")
        try:
            base = httpx.URL(url)
            if (
                base.scheme not in {"http", "https"}
                or not base.host
                or base.userinfo
                or base.query
                or base.fragment
            ):
                raise ValueError
            self.client = httpx.Client(
                base_url=base,
                trust_env=False,
                follow_redirects=False,
                timeout=httpx.Timeout(12, connect=3),
            )
        except (ValueError, httpx.InvalidURL):
            raise ApiError(0, "请检查服务端的 OPS_AGENT_API_URL 配置。") from None

    def close(self) -> None:
        """退出时销毁本地登录 Cookie 并释放连接。"""
        self.client.cookies.clear()
        self.client.close()

    def get(self, path: str, **params: Any) -> Any:
        """查询公开接口，不在共享缓存里保存用户数据。"""
        return self.request("GET", path, params=params)

    def post(self, path: str, **fields: Any) -> Any:
        """提交表单或对话，消息请求为模型和工具留出处理时间。"""
        if path.endswith("/messages/stream"):
            return self._stream(path, fields.pop("_on_event"), fields)
        if path.endswith(("/messages", "/resume")):
            return self.request("POST", path, json=fields, timeout=httpx.Timeout(120, connect=3))
        return self.request("POST", path, json=fields)

    def _stream(self, path, notify, fields):
        """逐帧显示服务器进度，只有完整的 final 帧才确认发送成功。"""
        try:
            with self.client.stream("POST", path, json=fields, timeout=httpx.Timeout(30, connect=3)) as response:
                if not response.is_success:
                    response.read()
                    return self._parse(response)
                event = ""
                for line in response.iter_lines():
                    if line.startswith(":"):
                        notify("keepalive", {})
                    elif line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data = json.loads(line[5:])
                        if event == "final":
                            return data
                        if event == "error":
                            raise ApiError(data["status"], data["detail"])
                        notify(event, data)
        except (httpx.HTTPError, ValueError):
            raise ApiError(0, "连接中断，可重试原消息获取结果。") from None
        raise ApiError(0, "回复尚未完成，可重试原消息获取结果。")

    def request(self, method: str, path: str, **options: Any) -> Any:
        """处理空响应、登录失效、服务异常和网络错误，不回显原始请求。"""
        try:
            response = self.client.request(method, path, **options)
        except httpx.TimeoutException:
            raise ApiError(0, "后端响应超时，请稍后重试。") from None
        except httpx.HTTPError:
            raise ApiError(0, "无法连接后端，请检查 FastAPI 是否已启动。") from None

        return self._parse(response)

    @staticmethod
    def _parse(response):
        """统一处理常规 JSON 响应和建立事件流之前的错误。"""
        if response.status_code == 204:
            return None
        try:
            data = response.json()
        except ValueError:
            data = None
        if not response.is_success:
            hint = data.get("detail") if isinstance(data, dict) else None
            if not isinstance(hint, str) or hint == "Not Found":
                hint = {
                    401: "登录已过期，请重新登录。",
                    403: "当前账号无权执行这项操作。",
                    404: "找不到此内容或接口，请检查当前空间和后端服务。",
                    422: "请检查填写的内容和格式。",
                    429: "操作过于频繁，请稍后再试。",
                    503: "服务暂不可用，请检查数据库或后端配置。",
                }.get(response.status_code, "后端请求失败，请稍后重试。")
            raise ApiError(response.status_code, hint)
        if not isinstance(data, (list, dict)):
            raise ApiError(0, "响应格式异常，请检查后端地址。")
        return data
