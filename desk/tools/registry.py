import asyncio

import httpx
from pydantic import BaseModel, ConfigDict, Field

from desk.transport.http import apost_json, send_request


class ToolSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[A-Za-z0-9_]{1,64}$")
    description: str = Field(min_length=1)
    path: str = Field(pattern=r"^/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$")
    fields: dict[str, list[str] | None]
    read_only: bool


def error(code):
    return {"status": "error", "code": code}


class ToolRegistry:
    def __init__(self, base_url, specs, *, post=apost_json):
        url = httpx.URL(base_url)
        if (url.scheme not in ("http", "https") or not url.host
                or url.userinfo or url.query or url.fragment or url.path not in ("", "/")):
            raise ValueError("expected an HTTP origin for the tool service")
        names = [spec.name for spec in specs]
        if len(names) != len(set(names)) or "ask_user" in names:
            raise ValueError("duplicate or reserved tool name")
        self.base_url = str(url).rstrip("/")
        self.specs = {spec.name: spec for spec in specs if spec.read_only}
        self.post = post

    def definitions(self):
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "parameters": {
                    "type": "object",
                    "properties": {
                        key: {"type": "string", **({"enum": values} if values is not None else {})}
                        for key, values in spec.fields.items()
                    },
                    "required": list(spec.fields),
                    "additionalProperties": False,
                },
            }
            for spec in self.specs.values()
        ]

    def execute(self, name, arguments, timeout):
        return asyncio.run(self.aexecute(name, arguments, timeout))

    async def aexecute(self, name, arguments, timeout):
        spec = self.specs.get(name)
        if spec is None:
            return error("tool_unavailable")
        if set(arguments) != set(spec.fields) or any(
            not isinstance(arguments[key], str) or not arguments[key].strip()
            or (allowed is not None and arguments[key] not in allowed)
            for key, allowed in spec.fields.items()
        ):
            return error("invalid_arguments")
        try:
            data = await send_request(self.post, self.base_url + spec.path, arguments, timeout)
        except (TimeoutError, httpx.TimeoutException):
            return error("tool_timeout")
        except (httpx.HTTPError, ValueError):
            return error("tool_service_error")
        return {"status": "ok", "data": data}
