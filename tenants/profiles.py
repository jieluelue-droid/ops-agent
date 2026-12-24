"""宿主在各空间的专属目录登记可信扩展，模型由平台独立选择。"""

import hashlib
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from fastapi import HTTPException

from plugins.profile import AgentSettings, Profile, assemble_profile
from tools import ToolRegistry

ROOT = Path(__file__).resolve().parents[1] / "config" / "workspaces"
PROFILE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"


def fingerprint(folder: Path) -> str:
    """对整份已发布扩展计算摘要，技能正文、工具清单和配置都参与版本校验。"""
    digest = hashlib.sha256()
    for item in sorted(folder.rglob("*")):
        if item.is_symlink() or item.is_junction() or not item.resolve().is_relative_to(folder):
            raise ValueError("扩展目录不能包含外部链接")
        if item.is_file():
            name = item.relative_to(folder).as_posix().encode()
            digest.update(len(name).to_bytes(4))
            digest.update(name)
            with item.open("rb") as source:
                digest.update(hashlib.file_digest(source, "sha256").digest())
    return digest.hexdigest()


@dataclass(frozen=True)
class Bundle:
    """一份可信配置对应一个摘要，原始路径和选项留在宿主进程。"""

    key: str
    digest: str | None
    profile: Profile
    folder: Path | None

    def resources(self) -> list[dict]:
        """把清单映射为当前空间的独立修订，模型资源只表示平台授权入口。"""
        result = [{"kind": "model", "code": "default", "provider": "workspace_default", "digest": None}]
        for kind, names in (("tool", self.profile.agent.tools), ("skill", self.profile.agent.skills)):
            for name in names:
                category = "mcp" if kind == "tool" and name == "mcp" else kind
                result.append(
                    {
                        "kind": category,
                        "code": f"{self.key}.{name}",
                        "provider": name,
                        "digest": self.digest,
                    }
                )
        return result

    def settings(self) -> dict:
        """发布时写入可审计的内核选项和预算，不写入原始插件配置。"""
        config = self.profile.agent
        return {
            "profile": self.key,
            "digest": self.digest,
            "resources": self.resources(),
            "loop": config.loop,
            "context": config.context,
            "evidence": config.evidence,
            "max_steps": config.max_steps,
            "max_seconds": config.max_seconds,
            "max_tool_calls": config.max_tool_calls or config.max_steps * 16,
        }


class Profiles:
    """隔离宿主目录和每个空间的本地工具与 MCP 进程授权。"""

    def __init__(self, root=None, *, registry=None, local_tools=None, mcp_stdio=None):
        """宿主通过空间 UUID 显式提供工具和本地进程。"""
        self.root = Path(root or ROOT).resolve()
        self.registry = registry
        self.local_tools = local_tools or {}
        self.mcp_stdio = mcp_stdio or {}

    def names(self, space: UUID) -> list[str]:
        """仅返回当前空间可供发布的配置名。"""
        base = self.root / str(space)
        if not base.is_dir() or base.resolve() != base:
            return ["default"]
        return [
            "default",
            *sorted(
                p.name
                for p in base.iterdir()
                if re.fullmatch(PROFILE_PATTERN, p.name)
                and p.name != "default"
                and p.resolve() == p
                and (p / "agent.toml").is_file()
            ),
        ]

    def read(self, space: UUID, key: str) -> Bundle:
        """默认配置只开放平台通用能力，自定义配置严格限定在本空间的指定目录。"""
        if key == "default":
            return Bundle(key, None, Profile(agent=AgentSettings(tools=[])), None)
        if not re.fullmatch(PROFILE_PATTERN, key):
            raise HTTPException(404, "未登记该扩展")
        folder = self.root / str(space) / key
        if folder.resolve() != folder or not (folder / "agent.toml").is_file():
            raise HTTPException(404, "未登记该扩展")
        try:
            signature = fingerprint(folder)
            with (folder / "agent.toml").open("rb") as stream:
                parsed = tomllib.load(stream)
            settings = parsed["agent"]
            if "model" in settings:
                raise ValueError("模型由平台控制")
            settings.setdefault("tools", [])
            profile = Profile.model_validate(parsed)
            for provider in ("tools.http", "skills.markdown", "skills.directory"):
                if provider.split(".")[1] not in (
                    profile.agent.tools if provider.startswith("tools.") else profile.agent.skills
                ):
                    continue
                options = profile.plugins.get(provider, {})
                filenames = (
                    options.get("roots") if provider == "skills.directory" else [options.get("path")]
                )
                if (
                    not isinstance(filenames, list)
                    or not filenames
                    or not all(
                        isinstance(f, str) and f and (folder / f).resolve().is_relative_to(folder)
                        for f in filenames
                    )
                ):
                    raise ValueError("扩展文件需存放在该配置目录")
                if provider == "tools.http" and not options.get("base_url"):
                    raise ValueError("HTTP 清单需要独立服务地址")
            return Bundle(key, signature, profile, folder)
        except (KeyError, TypeError, OSError, ValueError):
            raise HTTPException(503, "空间扩展配置不可用") from None

    def assemble(self, space: UUID, bundle: Bundle, model) -> dict:
        """仅按经授权的清单组装工具和技能，不读取其他空间的模型或工具。"""
        if bundle.folder is None:
            return {
                "model": model,
                "tools": ToolRegistry(),
                "parallel_tools": getattr(model, "parallel_tool_calls", False),
            }
        try:
            return assemble_profile(
                bundle.profile,
                bundle.folder,
                registry=self.registry,
                local_tools=self.local_tools.get(space, ()),
                mcp_stdio=self.mcp_stdio.get(space),
                selected_model=model,
            )
        except Exception:  # noqa: BLE001  插件由宿主提供，统一隐去内部路径和连接信息。
            raise HTTPException(503, "空间插件未能完成装配") from None
