"""宿主按空间、成员与版本装配 Agent。内核只接触模型、工具和通用回调。"""

import asyncio
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import text

from agent import Agent, Hooks

from .access import Access, CurrentSpace, personal
from .models import ModelMenu
from .profiles import Bundle, Profiles

_VERSIONS = text("""
    SELECT a.id AS agent_id,a.code,a.name,v.id,v.version_no,v.instructions,v.plugin_options, m.role,
           v.max_steps,v.max_seconds,v.max_tool_calls,
           coalesce(bool_and(r.status = 'active') AND count(*) FILTER (
             WHERE b.purpose='primary_model' AND r.kind='model'
               AND r.provider_key='workspace_default') = 1, false) AS ready,
           jsonb_agg(jsonb_build_object('kind',r.kind,'code',r.code,'provider',r.provider_key,
                     'digest',r.content_hash) ORDER BY b.sort_order,b.id) AS resources
    FROM agent.agents a
    JOIN agent.tenant_members m ON m.tenant_id=a.tenant_id AND m.id=:member
    JOIN agent.agent_versions v ON v.tenant_id=a.tenant_id AND v.agent_id=a.id
    LEFT JOIN agent.agent_version_resources b ON b.tenant_id=a.tenant_id AND b.agent_version_id=v.id
    LEFT JOIN agent.tenant_resources r ON r.tenant_id=a.tenant_id AND r.id=b.resource_id
    WHERE a.tenant_id=:tenant AND a.status='active' AND m.role=ANY(a.allowed_roles)
      AND (CAST(:code AS text) IS NULL OR a.code=:code)
      AND ((CAST(:version AS uuid) IS NULL AND v.status='published')
        OR (v.id=CAST(:version AS uuid) AND v.status IN ('published','retired')))
    GROUP BY a.id,v.id,m.id ORDER BY (a.code='default') DESC,a.code
""")


class AssistantInfo(BaseModel):
    """可用助手的公开信息。"""

    code: str
    name: str
    version_no: int
    ready: bool


class Version(AssistantInfo):
    """运行时持有的版本快照，不把插件选项发给客户端。"""

    id: UUID
    agent_id: UUID | None = None
    instructions: str
    role: str
    plugin_options: dict
    max_steps: int
    max_seconds: float
    max_tool_calls: int
    resources: list[dict]


@dataclass(frozen=True)
class WorkspaceSession:
    """每个请求只绑定一个空间。模型、成员和版本授权同时生效。"""

    access: Access
    models: ModelMenu
    profiles: Profiles

    async def versions(self, code=None, version=None) -> list[Version]:
        """新任务只取发布版，恢复时只允许同一空间和助手的固定版本。"""
        async with self.access.transaction() as session:
            result = await session.execute(
                _VERSIONS,
                {
                    "tenant": self.access.identity.tenant_id,
                    "member": self.access.identity.member_id,
                    "code": code,
                    "version": version,
                },
            )
            return [Version.model_validate(row) for row in result.mappings()]

    async def confirm_member(self):
        """等到会话锁后重新确认成员身份，避免排队期间已经退出空间。"""
        async with self.access.transaction():
            pass

    async def check(self, code, model_id, version=None) -> Version:
        """核验有效成员、当前角色、助手授权、关联资源及模型权限。"""
        versions = await self.versions(code, version)
        if not versions:
            raise HTTPException(404, "未找到可用助手")
        chosen = versions[0]
        if not chosen.ready:
            raise HTTPException(403, "助手所需资源已停用")
        self.models.select(self.access.space.model_copy(update={"role": chosen.role}), model_id)
        if version is not None and chosen.plugin_options.get("digest"):
            await self.bundle(chosen)
        return chosen

    async def bundle(self, selected: Version) -> Bundle:
        """核对发布时的清单和实际文件，防止旧任务读到未发布的内容。"""
        key = selected.plugin_options.get("profile", "default")
        bundle = await asyncio.to_thread(self.profiles.read, self.access.space.id, key)
        if (
            bundle.digest != selected.plugin_options.get("digest")
            or bundle.resources() != selected.resources
        ):
            raise HTTPException(409, "助手资源已变更，请先发布新版本")
        return bundle

    async def prepare(self, selected: Version, model_id: str) -> Agent:
        """短事务结束后加载本空间授权的扩展，独立运行的全局工具不会自动共享。"""
        space = self.access.space.model_copy(update={"role": selected.role})
        choice = self.models.select(space, model_id)
        bundle = await self.bundle(selected)
        options = await asyncio.to_thread(self.profiles.assemble, space.id, bundle, choice.client)

        async def authorize():
            """模型推理、动态工具连接和工具执行前复核，拒绝已撤销的资源。"""
            current = await self.check(selected.code, model_id, selected.id)
            return (
                current.resources == selected.resources
                and current.plugin_options == selected.plugin_options
            )

        options["instructions"] = "\n".join(
            filter(None, (options.get("instructions"), selected.instructions))
        )
        options.update(
            max_steps=selected.max_steps,
            max_seconds=selected.max_seconds,
            max_tool_calls=selected.max_tool_calls,
        )
        options["hooks"] = Hooks(authorize=authorize)
        return Agent(**options)


def scoped_session(request: Request, access: CurrentSpace) -> WorkspaceSession:
    """显式空间路由按请求创建，不修改应用或 Cookie 的当前空间。"""
    return WorkspaceSession(access, request.app.state.model_menu, request.app.state.profiles)


def personal_session(request: Request, access: Annotated[Access, Depends(personal)]) -> WorkspaceSession:
    """兼容旧客户端，未写空间路径时只使用本人个人空间。"""
    return scoped_session(request, access)
