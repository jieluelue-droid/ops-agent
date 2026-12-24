"""从配置指定的可信目录发现技能。只在模型选中后读取正文和资料。"""

import logging
import re
import stat
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import BinaryIO

import yaml

from tools import ToolError

logger = logging.getLogger("agent.skills")

HEADER_LIMIT = 16 * 1024
TEXT_LIMIT = 64 * 1024
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
TEXT_TYPES = {".md", ".txt", ".json", ".csv", ".yaml", ".yml", ".toml"}


def _read_header(stream: BinaryIO) -> tuple[str, str]:
    """只读取开头两条分隔线之间的 YAML，支持 UTF-8 BOM、换行简介和 Windows 换行。"""
    if stream.readline(HEADER_LIMIT).removeprefix(b"\xef\xbb\xbf").rstrip() != b"---":
        raise ValueError("缺少 YAML 文件头")
    header = bytearray()
    while len(header) <= HEADER_LIMIT:
        line = stream.readline(HEADER_LIMIT + 1 - len(header))
        if not line:
            raise ValueError("缺少文件头结束符")
        if line.rstrip() == b"---":
            break
        header.extend(line)
    else:
        raise ValueError("文件头过长")

    # 只取所需的字符串节点，不构造 YAML 声明的对象，也不解析工具权限。
    doc = yaml.compose(header.decode("utf-8"), Loader=yaml.SafeLoader)
    if not isinstance(doc, yaml.MappingNode):
        raise TypeError("文件头必须是键值对")
    fields = {}
    for key, value in doc.value:
        if not isinstance(key, yaml.ScalarNode) or key.value not in ("name", "description"):
            continue
        if (key.value in fields or not isinstance(value, yaml.ScalarNode)
                or value.tag != "tag:yaml.org,2002:str"):
            raise ValueError("技能名和简介必须各是一个字符串")
        fields[key.value] = value.value
    name = fields.get("name", "")
    description = fields.get("description", "").strip()
    if not NAME.fullmatch(name) or len(name) > 64 or not 1 <= len(description) <= 1024:
        raise ValueError("技能名或简介无效")
    return name, " ".join(description.split())


def _regular_file(directory: Path, *parts: str) -> Path:
    """只取技能目录下的普通文件，拒绝重定向、Windows 联接点和多处硬链接。"""
    path = directory.joinpath(*parts)
    if path.resolve(strict=True) != path:
        raise ValueError("文件位置不可用")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("文件位置不可用")
    return path


def _read_text(stream: BinaryIO) -> str:
    """限制单个文件的读取量，拒绝二进制内容和无效编码。"""
    raw = stream.read(TEXT_LIMIT + 1)
    if len(raw) > TEXT_LIMIT:
        raise ToolError("skill_too_large")
    if b"\x00" in raw:
        raise ToolError("skill_invalid_text")
    return raw.decode("utf-8-sig")


@dataclass(frozen=True)
class Skill:
    """目录中已核对的技能信息，本机路径只在宿主内部使用。"""

    name: str
    description: str
    directory: Path

    def instructions(self) -> str:
        """激活时重新核对文件头，防止同一任务选中已经换名的技能。"""
        try:
            with _regular_file(self.directory, "SKILL.md").open("rb") as stream:
                if _read_header(stream) != (self.name, self.description):
                    raise ToolError("skill_changed")
                text = _read_text(stream).strip()
                if not text:
                    raise ToolError("skill_empty")
                return text
        except (OSError, TypeError, ValueError, RuntimeError, yaml.YAMLError) as exc:
            raise ToolError("skill_unavailable") from exc

    def resource(self, path: str) -> str:
        """按技能内的相对路径只读访问参考资料和文本模板，拒绝脚本和任意系统路径。"""
        parts = path.split("/")
        if (len(parts) < 2 or parts[0] not in {"references", "assets"}
                or Path(parts[-1]).suffix.lower() not in TEXT_TYPES
                or any(not part or part.startswith(".") or part.endswith((" ", "."))
                       or "\\" in part or ":" in part or PureWindowsPath(part).is_reserved()
                       for part in parts)):
            raise ToolError("skill_resource_denied")
        try:
            with _regular_file(self.directory, *parts).open("rb") as stream:
                return _read_text(stream)
        except (OSError, ValueError, RuntimeError) as exc:
            raise ToolError("skill_resource_unavailable") from exc


def discover(roots: list[Path], include: list[str] | None = None) -> dict[str, Skill]:
    """只扫描每个根目录的直接子目录，按配置筛选并拒绝重名或缺失的指定技能。"""
    if not roots or (include is not None and (
        not isinstance(include, list) or not all(isinstance(name, str) for name in include)
    )):
        raise ValueError("请检查技能根目录和名称清单")
    selected = None if include is None else set(include)
    catalog = {}
    for root in roots:
        for folder in sorted(root.resolve(strict=True).iterdir()):
            if selected is not None and folder.name not in selected:
                continue
            if not NAME.fullmatch(folder.name) or not (folder / "SKILL.md").is_file():
                continue
            try:
                with _regular_file(folder, "SKILL.md").open("rb") as stream:
                    name, description = _read_header(stream)
                if name != folder.name:
                    raise ValueError("技能名和所在目录名不符")
            except (OSError, TypeError, ValueError, RuntimeError, yaml.YAMLError):
                logger.warning("已跳过无法读取或格式不正确的技能 %s", folder.name)
                continue
            if name in catalog:
                raise ValueError(f"多个目录包含同名技能 {name}")
            catalog[name] = Skill(name, description, folder)
    if selected is not None and selected != catalog.keys():
        raise ValueError("指定的技能不存在或不可用")
    return catalog
